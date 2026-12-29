"""Trackers: things the user wants watched ("I'm trying to buy a road bike and a new laptop").

Each tracker is re-checked every `interval_h` hours (default 3) while ALEX is awake, and at once on wake when a check is
overdue. A check is a Claude Code chat on the Desk with web search only (no edits, no shell): it finds what is new
since the last check and answers "buy now (or finance), or wait?". The reply ends with one JSON block that is stored
as the tracker's latest run. Where and in which currency come from ALEX settings (city, weather_country_code,
currency). Stdlib only; the store is ~/.troupe/alex/trackers.json.
"""
import json
import os
import re
import threading
import time
import uuid

from troupe import osal, paths

MAX_RUNS = 20
DEFAULT_INTERVAL_H = 3.0
_mu = threading.RLock()

BRIEF = """You are a buying-research worker for {who}{where}{money}.
Tracker: {name}
Goal: {goal}
What {who} told ALEX: {context}
Previous check: {previous}

Do this with WebSearch / WebFetch only (no file edits, no shell commands):
1. Find what is NEW since the previous check: current price (local price where they live, else the official price),
   launch or availability dates, offers, financing / instalment schemes and their real interest, upcoming price
   changes or sales, recalls, strong review signals. Prefer official sites and major outlets; note each source.
2. Decide: should they buy now (outright or on a financing plan), or wait and save? Weigh financing interest vs
   zero-interest offers, expected price drops or new launches, seasonal sales, and that they can also wait. Be
   concrete with numbers.
3. Write a short plain answer (3-6 sentences), then END with exactly one fenced json block:
```json
{{"headline": "one line: what changed", "price": "{price_hint}", "price_change": "up|down|same|unknown",
 "emi": "best financing / instalment option found, with rate and tenure (or none)",
 "recommendation": "Finance now|Wait and save|Buy outright now|Hold",
 "reason": "one or two sentences", "confidence": 0.0, "news": [{{"title": "...", "url": "...", "date": "YYYY-MM-DD"}}],
 "next_watch": "what to look for next time"}}
```"""


def store_path():
    return os.path.join(paths.troupe_home(), "alex", "trackers.json")


def load():
    try:
        with open(store_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    path = store_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(items, fh, indent=1, default=str)
    osal.replace(tmp, path)


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:40] or uuid.uuid4().hex[:6]


def find(items, ref):
    """By id, or a loose name ("himalayan", "s26")."""
    ref = str(ref or "").strip().lower()
    if not ref:
        return None
    for t in items:
        if t["id"] == ref:
            return t
    for t in items:
        if ref in t["name"].lower() or ref in t["id"]:
            return t
    words = [w for w in re.split(r"\W+", ref) if len(w) > 2]
    for t in items:
        if words and all(w in (t["name"] + " " + t.get("goal", "")).lower() for w in words):
            return t
    return None


def create(name, goal="", context="", interval_h=None, model=None):
    name = str(name or "").strip()
    if not name:
        raise ValueError("name is required")
    with _mu:
        items = load()
        old = find(items, name)
        if old and old["name"].lower() == name.lower():
            return old, False
        tid = _slug(name)
        if any(t["id"] == tid for t in items):
            tid = f"{tid}-{uuid.uuid4().hex[:4]}"
        t = {"id": tid, "name": name, "goal": str(goal or f"Help the user decide when and how to buy {name}"),
             "context": str(context or ""), "interval_h": float(interval_h or DEFAULT_INTERVAL_H),
             "model": model or "", "created": time.time(), "last_run": 0, "running": False, "paused": False, "runs": []}
        items.append(t)
        save(items)
        return t, True


def update(ref, **fields):
    allowed = {"name", "goal", "context", "interval_h", "model", "paused"}
    with _mu:
        items = load()
        t = find(items, ref)
        if not t:
            return None
        for k, v in fields.items():
            if k in allowed and v is not None:
                t[k] = float(v) if k == "interval_h" else (bool(v) if k == "paused" else v)
        save(items)
        return t


def delete(ref):
    with _mu:
        items = load()
        t = find(items, ref)
        if not t:
            return False
        save([x for x in items if x["id"] != t["id"]])
        return True


def due(items=None, now=None):
    now = now or time.time()
    items = load() if items is None else items
    return [t for t in items if not t.get("paused") and not t.get("running")
            and now - float(t.get("last_run") or 0) >= float(t.get("interval_h") or DEFAULT_INTERVAL_H) * 3600]


def brief(t):
    last = (t.get("runs") or [None])[-1]
    if last:
        ago = int((time.time() - float(last.get("at") or 0)) / 3600)
        previous = (f"{ago} h ago: {last.get('headline') or ''}. Price {last.get('price') or '?'}. "
                    f"Advice was '{last.get('recommendation') or '?'}' because {last.get('reason') or '?'}. "
                    f"Watch next: {last.get('next_watch') or '-'}")
    else:
        previous = "none: this is the first check, so give the full picture."
    try:
        from troupe.alex import settings as alex_settings
        cfg = alex_settings.load()
        who = alex_settings.who(cfg)
    except Exception:
        cfg, who = {}, "the user"
    city, country = str(cfg.get("city") or "").strip(), str(cfg.get("weather_country_code") or "").strip()
    place = ", ".join(p for p in (city, country) if p)
    cur = str(cfg.get("currency") or "").strip().upper()
    return BRIEF.format(name=t["name"], goal=t.get("goal") or "", context=t.get("context") or "(nothing more)",
                        previous=previous, who=who, where=f" (lives in {place})" if place else "",
                        money=f"; prices in {cur}" if cur else "",
                        price_hint=f"{cur} ... (what it is)" if cur else "price with currency (what it is)")


def parse(reply):
    """The worker's last ```json block (or last {...}) -> dict; plain text kept as `text`."""
    reply = str(reply or "")
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", reply, re.S)
    cand = blocks[-1] if blocks else None
    if cand is None:
        m = re.search(r"(\{[^{}]*\"recommendation\".*\})", reply, re.S)
        cand = m.group(1) if m else None
    data = {}
    if cand:
        try:
            data = json.loads(cand)
        except ValueError:
            data = {}
    text = re.sub(r"```(?:json)?\s*\{.*?\}\s*```", "", reply, flags=re.S).strip()
    data = data if isinstance(data, dict) else {}
    if not isinstance(data.get("news"), list):
        data["news"] = []
    data["text"] = text[:3000]
    if not data.get("headline"):
        first = next((ln for ln in text.split("\n") if ln.strip() and not ln.strip().startswith("```")), "")
        data["headline"] = (first or "No answer")[:160]
    return data


def mark_running(tid, on, chat_id=None):
    with _mu:
        items = load()
        for t in items:
            if t["id"] == tid:
                t["running"] = bool(on)
                if on:
                    t["running_since"] = time.time()
                    t["chat_id"] = chat_id or t.get("chat_id")
                save(items)
                return t
    return None


def record(tid, reply, chat_id=None, failed=False):
    """Store one finished check; returns (tracker, run, changed_recommendation)."""
    run = parse(reply)
    run.update(at=time.time(), chat_id=chat_id, failed=bool(failed))
    with _mu:
        items = load()
        t = next((x for x in items if x["id"] == tid), None)
        if not t:
            return None, run, False
        prev = (t.get("runs") or [None])[-1]
        t["runs"] = (t.get("runs") or []) + [run]
        t["runs"] = t["runs"][-MAX_RUNS:]
        t["running"] = False
        t["last_run"] = run["at"]
        save(items)
        changed = bool(prev and prev.get("recommendation") != run.get("recommendation") and not failed)
        return t, run, changed


def clear_stale(max_age_s=3600):
    """A check whose chat died with the Face is not running any more (lets it run again)."""
    with _mu:
        items = load()
        hit = False
        for t in items:
            if t.get("running") and time.time() - float(t.get("running_since") or 0) > max_age_s:
                t["running"] = False
                hit = True
        if hit:
            save(items)


def public(items=None):
    """What the Home widget and ALEX see (latest run in full, older runs as one-liners)."""
    items = load() if items is None else items
    now = time.time()
    out = []
    for t in items:
        runs = t.get("runs") or []
        nxt = float(t.get("last_run") or 0) + float(t.get("interval_h") or DEFAULT_INTERVAL_H) * 3600
        out.append({"id": t["id"], "name": t["name"], "goal": t.get("goal"), "context": t.get("context"),
                    "interval_h": t.get("interval_h"), "paused": t.get("paused"), "running": t.get("running"),
                    "chat_id": t.get("chat_id"), "last_run": t.get("last_run") or None,
                    "next_due_in_s": max(0, int(nxt - now)) if t.get("last_run") else 0,
                    "latest": runs[-1] if runs else None,
                    "history": [{"at": r.get("at"), "headline": r.get("headline"), "recommendation": r.get("recommendation"),
                                 "price": r.get("price")} for r in runs[-8:-1]][::-1]})
    return out
