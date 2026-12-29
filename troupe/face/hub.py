"""Event hub: one event shape in, folded state + JSONL history + SSE fan-out out. Stdlib only."""
import collections
import datetime
import json
import os
import queue
import re
import threading
import time

from troupe import paths
from troupe.face.court import Court
from troupe.face.flows import FlowStore, clip, parse_ts

LIVE_SECONDS = 120
DATA_STR_CAP = 4000
KEEP_DAYS = 30
LOG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
        "%03dZ" % (datetime.datetime.now().microsecond // 1000)


def _cap(value, depth=0):
    if isinstance(value, str):
        return value if len(value) <= DATA_STR_CAP else value[:DATA_STR_CAP] + "…"
    if depth < 4 and isinstance(value, dict):
        return {k: _cap(v, depth + 1) for k, v in value.items()}
    if depth < 4 and isinstance(value, list):
        return [_cap(v, depth + 1) for v in value[:200]]
    return value


class Hub:
    def __init__(self, events_path=None, keep_days=KEEP_DAYS, ring=1000):
        self.events_path = events_path or paths.events_dir()
        os.makedirs(self.events_path, exist_ok=True)
        self.keep_days = keep_days
        self.court = Court()
        self.flows = FlowStore(task_force_of=self.court.task_force_of)
        self._sessions = {}
        self._repos = {}
        self._chats = {}
        self._subs = []
        self._ring = collections.deque(maxlen=ring)
        self._seq = 0
        self._lock = threading.RLock()
        self._day = ""
        self._usage_by_session = {}
        self.rotate()

    # ---------- emit / subscribe ----------
    def emit(self, event, persist=True):
        ev = dict(event)
        with self._lock:
            self._seq += 1
            ev["id"] = self._seq
            ev["ts"] = ev.get("ts") or now_iso()
            ev["summary"] = clip(ev.get("summary") or "", 200)
            ev.setdefault("source", "face")
            ev["data"] = _cap(ev.get("data") or {})
            try:
                self._fold(ev)
            except Exception as exc:  # folding must never lose an event
                ev["data"]["fold_error"] = clip(repr(exc), 120)
            if persist:
                self._append(ev)
            self._meter(ev)
            self._ring.append(ev)
            for q in list(self._subs):
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    self._subs.remove(q)
                    try:
                        q.put_nowait(None)
                    except queue.Full:
                        pass
        return ev

    def _meter(self, ev):
        """Record one completed turn; Codex publishes last-turn usage before turn/completed."""
        kind, data, sid = ev.get("kind"), ev.get("data") or {}, ev.get("session") or ""
        if kind == "session_update" and isinstance(data.get("token_usage"), dict):
            self._usage_by_session[sid] = data["token_usage"]
        if kind != "turn_end" or ev.get("source") not in ("claude", "codex"):
            return
        usage = data.get("usage") or self._usage_by_session.pop(sid, None)
        try:
            from troupe.alex import spending
            spending.record(ev["source"], usage or {}, data.get("cost_usd"), session=sid, source="face")
        except (OSError, ValueError, TypeError):
            pass

    def subscribe(self, since=None):
        q = queue.Queue(maxsize=2000)
        with self._lock:
            if since is not None:
                for ev in self._ring:
                    if ev["id"] > since:
                        q.put_nowait(ev)
            self._subs.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def close(self):
        with self._lock:
            for q in self._subs:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
            self._subs = []

    # ---------- folding ----------
    def _fold(self, ev):
        self.flows.fold(ev)
        self.court.fold(ev)
        self._fold_session(ev)
        data = ev["data"]
        if ev["kind"] == "repo_change" and data.get("repo"):
            self._repos[data["repo"]] = dict(data, ts=ev["ts"])
        if data.get("chat_id"):
            self._chats[data["chat_id"]] = {"chat_id": data["chat_id"], "ai": ev.get("source"),
                                            "session": ev.get("session", ""), "updated": ev["ts"]}

    def _fold_session(self, ev):
        sid = ev.get("session")
        if not sid:
            return
        data, kind = ev["data"], ev["kind"]
        s = self._sessions.setdefault(sid, {"id": sid, "source": "codex" if ev.get("source") == "codex" else "claude",
                                            "title": "", "cwd": "", "branch": "", "state": "idle", "updated": ev["ts"],
                                            "spend": 0, "rc": False, "model": ""})
        if ev["ts"] > s["updated"]:
            s["updated"] = ev["ts"]
        for k in ("cwd", "branch", "model"):
            if data.get(k):
                s[k] = data[k]
        if data.get("title"):
            s["title"] = data["title"]
        if data.get("rc"):
            s["rc"] = True
        s["spend"] += int(data.get("tokens") or 0) if isinstance(data.get("tokens"), (int, float)) else 0
        if kind in ("order", "worker_start", "answer", "approval_result", "chat_delta"):
            s["state"] = "working"
        elif kind in ("question", "approval_request"):
            s["state"] = "waiting"
        elif kind == "turn_end":
            s["state"] = "failed" if data.get("error") else "idle"
        elif kind == "session_update" and data.get("ended"):
            s["state"] = "done"

    # ---------- views ----------
    def sessions(self):
        now = time.time()
        out = []
        for s in self._sessions.values():
            row = dict(s)
            row["live"] = now - parse_ts(s["updated"]) < LIVE_SECONDS
            if not row["live"] and row["state"] in ("working",):
                row["state"] = "idle"
            out.append(row)
        return sorted(out, key=lambda r: r["updated"], reverse=True)

    def session_state(self, sid):
        for s in self.sessions():
            if s["id"] == sid:
                return s
        return None

    def state(self):
        with self._lock:
            return {"sessions": self.sessions(), "flows": self.flows.list(limit=40), "court": self.court.snapshot(),
                    "repos": list(self._repos.values()), "chats": list(self._chats.values())}

    # ---------- history ----------
    def _log_path(self, date):
        return os.path.join(self.events_path, f"{date}.jsonl")

    def _append(self, ev):
        try:
            date = ev["ts"][:10]
            if date != self._day:
                self._day = date
                self.rotate()
            with open(self._log_path(date), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except OSError:
            pass  # history is best effort; the live event still goes out

    def history(self, date, limit=20000):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
            return []
        out = []
        try:
            with open(self._log_path(date), encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
                    if len(out) >= limit:
                        break
        except OSError:
            pass
        return out

    def rotate(self, today=None):
        """Delete day logs older than keep_days."""
        cutoff = (today or datetime.date.today()) - datetime.timedelta(days=self.keep_days)
        try:
            names = os.listdir(self.events_path)
        except OSError:
            return
        for name in names:
            m = LOG_RE.match(name)
            if m and m.group(1) < cutoff.isoformat():
                try:
                    os.remove(os.path.join(self.events_path, name))
                except OSError:
                    pass
