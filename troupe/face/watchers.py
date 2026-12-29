"""The Face's file watchers: ONE background thread, ~1 s mtime poll, appended bytes only.

Sources: Claude transcripts + subagent transcripts/meta, court ledgers/ratings/morale/lessons/decrees
(each repo's .troupe/, plus an optional user-wide ~/.claude/kingdom/ when it exists),
roster + worker definitions + settings, the troupe bus database, repo changes (gitwatch), loop/heavy-step alerts.
Tolerant by design: unknown entries are ignored, every source is isolated, nothing raises out of `tick()`.
Stdlib only.
"""
import collections
import json
import os
import sqlite3
import threading
import time

from troupe import paths
from troupe.face import court, sessions
from troupe.face.flows import clip, tool_summary, verdict_events
from troupe.face.gitwatch import GitWatch

TICK_SECONDS = 1.0
DISCOVER_SECONDS = 3.0
READ_CHUNK = 1024 * 1024
EVENTS_PER_TICK = 500
HEAVY_TOKENS = 20000
LOOP_REPEATS = 3
AGENT_TOOLS = ("Agent", "Task")
PRIME_RATINGS = 100


class SeenIds:
    """Small bounded set shared by the watchers and the hook route, so a tool call seen twice counts once."""

    def __init__(self, cap=8000):
        self._d = collections.OrderedDict()
        self._cap = cap
        self._lock = threading.Lock()

    def add(self, key):
        """True when the key is new."""
        with self._lock:
            if key in self._d:
                return False
            self._d[key] = 1
            while len(self._d) > self._cap:
                self._d.popitem(last=False)
            return True


def _ev(kind, sid, ts, summary="", worker=None, **data):
    ev = {"source": "claude", "session": sid, "kind": kind, "summary": summary, "data": data}
    if ts:
        ev["ts"] = ts
    if worker:
        ev["worker"] = worker
    return ev


def _brief_input(tinput):
    if not isinstance(tinput, dict):
        return {}
    keys = ("file_path", "path", "command", "pattern", "description", "subagent_type", "url", "query")
    return {k: clip(tinput[k], 200) for k in keys if tinput.get(k)}


def _step_tokens(ctx, msg):
    """Tokens of one assistant message, counted once per message id (split entries repeat the usage)."""
    mid = msg.get("id") or ""
    if not mid or mid in ctx["mids"]:
        return 0
    ctx["mids"].append(mid)
    return sessions._usage_tokens(msg)


def transcript_events(ctx, obj, seen):
    """Pure-ish line parser: one transcript entry -> events. `ctx` is the per-file state dict."""
    typ = obj.get("type")
    sid, ts = ctx["sid"], obj.get("timestamp") or None
    out = []
    if typ in ("ai-title", "custom-title"):
        title = obj.get("aiTitle") or obj.get("customTitle")
        if title and not (typ == "ai-title" and ctx.get("custom")):
            ctx["custom"] = ctx.get("custom") or typ == "custom-title"
            out.append(_ev("session_update", sid, None, "", title=str(title)[:200]))
        return out
    if typ == "bridge-session":
        if not ctx["rc"]:
            ctx["rc"] = True
            out.append(_ev("session_update", sid, ts, "Remote Control connected", rc=True))
        return out
    if typ not in ("user", "assistant"):
        return out
    cwd, branch = obj.get("cwd"), obj.get("gitBranch")
    if not ctx["agent_id"] and (cwd or branch) and (cwd, branch) != ctx["where"]:
        ctx["where"] = (cwd, branch)
        out.append(_ev("session_update", sid, ts, "", cwd=cwd or "", branch=branch or ""))
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    content = msg.get("content")
    blocks = content if isinstance(content, list) else []
    wk = ctx["worker"]
    base_data = {"agent_id": ctx["agent_id"]} if ctx["agent_id"] else {}
    if typ == "user":
        if not ctx["agent_id"]:
            prompt = sessions.user_prompt(obj)
            if prompt:
                out.append(_ev("order", sid, ts, clip(prompt, 200), prompt=prompt[:2000],
                               order_id=str(obj.get("uuid") or ""), cwd=cwd or "", branch=branch or ""))
            for b in blocks:
                if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                    continue
                tid = str(b.get("tool_use_id") or "")
                use = ctx["uses"].get(tid)
                if not use or use.get("ended"):
                    continue
                use["ended"] = True
                text = sessions._result_text(b.get("content"))
                tur = obj.get("toolUseResult") if isinstance(obj.get("toolUseResult"), dict) else {}
                wtype = use["type"] or "worker"
                worker = {"name": wtype, "type": wtype, "model": ""}
                data = {"tool_use_id": tid, "text": text[:2000], "error": bool(b.get("is_error"))}
                if tur.get("agentId"):
                    data["agent_id"] = str(tur["agentId"])
                end = _ev("worker_end", sid, ts, clip(text, 200) or f"{wtype} finished", worker, **data)
                out.append(end)
                out += verdict_events({k: v for k, v in end.items() if k != "kind"}, wtype, text)
        return out
    # ---- assistant ----
    tokens = _step_tokens(ctx, msg)
    model = msg.get("model") or ""
    mid = str(msg.get("id") or obj.get("requestId") or obj.get("uuid") or "")
    if tokens > HEAVY_TOKENS:
        out.append(_ev("alert", sid, ts, f"Heavy step: {tokens:,} tokens", wk, reason="heavy", tokens=tokens,
                       who=(wk or {}).get("name") or "main", **base_data))
    first = True
    uses = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
    for b in uses:
        name, tid = str(b.get("name") or ""), str(b.get("id") or "")
        tinput = b.get("input") if isinstance(b.get("input"), dict) else {}
        if name in AGENT_TOOLS and not ctx["agent_id"] and tid:
            ctx["uses"][tid] = {"type": str(tinput.get("subagent_type") or tinput.get("description") or "worker"),
                                "turn": mid, "ended": False}
        if tid and not seen.add("tool:" + tid):
            continue   # the hook route already reported this call
        key = (name, json.dumps(tinput, sort_keys=True, default=str)[:500])
        if ctx["streak"][0] == key:
            ctx["streak"][1] += 1
        else:
            ctx["streak"] = [key, 1]
        summary = tool_summary(name, tinput)
        out.append(_ev("tool", sid, ts, summary, wk, tool=name, tool_use_id=tid, input=_brief_input(tinput),
                       tokens=tokens if first else 0, model=model, **base_data))
        first = False
        if ctx["streak"][1] == LOOP_REPEATS:
            out.append(_ev("alert", sid, ts, f"Loop: {name} repeated {LOOP_REPEATS} times", wk, reason="loop",
                           tool=name, count=LOOP_REPEATS, who=(wk or {}).get("name") or "main", **base_data))
    if not uses:
        text = sessions.text_of(content)
        if ctx["agent_id"] or msg.get("stop_reason") not in ("end_turn", "stop_sequence"):
            if text or tokens:
                out.append(_ev("activity", sid, ts, clip(text, 120) or "Thinking", wk, tokens=tokens, model=model, **base_data))
        else:
            out.append(_ev("turn_end", sid, ts, clip(text, 200) or "Reply finished", text=text[:2000], tokens=tokens,
                           model=model))
        ctx["streak"] = [None, 0]
    return out


def _new_ctx(sid, agent_id="", worker=None):
    return {"sid": sid, "agent_id": agent_id, "worker": worker, "uses": {}, "mids": collections.deque(maxlen=400),
            "streak": [None, 0], "rc": False, "where": (None, None), "custom": False, "model_sent": False}


class _File:
    __slots__ = ("path", "kind", "offset", "mtime", "carry", "ctx", "agent_id")

    def __init__(self, path, kind, offset, ctx=None, agent_id=""):
        self.path, self.kind, self.offset, self.mtime = path, kind, offset, 0
        self.carry, self.ctx, self.agent_id = b"", ctx, agent_id


class Watchers:
    def __init__(self, hub, settings_fn=None, backfill=True, seen=None, repos_fn=None):
        self.hub = hub
        self.settings_fn = settings_fn or (lambda: {})
        self.backfill = backfill          # True: history present at start is indexed, not emitted
        self.seen = seen or SeenIds()
        self.repos_fn = repos_fn or (lambda: list(self.settings_fn().get("repos") or []))
        self.git = GitWatch(hub, self.repos_fn)
        self.files = {}                   # path -> _File (transcripts, agent transcripts, metas)
        self.main_ctx = {}                # session id -> ctx of its main transcript
        self.meta_by_tu = {}              # tool_use_id -> (agent_id, meta dict)
        self.started = set()              # agent ids with a worker_start already emitted
        self._mt = {}                     # path -> mtime signature for the small files
        self._ledgers = {}                # session -> last items json
        self._rating_keys = set()
        self._morale = {}
        self._booted = False
        self._prime = True
        self._budget = EVENTS_PER_TICK
        self._last_discover = 0.0
        self._bus_last = None
        self._stop = threading.Event()
        self._thread = None
        self.last_error = ""

    # ---------- lifecycle ----------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                self.tick()
                self._stop.wait(TICK_SECONDS)
        self._thread = threading.Thread(target=loop, daemon=True, name="troupe-face-watchers")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def tick(self):
        """One polling pass over every source. Never raises."""
        self._budget = EVENTS_PER_TICK
        for step in (self._poll_transcripts, self._poll_ledgers, self._poll_court, self._poll_roster,
                     self._poll_decrees, self._poll_bus, self._poll_git):
            try:
                step()
            except Exception as exc:   # one broken source must not stop the others
                self.last_error = f"{step.__name__}: {exc!r}"
        self._booted, self._prime = True, False

    # ---------- helpers ----------
    def _emit(self, ev, persist=True):
        self._budget -= 1
        try:
            if persist:
                self.hub.emit(ev)
            else:
                self.hub.emit(ev, persist=False)
        except Exception as exc:
            self.last_error = f"emit: {exc!r}"

    def _changed(self, path):
        """True when a small file is new or changed since the last look (the first look counts; callers check _prime)."""
        try:
            st = os.stat(path)
        except OSError:
            self._mt.pop(path, None)
            return False
        sig = (st.st_mtime_ns, st.st_size)
        if self._mt.get(path) == sig:
            return False
        self._mt[path] = sig
        return True

    def _repo_dirs(self):
        out = []
        for repo in self.repos_fn() or []:
            root = repo if os.path.isdir(os.path.join(repo, ".troupe")) else None
            if root and root not in out:
                out.append(root)
        return out

    def _court_dirs(self):
        dirs = [os.path.join(sessions.claude_home(), "kingdom")]
        dirs += [os.path.join(r, ".troupe") for r in self._repo_dirs()]
        return [d for d in dirs if os.path.isdir(d)]

    # ---------- transcripts ----------
    def _discover(self):
        roots = sessions.project_roots(self.settings_fn())
        prime_skip = self.backfill and not self._booted
        for path, _mtime, size, _folder in sessions.list_transcripts(roots):
            if path not in self.files:
                sid = os.path.basename(path)[:-len(".jsonl")]
                ctx = _new_ctx(sid)
                self.main_ctx[sid] = ctx
                self.files[path] = _File(path, "main", size if prime_skip else 0, ctx)
        for sid, path in sessions.list_subagents(roots):
            if path in self.files:
                continue
            if path.endswith(".meta.json"):
                aid = os.path.basename(path)[len("agent-"):-len(".meta.json")]
                meta = self._read_json(path)
                tu = str(meta.get("toolUseId") or "")
                if tu:
                    self.meta_by_tu[tu] = (aid, meta)
                f = _File(path, "meta", 0, None, aid)
                f.ctx = {"sid": sid, "meta": meta}
                if prime_skip:
                    self.started.add(aid)
                    f.mtime = self._mtime(path)
                self.files[path] = f
            else:
                aid = os.path.basename(path)[len("agent-"):-len(".jsonl")]
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                self.files[path] = _File(path, "agent", size if prime_skip else 0, _new_ctx(sid, aid), aid)

    @staticmethod
    def _read_json(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _mtime(path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0

    def _start_worker(self, sid, aid, meta):
        """worker_start from a subagent meta file (agentType, description, toolUseId)."""
        if aid in self.started:
            return
        self.started.add(aid)
        wtype = str(meta.get("agentType") or "worker")
        tu = str(meta.get("toolUseId") or "")
        turn = (self.main_ctx.get(sid, {}).get("uses", {}).get(tu) or {}).get("turn") or ""
        self._emit(_ev("worker_start", sid, None, clip(meta.get("description") or wtype, 200),
                       {"name": wtype, "type": wtype, "model": ""}, agent_id=aid, agent_type=wtype,
                       description=str(meta.get("description") or "")[:500], tool_use_id=tu, turn=turn))

    def _agent_ctx_worker(self, st):
        meta = self._read_json(st.path[:-len(".jsonl")] + ".meta.json")
        wtype = str(meta.get("agentType") or "worker")
        st.ctx["worker"] = {"name": wtype, "type": wtype, "model": ""}
        st.ctx["meta"] = meta
        if st.agent_id not in self.started:
            self._start_worker(st.ctx["sid"], st.agent_id,
                               meta or {"agentType": "worker", "description": "subagent"})

    def _poll_transcripts(self):
        now = time.time()
        if not self._booted or now - self._last_discover > DISCOVER_SECONDS:
            self._last_discover = now
            self._discover()
        order = {"main": 0, "meta": 1, "agent": 2}
        for path, st in sorted(self.files.items(), key=lambda kv: order[kv[1].kind]):
            if self._budget <= 0:
                return
            try:
                stat = os.stat(path)
            except OSError:
                self.files.pop(path, None)
                continue
            if st.kind == "meta":
                if stat.st_mtime_ns != st.mtime:
                    st.mtime = stat.st_mtime_ns
                    meta = self._read_json(path)
                    st.ctx["meta"] = meta
                    tu = str(meta.get("toolUseId") or "")
                    if tu:
                        self.meta_by_tu[tu] = (st.agent_id, meta)
                    if meta:
                        self._start_worker(st.ctx["sid"], st.agent_id, meta)
                continue
            if stat.st_size < st.offset:
                st.offset, st.carry = 0, b""
            if stat.st_size == st.offset:
                continue
            if st.kind == "agent" and st.ctx["worker"] is None:
                self._agent_ctx_worker(st)
            self._read_file(st, stat.st_size)

    def _read_file(self, st, size):
        try:
            with open(st.path, "rb") as fh:
                fh.seek(st.offset)
                chunk = fh.read(min(READ_CHUNK, size - st.offset))
        except OSError:
            return
        data = st.carry + chunk
        base = st.offset - len(st.carry)
        lines = data.split(b"\n")
        tail = lines.pop()               # incomplete last line (or b"" when the chunk ended on a newline)
        consumed = 0
        for raw in lines:
            if self._budget <= 0:        # budget spent: pick up from this line next tick
                st.offset, st.carry = base + consumed, b""
                return
            consumed += len(raw) + 1
            if not raw.strip():
                continue
            obj = sessions.loads(raw.decode("utf-8", errors="replace"))
            if not obj:
                continue
            try:
                self._handle(st, obj)
            except Exception as exc:
                self.last_error = f"line: {exc!r}"
        st.offset += len(chunk)
        st.carry = tail if len(tail) < 8 * READ_CHUNK else b""

    def _handle(self, st, obj):
        ctx = st.ctx
        if st.kind == "agent" and not ctx["model_sent"]:
            model = (obj.get("message") or {}).get("model") if isinstance(obj.get("message"), dict) else ""
            if model:
                ctx["model_sent"] = True
                w = dict(ctx["worker"], model=model)
                ctx["worker"] = w
                meta = ctx.get("meta") or {}
                self._emit(_ev("worker_start", ctx["sid"], None, "", w, agent_id=st.agent_id, model=model,
                               agent_type=w["type"], tool_use_id=str(meta.get("toolUseId") or "")))
        for ev in transcript_events(ctx, obj, self.seen):
            self._emit(ev)
            if ev["kind"] == "tool" and ev["data"].get("tool") in AGENT_TOOLS and not ctx["agent_id"]:
                known = self.meta_by_tu.get(ev["data"].get("tool_use_id"))
                if known:   # the worker's meta file is already on disk: open its card right away
                    self._start_worker(ctx["sid"], known[0], known[1])

    # ---------- ledgers ----------
    def _poll_ledgers(self):
        dirs = [os.path.join(d, "runs") for d in self._court_dirs()]
        files = []
        for d in dirs:
            for e in sessions.scan_dir(d):
                if e.name.endswith(".md"):
                    files.append(e.path)
        for path in files:
            if self._budget <= 0:
                return
            if not self._changed(path):
                continue
            sid = os.path.basename(path)[:-3]
            live = time.time() - self._mtime(path) / 1e9 < sessions.LIVE_SECONDS
            if self._prime and not live:
                continue          # at start only live sessions get a ledger flow (no synthetic-flow flood)
            items = court.parse_ledger(court.read_text(path))
            blob = json.dumps(items, sort_keys=True)
            if not items or self._ledgers.get(sid) == blob:
                continue
            self._ledgers[sid] = blob
            done = sum(1 for i in items if i["state"] == "done")
            self._emit({"source": "ledger", "session": sid, "kind": "ledger_update",
                        "summary": f"Ledger {done}/{len(items)} done", "data": {"items": items, "path": path}},
                       persist=not self._prime)

    # ---------- ratings, morale, lessons, roster ----------
    def _poll_court(self):
        for d in self._court_dirs():
            rp = os.path.join(d, "RATINGS.md")
            if self._changed(rp):
                rows = court.parse_ratings(court.read_text(rp))
                new = [r for r in rows if (rp, json.dumps(r, sort_keys=True)) not in self._rating_keys]
                for r in rows:
                    self._rating_keys.add((rp, json.dumps(r, sort_keys=True)))
                if self._prime:
                    new = new[-PRIME_RATINGS:]
                for r in new:
                    self._emit({"source": "court", "kind": "rating", "summary": f"{r['worker']} rated {r['score']:g}",
                                "data": dict(r)}, persist=not self._prime)
            mp = os.path.join(d, "MORALE.md")
            if self._changed(mp):
                board = court.parse_morale(court.read_text(mp))
                self._emit({"source": "court", "kind": "morale", "summary": "Morale board updated",
                            "data": {"what": "morale", "workers": board}}, persist=not self._prime)
                if not self._prime:
                    for name, entry in board.items():
                        if self._morale.get(name) != entry:
                            self._emit({"source": "court", "kind": "morale", "summary": f"{name} morale",
                                        "data": dict(entry, what="worker", worker=name)})
                self._morale.update(board)
            for e in sessions.scan_dir(os.path.join(d, "lessons")):
                if e.name.endswith(".md") and self._changed(e.path) and not self._prime:
                    self._emit({"source": "court", "kind": "morale", "summary": f"Lesson added: {e.name[:-3]}",
                                "data": {"what": "lesson", "file": e.name}})

    def _poll_roster(self):
        changed = []
        workers = None
        for d in self._court_dirs():
            p = os.path.join(d, "ROSTER.md")
            if self._changed(p):
                changed.append("ROSTER.md")
                workers = True
        home = sessions.claude_home()
        paths_ = [os.path.join(home, "settings.json")]
        paths_ += [e.path for e in sessions.scan_dir(os.path.join(home, "agents")) if e.name.endswith(".md")]
        for p in paths_:
            if self._changed(p):
                changed.append(os.path.basename(p))
        if workers:
            roster, seen = [], set()
            for d in self._court_dirs():
                for w in court.parse_roster(court.read_text(os.path.join(d, "ROSTER.md"))):
                    if w["worker"] not in seen:
                        seen.add(w["worker"])
                        roster.append(w)
            self._emit({"source": "court", "kind": "morale", "summary": "Roster loaded",
                        "data": {"what": "roster", "workers": roster}}, persist=not self._prime)
        if changed and not self._prime:
            names = sorted(set(changed))
            self._emit({"source": "court", "kind": "roster_change", "summary": "Worker logic changed: " + ", ".join(names[:6]),
                        "data": {"files": names}})

    def _poll_decrees(self):
        for d in self._court_dirs():
            for e in sessions.scan_dir(os.path.join(d, "state")):
                if not e.name.endswith(".json") or not self._changed(e.path):
                    continue
                if self._prime and time.time() - self._mtime(e.path) / 1e9 > 86400:
                    continue      # at start only recent sessions get a decree (keeps the session list clean)
                decree = court.read_decree(e.path)
                if decree is None:
                    continue
                self._emit({"source": "court", "session": e.name[:-5], "kind": "morale",
                            "summary": "Decree: commit " + ("yes" if decree["allow_commit"] else "no") +
                                       ", push " + ("yes" if decree["allow_push"] else "no"),
                            "data": {"what": "decree", "decree": decree}}, persist=not self._prime)

    # ---------- bus ----------
    def _poll_bus(self):
        path = paths.bus_db()
        if not os.path.exists(path):
            return
        conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=2)
        try:
            if self._bus_last is None:
                top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]
                self._bus_last = max(0, top - 20) if self._prime else 0
            rows = conn.execute("SELECT id, ts, sender, recipient, thread, body FROM messages WHERE id > ? "
                                "ORDER BY id LIMIT 50", (self._bus_last,)).fetchall()
        except sqlite3.Error:
            return
        finally:
            conn.close()
        for mid, ts, sender, to, thread, body in rows:
            self._bus_last = mid
            self._emit({"source": "court", "kind": "message", "summary": clip(body, 200),
                        "data": {"id": mid, "sender": sender or "", "to": to or "", "thread": thread or "",
                                 "text": str(body or "")[:2000]}}, persist=not self._prime)

    # ---------- git ----------
    def _poll_git(self):
        self.git.tick(prime=self._prime)
