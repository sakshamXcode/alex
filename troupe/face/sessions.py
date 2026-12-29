"""Session index for the Face: every Claude session on disk (+ Codex), search, and a transcript normaliser.

Claude transcripts live in ~/.claude/projects/<folder>/<session>.jsonl (+ <session>/subagents/agent-<id>.jsonl).
The format is internal to Claude Code, so everything here is tolerant: unknown entries are skipped, nothing raises.
Stdlib only.
"""
import datetime
import json
import os
import re
import time

from troupe import osal

LIVE_SECONDS = 120


def running_owner(sid, proc_root="/proc", me=None):
    """Who is running Claude on session `sid` RIGHT NOW? None (nobody), "face" (one of Face's own chats) or
    "external" (VS Code, a terminal...). A recent file write alone proves nothing: a chat that was just closed in
    VS Code and moved to Face is not running anywhere, so continuing it must continue the SAME session.
    A running claude exposes its session id in its command line or through an open file (its task directory)."""
    me = me or os.getpid()
    sid = str(sid or "")
    if len(sid) < 8:
        return None
    uid, ppid_of, hits = osal.current_uid(), {}, []
    names = []
    if osal.OS != "linux":      # no /proc: match the session id on command lines only (no open-file check)
        for p in osal.own_processes(max_age=2.0):
            ppid_of[p["pid"]] = p["ppid"]
            cmd = p.get("cmdline") or ""
            if "claude" in cmd and sid in cmd:
                hits.append(p["pid"])
    else:
        try:
            names = [n for n in os.listdir(proc_root) if n.isdigit()]
        except OSError:
            return None
    for name in names:
        base = os.path.join(proc_root, name)
        try:
            if os.stat(base).st_uid != uid:
                continue
            with open(os.path.join(base, "stat"), encoding="utf-8", errors="replace") as fh:
                ppid_of[int(name)] = int(fh.read().rsplit(")", 1)[1].split()[1])
            with open(os.path.join(base, "cmdline"), "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except (OSError, ValueError, IndexError):
            continue
        if "claude" not in cmd:
            continue
        found = sid in cmd
        if not found:
            try:
                for fd in os.listdir(os.path.join(base, "fd")):
                    try:
                        if sid in os.readlink(os.path.join(base, "fd", fd)):
                            found = True
                            break
                    except OSError:
                        continue
            except OSError:
                pass
        if found:
            hits.append(int(name))
    def under_face(pid):
        hops = 0
        while pid and hops < 20:
            if pid == me:
                return True
            pid, hops = ppid_of.get(pid), hops + 1
        return False
    if any(not under_face(p) for p in hits):
        return "external"
    return "face" if hits else None
HEAD_BYTES = 128 * 1024
TAIL_BYTES = 1024 * 1024
SPEND_MAX_BYTES = 3 * 1024 * 1024
TEXT_CAP = 20000
MESSAGE_CAP = 4000
PAGE_DEFAULT = 80
PAGE_MAX = 400
PAGE_TEXT = 4000   # per-message text/output in a page; the full text is one `expand` call away
ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,160}$")
SKIP_PROMPT = ("<local-command", "Caveat:", "<system-reminder", "[Request interrupted", "<command-stdout")


def claude_home():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def codex_home():
    return os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")


def project_roots(settings=None):
    """~/.claude/projects plus any configured `watch_roots` (dirs laid out as <folder>/<session>.jsonl)."""
    roots = [os.path.join(claude_home(), "projects")]
    for r in (settings or {}).get("watch_roots") or []:
        r = os.path.expanduser(str(r))
        if r not in roots:
            roots.append(r)
    return roots


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def clip(text, n=200):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def cap(value, n=TEXT_CAP, depth=0):
    if isinstance(value, str):
        return value if len(value) <= n else value[:n] + "…"
    if depth < 4 and isinstance(value, dict):
        return {k: cap(v, n, depth + 1) for k, v in list(value.items())[:60]}
    if depth < 4 and isinstance(value, list):
        return [cap(v, n, depth + 1) for v in value[:60]]
    return value


def loads(line):
    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def scan_dir(path):
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


def list_transcripts(roots):
    """[(path, mtime, size, folder)] for every top-level <root>/<folder>/<session>.jsonl."""
    out = []
    for root in roots:
        for d in scan_dir(root):
            if not d.is_dir():
                continue
            for f in scan_dir(d.path):
                if f.name.endswith(".jsonl") and f.is_file():
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    out.append((f.path, st.st_mtime, st.st_size, d.path))
    return out


def list_subagents(roots):
    """[(session_id, path)] for agent-*.jsonl and agent-*.meta.json under <folder>/<session>/subagents/."""
    out = []
    for root in roots:
        for d in scan_dir(root):
            if not d.is_dir():
                continue
            for s in scan_dir(d.path):
                if not s.is_dir():
                    continue
                sub = os.path.join(s.path, "subagents")
                for f in scan_dir(sub):
                    if f.name.startswith("agent-") and (f.name.endswith(".jsonl") or f.name.endswith(".meta.json")):
                        out.append((s.name, f.path))
    return out


def text_of(content):
    """Plain text of a message `content` (string or list of blocks)."""
    if isinstance(content, str):
        return content
    parts = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict) and b.get("type") == "text":
                parts.append(str(b.get("text") or ""))
    return "\n".join(p for p in parts if p)


def user_prompt(obj):
    """The human prompt of a `user` entry, or '' for tool results / meta / system chatter."""
    if obj.get("type") != "user" or obj.get("isMeta") or obj.get("isSidechain") or obj.get("isCompactSummary"):
        return ""
    msg = obj.get("message")
    text = text_of(msg.get("content")).strip() if isinstance(msg, dict) else ""
    return "" if not text or text.startswith(SKIP_PROMPT) else text


def _read_range(path, start, n):
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            return fh.read(n).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _usage_tokens(msg):
    u = msg.get("usage") if isinstance(msg, dict) else None
    if not isinstance(u, dict):
        return 0
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens")
               if isinstance(u.get(k), (int, float)))


def light_meta(path, size):
    """Cheap per-file summary: head (first prompt, cwd, branch) + tail (titles, Remote Control) + spend when small."""
    meta = {"title": "", "cwd": "", "branch": "", "rc": False, "spend": None, "prompt": ""}
    head = _read_range(path, 0, HEAD_BYTES)
    tail = _read_range(path, max(0, size - TAIL_BYTES), TAIL_BYTES) if size > HEAD_BYTES else ""
    ai = custom = ""
    for chunk, is_tail in ((head, False), (tail, True)):
        lines = chunk.split("\n")
        if is_tail and size > TAIL_BYTES:
            lines = lines[1:]  # first line is cut mid-way
        for line in lines:
            if not line:
                continue
            if is_tail and not ("ai-title" in line or "custom-title" in line or "bridge-session" in line):
                continue
            obj = loads(line)
            if not obj:
                continue
            t = obj.get("type")
            if t == "ai-title" and obj.get("aiTitle"):
                ai = str(obj["aiTitle"])
            elif t == "custom-title" and obj.get("customTitle"):
                custom = str(obj["customTitle"])
            elif t == "bridge-session":
                meta["rc"] = True
            elif not is_tail:
                if not meta["cwd"] and obj.get("cwd"):
                    meta["cwd"] = str(obj["cwd"])
                if not meta["branch"] and obj.get("gitBranch"):
                    meta["branch"] = str(obj["gitBranch"])
                if not meta["prompt"]:
                    meta["prompt"] = clip(user_prompt(obj), 120)
    if not meta["cwd"]:   # a huge first message can push the first cwd past the head window: look in the tail
        m = re.search(r'"cwd":"((?:[^"\\]|\\.)+)"', tail) or re.search(r'"cwd":"((?:[^"\\]|\\.)+)"', head)
        if m:
            meta["cwd"] = m.group(1)
    # ALEX's front desk prefixes each prompt with "[context: …]"; show the user's words as the title.
    raw = meta["prompt"] or ""
    meta["prompt"] = re.sub(r"^\s*\[context:[^\]]*\]\s*", "", raw)
    meta["title"] = custom or ai or (("ALEX · " if meta["prompt"] != raw else "") + meta["prompt"])
    if size <= SPEND_MAX_BYTES:
        total, seen = 0, set()
        for line in (head if size <= HEAD_BYTES else _read_range(path, 0, size)).split("\n"):
            if '"usage"' not in line:
                continue
            obj = loads(line)
            msg = obj.get("message") if obj else None
            if isinstance(msg, dict):
                mid = msg.get("id") or obj.get("uuid")
                if mid not in seen:
                    seen.add(mid)
                    total += _usage_tokens(msg)
        meta["spend"] = total
    return meta


class SessionIndex:
    """All sessions on disk. `settings_fn` -> live settings dict; `names_fn` -> {session_id: renamed title}."""

    def __init__(self, settings_fn=None, names_fn=None, hub=None, codex=None):
        self.settings_fn = settings_fn or (lambda: {})
        self.names_fn = names_fn or (lambda: {})
        self.hub = hub
        self.codex = codex     # a codex_chat.CodexChat (or None)
        self._cache = {}       # path -> (mtime, size, meta)

    # ---------- helpers ----------
    def roots(self):
        return project_roots(self.settings_fn())

    def _meta(self, path, mtime, size):
        hit = self._cache.get(path)
        if hit and hit[0] == mtime and hit[1] == size:
            return hit[2]
        meta = light_meta(path, size)
        self._cache[path] = (mtime, size, meta)
        return meta

    def _row(self, path, mtime, size):
        sid = os.path.basename(path)[:-len(".jsonl")]
        meta = self._meta(path, mtime, size)
        age = time.time() - mtime
        state = "working" if age < 15 else "idle"
        if self.hub is not None:
            try:
                hs = self.hub.session_state(sid)
            except Exception:
                hs = None
            if hs and age < LIVE_SECONDS:
                state = hs.get("state") or state
        cwd = meta["cwd"]
        return {"source": "claude", "id": sid, "title": self.names_fn().get(sid) or meta["title"] or "",
                "cwd": cwd, "repo": os.path.basename(cwd.rstrip("/")) if cwd else "", "branch": meta["branch"],
                "updated": iso(mtime), "live": age < LIVE_SECONDS, "state": state if age < LIVE_SECONDS else "idle",
                "rc": meta["rc"], "spend": meta["spend"]}

    def recent_cwds(self, limit=40):
        """Distinct cwds of the most recently touched sessions (for the git watcher)."""
        files = sorted(list_transcripts(self.roots()), key=lambda r: r[1], reverse=True)
        seen, out = set(), []
        for path, mtime, size, _ in files[:200]:
            cwd = self._meta(path, mtime, size)["cwd"]
            if cwd and cwd not in seen:
                seen.add(cwd)
                out.append(cwd)
                if len(out) >= limit:
                    break
        return out

    # ---------- listing / search ----------
    def claude_rows(self, q="", limit=200, budget=6.0):
        files = sorted(list_transcripts(self.roots()), key=lambda r: r[1], reverse=True)
        q = (q or "").strip().lower()
        rows, rest = [], []
        for path, mtime, size, _ in files:
            if not q:
                rows.append(self._row(path, mtime, size))
                if len(rows) >= limit:
                    return rows
                continue
            row = self._row(path, mtime, size)
            if q in row["title"].lower() or q in row["repo"].lower() or q in row["cwd"].lower() or q in row["id"].lower():
                row["match"] = "title"
                rows.append(row)
                if len(rows) >= limit:
                    return rows
            else:
                rest.append((path, row))
        deadline = time.time() + budget  # content grep: streamed, stops at the limit or the time budget
        if q and len(q) >= 3:
            for path, row in rest:
                if len(rows) >= limit or time.time() > deadline:
                    break
                snippet = grep_file(path, q, deadline)
                if snippet:
                    rows.append(dict(row, match="content", snippet=snippet))
        return rows

    def codex_rows(self, q="", limit=200, use_manager=False):
        raw = []
        if use_manager and self.codex is not None:
            try:
                raw = self.codex.list_history(q, limit)
            except Exception:
                raw = []
        if not raw:
            raw = codex_index_rows(q, limit)
        now = time.time()
        rows = []
        for r in raw[:limit]:
            upd = r.get("updated")
            upd_s = str(upd) if upd else ""
            try:
                age = now - datetime.datetime.fromisoformat(upd_s.replace("Z", "+00:00")).timestamp()
            except ValueError:
                age = 1e9
            cwd = r.get("cwd") or ""
            rows.append({"source": "codex", "id": r.get("id"), "title": r.get("title") or r.get("id"), "cwd": cwd,
                         "repo": os.path.basename(cwd.rstrip("/")) if cwd else "", "branch": "", "updated": upd_s,
                         "live": age < LIVE_SECONDS, "state": "idle", "rc": False, "spend": None})
        return rows

    def list(self, q="", source="", limit=200):
        limit = max(1, min(int(limit or 200), 1000))
        rows = []
        if source in ("", "claude"):
            rows += self.claude_rows(q, limit)
        if source in ("", "codex"):
            rows += self.codex_rows(q, limit)  # local index only; listing never starts an app-server
        rows.sort(key=lambda r: str(r.get("updated") or ""), reverse=True)
        return rows[:limit]

    def find(self, source, sid):
        """Row for one session (claude or codex), or None."""
        if source == "claude":
            for path, mtime, size, _ in list_transcripts(self.roots()):
                if os.path.basename(path) == sid + ".jsonl":
                    return self._row(path, mtime, size)
            return None
        for r in self.codex_rows("", 1000):
            if r["id"] == sid:
                return r
        return None


def grep_file(path, needle, deadline, max_bytes=40 * 1024 * 1024):
    """Snippet around the first message text containing `needle` (lowercase), streamed line by line."""
    read = 0
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                read += len(line)
                if read > max_bytes or time.time() > deadline:
                    return ""
                if needle not in line.lower():
                    continue
                obj = loads(line)
                msg = obj.get("message") if obj else None
                if not isinstance(msg, dict):
                    continue
                text = text_of(msg.get("content"))
                i = text.lower().find(needle)
                if i >= 0:
                    return clip(text[max(0, i - 60): i + 100], 160)
    except OSError:
        pass
    return ""


def codex_index_rows(q="", limit=200):
    path = os.path.join(codex_home(), "session_index.jsonl")
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                r = loads(line)
                if not r or not r.get("id"):
                    continue
                title = r.get("thread_name") or r.get("id")
                if q and q.lower() not in str(title).lower():
                    continue
                rows.append({"source": "codex", "id": r["id"], "title": title, "cwd": "", "updated": r.get("updated_at")})
    except OSError:
        return []
    rows.sort(key=lambda r: str(r["updated"] or ""), reverse=True)
    return rows[:limit]


# ---------- transcript lookup + normaliser ----------
def find_claude_path(roots, sid):
    """Path of a session transcript, or of a subagent transcript when `sid` is an agent id ('agent-x' or 'x')."""
    if not ID_RE.match(sid or ""):
        return None
    for root in roots:
        for d in scan_dir(root):
            if not d.is_dir():
                continue
            p = os.path.join(d.path, sid + ".jsonl")
            if os.path.isfile(p):
                return p
    agent = sid if sid.startswith("agent-") else "agent-" + sid
    for root in roots:
        for d in scan_dir(root):
            if not d.is_dir():
                continue
            for s in scan_dir(d.path):
                if s.is_dir():
                    p = os.path.join(s.path, "subagents", agent + ".jsonl")
                    if os.path.isfile(p):
                        return p
    return None


def find_codex_path(sid):
    if not ID_RE.match(sid or ""):
        return None
    for sub in ("sessions", "archived_sessions"):
        base = os.path.join(codex_home(), sub)
        for dirpath, _dirs, files in os.walk(base):
            if dirpath[len(base):].count(os.sep) > 4:
                continue
            for f in files:
                if f.startswith("rollout-") and f.endswith(".jsonl") and sid in f:
                    return os.path.join(dirpath, f)
    return None


def subagents_of(path):
    """Subagents recorded next to a session transcript: [{id, agent_type, description, tool_use_id}]."""
    out = []
    sub = os.path.join(path[:-len(".jsonl")], "subagents")
    for f in scan_dir(sub):
        if f.name.startswith("agent-") and f.name.endswith(".meta.json"):
            try:
                with open(f.path, encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                meta = {}
            if isinstance(meta, dict):
                out.append({"id": f.name[len("agent-"):-len(".meta.json")], "agent_type": meta.get("agentType") or "",
                            "description": clip(meta.get("description"), 200), "tool_use_id": meta.get("toolUseId") or ""})
    return sorted(out, key=lambda r: r["id"])


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") if isinstance(b, dict) else str(b) for b in content
                         if not isinstance(b, dict) or b.get("type") in ("text", None))
    return "" if content is None else json.dumps(content, ensure_ascii=False, default=str)


def normalise_claude(path, limit=MESSAGE_CAP):
    """-> [{role, kind, text, tool, input, output, ts, parent, id}]; tool results are merged into their tool card."""
    messages, by_tool = [], {}
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return messages
    with fh:
        for line in fh:
            if len(messages) >= limit:
                break
            obj = loads(line)
            if not obj or obj.get("type") not in ("user", "assistant"):
                continue
            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue
            role = "user" if obj["type"] == "user" else "assistant"
            ts = obj.get("timestamp") or ""
            parent = obj.get("parent_tool_use_id") or obj.get("parentToolUseID") or ""
            content = msg.get("content")
            base = {"role": role, "tool": "", "input": None, "output": "", "ts": ts, "parent": parent, "id": ""}
            if isinstance(content, str):
                kind = "summary" if obj.get("isCompactSummary") else "text"
                messages.append(dict(base, kind=kind, text=cap(content)))
                continue
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                t = b.get("type")
                if t == "text":
                    kind = "summary" if obj.get("isCompactSummary") else "text"
                    messages.append(dict(base, kind=kind, text=cap(str(b.get("text") or ""))))
                elif t == "thinking":
                    messages.append(dict(base, kind="thinking", text=cap(str(b.get("thinking") or ""))))
                elif t == "tool_use":
                    m = dict(base, kind="tool", text="", tool=str(b.get("name") or ""), input=cap(b.get("input"), 4000),
                             id=str(b.get("id") or ""))
                    messages.append(m)
                    if m["id"]:
                        by_tool[m["id"]] = m
                elif t == "tool_result":
                    out = cap(_result_text(b.get("content")))
                    m = by_tool.get(str(b.get("tool_use_id") or ""))
                    if m is not None:
                        m["output"] = out
                        if b.get("is_error"):
                            m["error"] = True
                    else:
                        messages.append(dict(base, kind="tool_result", text=out, id=str(b.get("tool_use_id") or "")))
                elif t == "image":
                    messages.append(dict(base, kind="image", text="[image]"))
    return messages


def normalise_codex(path, limit=MESSAGE_CAP):
    """Codex rollout lines (`response_item` payloads) -> the same message shape; tolerant of other versions."""
    messages, by_call = [], {}
    meta = {}
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return messages, meta
    with fh:
        for line in fh:
            if len(messages) >= limit:
                break
            obj = loads(line)
            if not obj:
                continue
            p = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
            ts = obj.get("timestamp") or ""
            if obj.get("type") == "session_meta":
                meta = {"cwd": p.get("cwd") or "", "id": p.get("id") or ""}
                continue
            t = p.get("type")
            base = {"tool": "", "input": None, "output": "", "ts": ts, "parent": "", "id": ""}
            if t == "message":
                role = p.get("role") or "assistant"
                parts = p.get("content") if isinstance(p.get("content"), list) else []
                text = "\n".join(str(b.get("text") or "") for b in parts
                                 if isinstance(b, dict) and b.get("type") in ("input_text", "output_text", "text"))
                if text:
                    messages.append(dict(base, role="user" if role == "user" else "assistant", kind="text", text=cap(text)))
            elif t in ("function_call", "custom_tool_call", "local_shell_call"):
                m = dict(base, role="assistant", kind="tool", text="", tool=str(p.get("name") or t),
                         input=cap(p.get("arguments") or p.get("input") or p.get("action")), id=str(p.get("call_id") or ""))
                messages.append(m)
                if m["id"]:
                    by_call[m["id"]] = m
            elif t in ("function_call_output", "custom_tool_call_output"):
                m = by_call.get(str(p.get("call_id") or ""))
                out = cap(_result_text(p.get("output")))
                if m is not None:
                    m["output"] = out
                else:
                    messages.append(dict(base, role="user", kind="tool_result", text=out))
            elif t == "reasoning":
                text = " ".join(str(s.get("text") or "") for s in (p.get("summary") or []) if isinstance(s, dict))
                if text:
                    messages.append(dict(base, role="assistant", kind="thinking", text=cap(text)))
    return messages, meta


def transcript(index, source, sid):
    """GET /api/sessions/<source>/<id> body, or None when the transcript is not on disk."""
    if source == "claude":
        path = find_claude_path(index.roots(), sid)
        if not path:
            return None
        is_agent = os.path.basename(path).startswith("agent-")
        msgs = normalise_claude(path)
        meta = {"source": "claude", "id": sid, "subagent": is_agent}
        if is_agent:
            mp = path[:-len(".jsonl")] + ".meta.json"
            try:
                with open(mp, encoding="utf-8") as fh:
                    am = json.load(fh)
            except (OSError, ValueError):
                am = {}
            if isinstance(am, dict):
                meta.update(agent_type=am.get("agentType") or "", description=clip(am.get("description"), 200),
                            tool_use_id=am.get("toolUseId") or "")
            meta["title"] = meta.get("agent_type") or sid
        else:
            row = index.find("claude", sid) or {}
            meta.update(row)
            meta["subagents"] = subagents_of(path)
        meta["messages"] = len(msgs)
        return {"meta": meta, "messages": msgs}
    if source == "codex":
        path = find_codex_path(sid)
        if not path:
            return None
        msgs, cmeta = normalise_codex(path)
        row = index.find("codex", sid) or {"source": "codex", "id": sid}
        row = dict(row, cwd=row.get("cwd") or cmeta.get("cwd") or "", messages=len(msgs))
        return {"meta": row, "messages": msgs}
    return None


def _page_slim(m, i):
    """One message for a page: absolute index `i`, long text/output trimmed with a flag (never dropped)."""
    out = dict(m, i=i)
    for key in ("text", "output"):
        val = m.get(key)
        if isinstance(val, str) and len(val) > PAGE_TEXT:
            out[key] = val[:PAGE_TEXT] + "…"
            out["truncated"] = True
            out[key + "_len"] = len(val)
    return out


def transcript_page(index, source, sid, limit=PAGE_DEFAULT, before=None, expand=None):
    """Paged transcript: the newest `limit` messages (older than index `before` when given) + has_more / next_before / total.

    `expand=<i>` returns {"i", "text", "output"} untrimmed for that message. None when the transcript is not on disk.
    """
    data = transcript(index, source, sid)
    if data is None:
        return None
    msgs = data["messages"]
    total = len(msgs)
    if expand is not None:
        m = msgs[expand] if 0 <= expand < total else {}
        return {"i": expand, "text": m.get("text") or "", "output": m.get("output") or "", "input": m.get("input")}
    limit = max(1, min(PAGE_MAX, limit))
    end = total if before is None else max(0, min(total, before))
    start = max(0, end - limit)
    meta = dict(data["meta"], total=total, has_more=start > 0, next_before=start)
    return {"meta": meta, "messages": [_page_slim(m, i) for i, m in enumerate(msgs[start:end], start)]}


def to_markdown(data):
    """Markdown export of a normalised transcript."""
    meta = data.get("meta") or {}
    out = [f"# {meta.get('title') or meta.get('id') or 'session'}", ""]
    for m in data.get("messages") or []:
        who = "You" if m["role"] == "user" else "Assistant"
        if m["kind"] == "tool":
            out += [f"**Tool: {m['tool']}**", "```", json.dumps(m.get("input"), ensure_ascii=False)[:1000], "```"]
            if m.get("output"):
                out += ["```", str(m["output"])[:2000], "```"]
        elif m["kind"] == "thinking":
            out += [f"_{who} (thinking):_ {clip(m['text'], 500)}"]
        else:
            out += [f"**{who}:**", "", m.get("text") or ""]
        out.append("")
    return "\n".join(out)
