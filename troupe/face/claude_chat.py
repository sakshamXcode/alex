"""Claude connector: one `claude -p --input-format stream-json --output-format stream-json` child per open chat.

Turns go in as stream-json user lines; stdout lines become hub events (chat_delta, chat_message, tool, turn_end,
session_update, error). Approvals go through --permission-prompt-tool (approve_mcp.py) or the PermissionRequest hook
(settings approval_route), AskUserQuestion through a PreToolUse hook; never the undocumented control_request protocol. Interrupt = SIGINT to the child.
Stdlib only.
"""
import base64
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

from .. import osal, paths

IDLE_SECONDS = 600
MODELS = ["sonnet", "opus", "haiku"]
MODES = ["acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"]   # claude --help --permission-mode choices
HOOK_TIMEOUT = 600


def _clip(text, n=200):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _version_key(path):
    m = re.search(r"claude-code-([\d.]+)", path)
    return tuple(int(p) for p in m.group(1).split(".") if p.isdigit()) if m else ()


def find_claude(settings=None):
    """settings.claude_bin, else PATH, else the newest VS Code extension's native binary; None when absent."""
    configured = (settings or {}).get("claude_bin")
    if configured:
        return configured
    found = shutil.which("claude")
    if found:
        return found
    pattern = os.path.expanduser("~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude")
    hits = sorted(glob.glob(pattern + (".exe" if osal.OS == "windows" else "")), key=_version_key)
    return hits[-1] if hits else None


def troupe_command():
    """Absolute command for hooks: they run in the project's cwd, where `-m troupe` may not import."""
    launcher = os.path.join(os.path.dirname(paths.PACKAGE_DIR), "bin", "troupe")
    if os.path.exists(launcher):
        return osal.hook_shell_join([sys.executable, launcher])
    return osal.hook_shell_join([sys.executable, "-m", "troupe"])


def face_settings(effort=None, route="mcp_tool", guard=False):
    """--settings JSON for Face-run sessions. AskUserQuestion always goes through the PreToolUse hook;
    approvals use the PermissionRequest hook only on route "hook" (the default "mcp_tool" uses
    --permission-prompt-tool, because the hook may not fire under -p)."""
    cmd = troupe_command()
    cfg = {"hooks": {
        "PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [{
            "type": "command", "command": f"{cmd} hook ask", "timeout": HOOK_TIMEOUT}]}],
    }}
    if guard:                     # chats ALEX runs: system config, secrets, off-limits folders, commit and push are refused
        rails = os.path.join(paths.PACKAGE_DIR, "alex", "rails.py")
        cfg["disableAllHooks"] = False      # the command line outranks settings files, so none can turn this off
        cfg["hooks"]["PreToolUse"].append({"matcher": "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit|Read|Grep|"
                                                      "WebFetch|mcp__.*", "hooks": [{
            "type": "command", "command": osal.hook_shell_join([sys.executable, rails]), "timeout": 10,
            "onFailure": "block"}]})            # no guard, no tool
    if route == "hook":
        cfg["hooks"]["PermissionRequest"] = [{"hooks": [{
            "type": "command", "command": f"{cmd} hook approve", "timeout": HOOK_TIMEOUT}]}]
    if effort:
        cfg["effortLevel"] = effort   # UNCONFIRMED setting name; ignored by the CLI if unknown
    return json.dumps(cfg)


def mcp_config(chat=None):
    """--mcp-config JSON for the approval MCP server (approve_mcp.py). The env tells each Allow/Deny request which
    Face chat it came from, so the Desk can draw the card in that chat and the "waiting on you" chip can open it."""
    script = os.path.join(paths.PACKAGE_DIR, "face", "approve_mcp.py")
    server = {"command": sys.executable, "args": [script]}
    if chat:
        server["env"] = chat_env(chat)
    return json.dumps({"mcpServers": {"troupe_face": server}})


def user_path(base=None):
    """The service starts with a bare PATH (system Node v12 can't parse modern JS). Put the user's own user-level
    tools first, as in his terminal: newest ~/.nvm Node, ~/.local/bin."""
    import glob
    base = base if base is not None else os.environ.get("PATH", "")
    home = os.path.expanduser("~")
    extra = []
    nvm = sorted(glob.glob(os.path.join(home, ".nvm", "versions", "node", "v*", "bin")),
                 key=lambda p: [int(x) for x in re.findall(r"\d+", os.path.basename(os.path.dirname(p)))] or [0])
    if nvm:
        extra.append(nvm[-1])
    extra.append(os.path.join(home, ".local", "bin"))
    parts = [p for p in base.split(os.pathsep) if p]
    return os.pathsep.join([p for p in extra if os.path.isdir(p) and p not in parts] + parts)


def chat_env(chat):
    return {"TROUPE_FACE_CHAT": str(chat.get("id") or ""), "TROUPE_FACE_SESSION": str(chat.get("session_id") or "")}


def user_line(text, attachments=None):
    content = []
    for att in attachments or []:
        mime = att.get("mime") or "application/octet-stream"
        data = att.get("base64") or ""
        if mime.startswith("image/"):
            content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}})
        else:
            try:
                body = base64.b64decode(data).decode("utf-8")
            except Exception:
                body = "(binary file not shown)"
            content.append({"type": "text", "text": f"[attached file {att.get('name', 'file')}]\n{body}"})
    content.append({"type": "text", "text": text})
    return {"type": "user", "message": {"role": "user", "content": content}}


class ClaudeChat:
    ai = "claude"

    def __init__(self, hub, settings=None):
        self.hub = hub
        self.settings = settings or {}
        self.chats = {}
        self._mu = threading.Lock()
        self._reaper = None

    # ---------- plumbing ----------
    def _emit(self, chat, kind, summary="", **data):
        event = {"source": "claude", "session": chat["session_id"] or chat["id"], "kind": kind,
                 "summary": _clip(summary), "data": dict(data, chat_id=chat["id"])}
        if data.get("parent"):
            event["parent"] = data["parent"]
        try:
            self.hub.emit(event)
        except Exception:
            pass

    def _args(self, chat):
        binary = find_claude(self.settings)
        if not binary:
            raise RuntimeError("claude CLI not found (set claude_bin in settings)")
        args = [*osal.program(binary), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--include-hook-events", "--forward-subagent-text"]
        if chat["resumed"]:
            args += ["--resume", chat["session_id"]]
            if chat["fork"] and not chat["forked"]:
                args.append("--fork-session")   # first spawn only; later respawns resume the fork's own id
        else:
            args += ["--session-id", chat["session_id"]]
        if chat["opts"].get("model"):
            args += ["--model", chat["opts"]["model"]]
        if chat["opts"].get("mode"):
            args += ["--permission-mode", chat["opts"]["mode"]]
        for d in chat["add_dirs"]:
            args += ["--add-dir", d]
        if chat["opts"].get("allowed_tools"):        # pre-approved (a background tracker must never block on Allow)
            args += ["--allowedTools", *chat["opts"]["allowed_tools"]]
        if chat["opts"].get("disallowed_tools"):
            args += ["--disallowedTools", *chat["opts"]["disallowed_tools"]]
        route = self.settings.get("approval_route") or "mcp_tool"
        if route == "mcp_tool":
            args += ["--permission-prompt-tool", "mcp__troupe_face__approve", "--mcp-config", mcp_config(chat)]
        if chat["opts"].get("guard"):     # only the MCP servers named here load: none of the user's own connectors
            args += ["--strict-mcp-config"]
        args += ["--settings", face_settings(chat["opts"].get("effort"), route, chat["opts"].get("guard", False))]
        return args

    def _spawn(self, chat):
        env = dict(os.environ, **chat_env(chat))   # hooks (AskUserQuestion, approve route) read these too
        env["PATH"] = user_path(env.get("PATH", ""))
        proc = subprocess.Popen(self._args(chat), cwd=chat["cwd"] or None, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", bufsize=1, **osal.no_window_kwargs())
        chat["proc"] = proc
        threading.Thread(target=self._read_out, args=(chat, proc), daemon=True).start()
        threading.Thread(target=self._read_err, args=(chat, proc), daemon=True).start()
        self._emit(chat, "session_update", "Claude chat started", state="idle", cwd=chat["cwd"],
                   model=chat["opts"].get("model"), mode=chat["opts"].get("mode"), rc=chat["rc"])

    def _ensure(self, chat):
        proc = chat.get("proc")
        if proc is None or proc.poll() is not None:
            chat["resumed"] = chat["resumed"] or chat["started"]
            self._spawn(chat)
            self._start_reaper()

    def _start_reaper(self):
        with self._mu:
            if self._reaper and self._reaper.is_alive():
                return
            self._reaper = threading.Thread(target=self._reap, daemon=True)
            self._reaper.start()

    def _reap(self):
        while True:
            time.sleep(min(30, IDLE_SECONDS))
            with self._mu:
                chats = list(self.chats.values())
            for chat in chats:
                proc = chat.get("proc")
                if proc and proc.poll() is None and not chat["busy"] and time.time() - chat["last"] > IDLE_SECONDS:
                    chat["idle_closed"] = True
                    self._stop_proc(chat)
            if not chats:
                return

    @staticmethod
    def _stop_proc(chat):
        proc = chat.get("proc")
        if not proc or proc.poll() is not None:
            return
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass

    # ---------- public interface ----------
    def start(self, cwd, resume=None, model=None, mode=None, effort=None, add_dirs=None, fork=False,
              allowed_tools=None, disallowed_tools=None, title=None, guard=False):
        sid = resume or str(uuid.uuid4())
        chat = {"id": uuid.uuid4().hex[:10], "session_id": sid, "cwd": cwd, "resumed": bool(resume),
                "started": bool(resume), "opts": {"model": model, "mode": mode, "effort": effort,
                                                   "allowed_tools": list(allowed_tools or []),
                                                   "disallowed_tools": list(disallowed_tools or []), "guard": bool(guard)}, "title": title or "",
                "add_dirs": list(add_dirs or []), "rc": False, "fork": bool(fork and resume), "forked": False, "proc": None,
                "busy": False, "queue": [], "last": time.time(), "info": {}, "text_seen": False,
                "sent": 0, "done": 0, "last_result": "", "watchers": []}
        with self._mu:
            self.chats[chat["id"]] = chat
        self._ensure(chat)
        return chat["id"]

    def _get(self, chat_id):
        chat = self.chats.get(chat_id)
        if not chat:
            raise KeyError(f"unknown chat {chat_id}")
        return chat

    def send(self, chat_id, text, attachments=None):
        chat = self._get(chat_id)
        chat["last"] = time.time()
        if chat["busy"]:
            chat["queue"].append((text, attachments))   # queued while busy, flushed on turn_end
            self._emit(chat, "activity", "Message queued", queued=len(chat["queue"]))
            return
        self._write(chat, text, attachments)

    def _write(self, chat, text, attachments):
        chat["sent"] = chat.get("sent", 0) + 1   # counted first so a failed start still closes its turn number
        try:
            self._ensure(chat)
            chat["busy"] = True
            chat["started"] = True
            self._emit(chat, "chat_message", text, role="user", text=text)
            chat["proc"].stdin.write(json.dumps(user_line(text, attachments)) + "\n")
            chat["proc"].stdin.flush()
        except Exception as exc:
            chat["busy"] = False
            self._emit(chat, "error", f"Could not send to claude: {exc}", error=str(exc))
            self._emit(chat, "turn_end", "Turn failed to start", error=str(exc))
            self._turn_done(chat, f"(could not send: {exc})")

    # ---------- replies for ALEX: wait for a turn, or be called back when it ends ----------
    def _turn_done(self, chat, result):
        with self._mu:
            chat["done"] = chat.get("done", 0) + 1
            chat["last_result"] = str(result or "")
            pending = chat.get("watchers", [])
            due = [w for w in pending if w[0] <= chat["done"]]
            chat["watchers"] = [w for w in pending if w[0] > chat["done"]]
        for _, cb in due:
            try:
                cb(chat["last_result"])
            except Exception:
                pass

    def ask(self, chat_id, text, on_reply=None):
        """Send `text` and return the turn number its reply will close. `on_reply(text)` runs when that turn ends
        (queued messages count, so the callback fires for THIS message's turn)."""
        chat = self._get(chat_id)
        target = chat.get("sent", 0) + len(chat.get("queue", [])) + 1
        if on_reply:
            with self._mu:
                chat.setdefault("watchers", []).append((target, on_reply))
        self.send(chat_id, text)
        return target

    def wait_turn(self, chat_id, target, timeout):
        chat = self._get(chat_id)
        end = time.time() + max(0, timeout)
        while time.time() < end:
            if chat.get("done", 0) >= target:
                return chat.get("last_result", "")
            time.sleep(0.25)
        return None

    def interrupt(self, chat_id):
        chat = self._get(chat_id)
        proc = chat.get("proc")
        if proc and proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)
            except Exception:
                pass

    def set_option(self, chat_id, key, value):
        chat = self._get(chat_id)
        if key not in ("model", "mode", "effort"):
            raise ValueError(f"unknown option {key}")
        if key == "mode" and value and value not in MODES:
            raise ValueError(f"unknown permission mode {value}")
        chat["opts"][key] = value
        # Flags are fixed at spawn: restart the child on --resume so the next turn uses the new value.
        if chat["started"] and not chat["busy"]:
            chat["resumed"] = True
            self._stop_proc(chat)
        self._emit(chat, "session_update", f"{key} set to {value}", **{key: value})

    def commands(self, chat_id):
        chat = self._get(chat_id)
        info = chat["info"]
        return {"slash_commands": info.get("slash_commands", []), "skills": info.get("skills", []),
                "agents": info.get("agents", []), "mcp": info.get("mcp_servers", []), "models": MODELS}

    def _fail_watchers(self, chat, why):
        """Every waiting ALEX ask / heavy job hears that this chat stopped (never stays 'running' forever)."""
        with self._mu:
            pending, chat["watchers"] = chat.get("watchers", []), []
            chat["done"] = max(chat.get("done", 0), chat.get("sent", 0) + len(chat.get("queue", [])))
            chat["last_result"] = why
        for _, cb in pending:
            try:
                cb(why)
            except Exception:
                pass

    def close(self, chat_id):
        chat = self.chats.pop(chat_id, None)
        if chat:
            chat["closed"] = True
            self._stop_proc(chat)
            chat["queue"] = []
            self._fail_watchers(chat, "(the chat stopped: it was closed)")
            self._emit(chat, "session_update", "Claude chat closed", state="done")

    def list_history(self, q="", limit=200):
        return []   # Claude history comes from sessions.py

    # ---------- stdout -> events ----------
    def _read_out(self, chat, proc):
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            try:
                self.handle(chat, msg)
            except Exception as exc:   # a bad line must never kill the reader
                self._emit(chat, "error", f"stream parse: {exc}", error=str(exc))
        code = proc.wait()
        if chat.get("proc") is proc and not chat.get("closed") and not chat.pop("idle_closed", False):
            if chat["busy"]:   # died mid-turn: still end the turn so the UI never hangs
                chat["busy"] = False
                self._emit(chat, "error", f"claude exited with code {code}", exit_code=code)
                self._emit(chat, "turn_end", "Turn ended (process exited)", exit_code=code)
                self._turn_done(chat, f"(the chat stopped, exit code {code})")
                if chat["queue"]:      # messages queued behind the dead turn still go out (respawns on --resume)
                    text, attachments = chat["queue"].pop(0)
                    self._write(chat, text, attachments)
            self._emit(chat, "session_update", "Claude process exited", state="idle", exit_code=code)

    def _read_err(self, chat, proc):
        tail = []
        for line in proc.stderr:
            tail = (tail + [line.rstrip()])[-20:]
        chat["stderr_tail"] = tail

    def handle(self, chat, msg):
        kind = msg.get("type")
        parent = msg.get("parent_tool_use_id") or ""
        if kind == "system":
            if msg.get("subtype") == "init":
                chat["info"] = msg
                if msg.get("session_id"):
                    chat["session_id"] = msg["session_id"]
                    chat["forked"] = True
                self._emit(chat, "session_update", f"Claude ready ({msg.get('model', '')})", state="idle",
                           model=msg.get("model"), tools=msg.get("tools"), slash_commands=msg.get("slash_commands"),
                           skills=msg.get("skills"), agents=msg.get("agents"), mcp_servers=msg.get("mcp_servers"),
                           permission_mode=msg.get("permissionMode"), cwd=msg.get("cwd"))
        elif kind == "stream_event":
            ev = msg.get("event") or {}
            if ev.get("type") == "content_block_delta":
                delta = ev.get("delta") or {}
                if delta.get("type") == "text_delta":
                    chat["text_seen"] = True
                    self._emit(chat, "chat_delta", delta.get("text", ""), text=delta.get("text", ""),
                               part="text", parent=parent)
                elif delta.get("type") == "thinking_delta":
                    self._emit(chat, "chat_delta", delta.get("thinking", ""), text=delta.get("thinking", ""),
                               part="thinking", parent=parent)
        elif kind == "assistant":
            for block in (msg.get("message") or {}).get("content") or []:
                btype = block.get("type")
                if btype == "text" and block.get("text"):
                    self._emit(chat, "chat_message", block["text"], role="assistant", text=block["text"],
                               parent=parent)
                elif btype == "thinking" and block.get("thinking"):
                    self._emit(chat, "chat_message", block["thinking"], role="assistant", part="thinking",
                               text=block["thinking"], parent=parent)
                elif btype == "tool_use":
                    self._emit(chat, "tool", f"{block.get('name')} {_clip(json.dumps(block.get('input')), 120)}",
                               tool=block.get("name"), tool_use_id=block.get("id"), input=block.get("input"),
                               state="running", parent=parent)
        elif kind == "user":
            content = (msg.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result":
                    out = block.get("content")
                    if isinstance(out, list):
                        out = "\n".join(b.get("text", "") for b in out if isinstance(b, dict))
                    failed = bool(block.get("is_error"))
                    self._emit(chat, "tool", _clip(out), tool_use_id=block.get("tool_use_id"), output=str(out or ""),
                               state="failed" if failed else "done", parent=parent)
        elif kind == "result":
            chat["busy"] = False
            chat["last"] = time.time()
            if msg.get("session_id"):
                chat["session_id"] = msg["session_id"]
            failed = bool(msg.get("is_error")) or str(msg.get("subtype", "")).startswith("error")
            if failed:
                self._emit(chat, "error", msg.get("result") or msg.get("subtype") or "turn failed",
                           error=msg.get("result") or msg.get("subtype"))
            self._emit(chat, "turn_end", msg.get("result") or "Turn finished", usage=msg.get("usage"),
                       cost_usd=msg.get("total_cost_usd"), duration_ms=msg.get("duration_ms"),
                       is_error=failed, result=msg.get("result"))
            chat["text_seen"] = False
            self._turn_done(chat, msg.get("result") or "")
            if chat["queue"]:
                text, attachments = chat["queue"].pop(0)
                self._write(chat, text, attachments)
