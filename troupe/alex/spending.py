"""Local, per-user usage ledger. Stores counts and provider-reported cost, never prompts or keys."""
import datetime
import getpass
import json
import os
import threading
from pathlib import Path

from troupe import paths

_lock = threading.Lock()


def _me():
    """The login name; a service without USERNAME (Windows) or a passwd entry (containers) still gets a ledger."""
    try:
        return getpass.getuser()
    except (ImportError, KeyError, OSError):
        return "me"


def ledger_path():
    return os.path.join(paths.alex_dir(), "spending.jsonl")


def _counts(usage):
    u = usage if isinstance(usage, dict) else {}
    if isinstance(u.get("last"), dict):
        u = u["last"]
    return {
        "input_tokens": int(u.get("input_tokens", u.get("inputTokens", u.get("prompt_tokens", 0))) or 0),
        "output_tokens": int(u.get("output_tokens", u.get("outputTokens", u.get("completion_tokens", 0))) or 0),
        "cached_tokens": int(u.get("cache_read_input_tokens", u.get("cachedInputTokens", 0)) or 0),
        "cache_creation_tokens": int(u.get("cache_creation_input_tokens", 0) or 0),
    }


def record(provider, usage, cost_usd=None, user=None, session="", source="alex", at=None):
    counts = _counts(usage)
    row = dict(at=at or datetime.datetime.now().astimezone().isoformat(),
               user=user or _me(), provider=str(provider), source=str(source),
               session=str(session), **counts)
    row["total_tokens"] = (counts["input_tokens"] + counts["output_tokens"] + counts["cache_creation_tokens"] +
                           (counts["cached_tokens"] if provider == "claude" else 0))
    row["unmetered"] = not any(counts.values())
    row["reported_cost_usd"] = round(float(cost_usd), 8) if cost_usd is not None else None
    path = ledger_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, separators=(",", ":")) + "\n")
        except BaseException:
            raise
    return row


def _one_row_per_turn(rows):
    """Merge ALEX turns also observed by Face's transcript watcher.

    Both observers append to the private ledger. Their records arrive within
    seconds of the same completed turn; summing both would double the tokens.
    Keep the richer token count and a reported price when one is available.
    """
    entries = [dict(row) for row in rows]
    alex = {}
    for index, row in enumerate(entries):
        if row.get("source") == "alex" and row.get("session"):
            key = (row.get("user"), row.get("provider"), row.get("session"))
            alex.setdefault(key, []).append(index)
    used, dropped = set(), set()
    for index, row in enumerate(entries):
        if row.get("source") != "face" or not row.get("session"):
            continue
        key = (row.get("user"), row.get("provider"), row.get("session"))
        try:
            face_at = datetime.datetime.fromisoformat(row["at"])
        except (KeyError, TypeError, ValueError):
            continue
        candidates = []
        for other in alex.get(key, []):
            if other in used:
                continue
            try:
                gap = abs((face_at - datetime.datetime.fromisoformat(entries[other]["at"])).total_seconds())
            except (KeyError, TypeError, ValueError):
                continue
            if gap <= 20:
                candidates.append((gap, other))
        if not candidates:
            continue
        _, other = min(candidates)
        used.add(other)
        dropped.add(index)
        keeper = entries[other]
        if int(row.get("total_tokens") or 0) > int(keeper.get("total_tokens") or 0):
            for field in ("input_tokens", "output_tokens", "cached_tokens", "cache_creation_tokens", "total_tokens"):
                keeper[field] = row.get(field, 0)
            keeper["unmetered"] = row.get("unmetered", False)
        if keeper.get("reported_cost_usd") is None:
            keeper["reported_cost_usd"] = row.get("reported_cost_usd")
    return [row for index, row in enumerate(entries) if index not in dropped]


def summary(day=None):
    day = day or datetime.date.today().isoformat()
    rows = []
    try:
        with open(ledger_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                    if row.get("at", "")[:10] == day:
                        rows.append(row)
                except (ValueError, AttributeError):
                    continue
    except OSError:
        pass
    rows = _one_row_per_turn(rows)
    users = {}
    for row in rows:
        user = row.get("user") or "unknown"
        provider = row.get("provider") or "unknown"
        bucket = users.setdefault(user, {}).setdefault(provider, {
            "turns": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0,
            "cache_creation_tokens": 0, "total_tokens": 0, "reported_cost_usd": 0.0,
            "unpriced_turns": 0, "unmetered_turns": 0})
        bucket["turns"] += 1
        for key in ("input_tokens", "output_tokens", "cached_tokens", "cache_creation_tokens", "total_tokens"):
            bucket[key] += int(row.get(key) or 0)
        if row.get("reported_cost_usd") is None:
            bucket["unpriced_turns"] += 1
        else:
            bucket["reported_cost_usd"] += float(row["reported_cost_usd"])
        if row.get("unmetered"):
            bucket["unmetered_turns"] += 1
    local = _codex_local(day)
    if local:
        users.setdefault(_me(), {})["Codex local sessions"] = local
    return {"day": day, "users": users, "report": report(), "note": "ALEX turns also seen by Face are counted once. Codex local sessions started today or yesterday include cached tokens and may overlap Face Codex rows; do not add them together. USD is provider-reported only, not a verified bill. Unpriced API and subscription usage has no confirmed charge here."}


def _all_rows():
    rows = []
    try:
        with open(ledger_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and row.get("at"):
                        rows.append(row)
                except ValueError:
                    continue
    except OSError:
        pass
    return _one_row_per_turn(rows)


def report(today=None):
    """user -> provider -> session, each with today / 7 days / all-time tokens in/out and provider-reported USD.

    USD is summed only from rows where the provider reported a price; priced=False means some turns had none.
    Also returns the biggest session by total tokens."""
    today = today or datetime.date.today()
    periods = {"today": 0, "week": 6, "all": None}
    users, biggest = {}, None
    for row in _all_rows():
        try:
            day = datetime.datetime.fromisoformat(row["at"]).date()
        except (ValueError, TypeError):
            continue
        sess = users.setdefault(row.get("user") or "unknown", {}).setdefault(
            row.get("provider") or "unknown", {}).setdefault(row.get("session") or "(no session)", {
                p: {"turns": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                    "reported_cost_usd": 0.0, "unpriced_turns": 0} for p in periods})
        for name, back in periods.items():
            if back is not None and not (0 <= (today - day).days <= back):
                continue
            b = sess[name]
            b["turns"] += 1
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                b[key] += int(row.get(key) or 0)
            if row.get("reported_cost_usd") is None:
                b["unpriced_turns"] += 1
            else:
                b["reported_cost_usd"] = round(b["reported_cost_usd"] + float(row["reported_cost_usd"]), 8)
    for user, provs in users.items():
        for prov, sessions in provs.items():
            for sid, per in sessions.items():
                if biggest is None or per["all"]["total_tokens"] > biggest["total_tokens"]:
                    biggest = {"user": user, "provider": prov, "session": sid, "total_tokens": per["all"]["total_tokens"]}
    return {"users": users, "biggest_session": biggest}


def _codex_local(day):
    """Read only cumulative Codex session counters for this local date; never read prompts into the ledger."""
    target = datetime.date.fromisoformat(day)
    root = Path(os.path.expanduser("~")) / ".codex" / "sessions"
    totals = {k: 0 for k in ("input_tokens", "output_tokens", "cached_tokens", "cache_creation_tokens", "total_tokens")}
    sessions = 0
    for date in (target - datetime.timedelta(days=1), target):
        folder = root / date.strftime("%Y/%m/%d")
        for path in folder.glob("*.jsonl"):
            before, last = {}, None
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        try:
                            event = json.loads(line)
                            if event.get("type") != "event_msg" or (event.get("payload") or {}).get("type") != "token_count":
                                continue
                            at = datetime.datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).astimezone().date()
                            use = ((event["payload"].get("info") or {}).get("total_token_usage") or {})
                            if not use:
                                continue
                            if at < target:
                                before = use
                            elif at == target:
                                last = use
                        except (ValueError, KeyError, TypeError, AttributeError):
                            continue
            except OSError:
                continue
            if not last:
                continue
            sessions += 1
            mapping = {"input_tokens": "input_tokens", "output_tokens": "output_tokens",
                       "cached_tokens": "cached_input_tokens", "cache_creation_tokens": "cache_write_input_tokens",
                       "total_tokens": "total_tokens"}
            for key, source_key in mapping.items():
                totals[key] += max(0, int(last.get(source_key) or 0) - int(before.get(source_key) or 0))
    if not sessions:
        return None
    return dict(totals, sessions=sessions, turns=0, unpriced_turns=sessions,
                unmetered_turns=0, reported_cost_usd=0.0)
