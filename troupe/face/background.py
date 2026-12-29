"""Background Claude sessions: poll `claude agents --json --all` and run the documented session commands.

Polls every 3 s while started; emits a session_update when a session appears, changes state or disappears.
Actions: stop / logs / attach / respawn via `claude <cmd> <id>`; open_terminal and open_terminal_rc open a terminal
window running `claude --resume <id>` / `claude --remote-control --resume <id>` in the session's cwd. Stdlib only.
"""
import json
import shlex
import shutil
import subprocess
import threading

from .. import osal
from .claude_chat import find_claude

POLL_SECONDS = 3
ACTIONS = ("stop", "logs", "attach", "respawn")
TERMINALS = (  # (binary, args placed before the command)
    ("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]), ("xterm", ["-e"]))


def _clip(text, n=200):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _applescript_str(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def terminal_command(argv, which=shutil.which, cwd=None, os_name=None):
    """Full argv that runs `argv` in a new terminal window, or None when no terminal emulator is found.
    macOS: Terminal.app via osascript (macOS asks once to allow it). Windows: the argv itself, which _terminal
    starts in a new console window."""
    os_name = os_name or osal.OS
    if os_name == "windows":
        return list(argv)
    if os_name == "macos":
        exe = which("osascript")
        if not exe:
            return None
        line = (f"cd {shlex.quote(cwd)} && " if cwd else "") + " ".join(shlex.quote(str(a)) for a in argv)
        return [exe, "-e", f"tell application \"Terminal\" to do script {_applescript_str(line)}",
                "-e", "tell application \"Terminal\" to activate"]
    for binary, prefix in TERMINALS:
        found = which(binary)
        if found:
            return [found] + prefix + list(argv)
    return None


class Background:
    def __init__(self, hub, settings=None, runner=None):
        self.hub = hub
        self.settings = settings or {}
        self._run = runner or subprocess.run
        self._known = {}
        self._stop = threading.Event()
        self._thread = None

    def _claude(self):
        binary = find_claude(self.settings)
        if not binary:
            raise RuntimeError("claude CLI not found (set claude_bin in settings)")
        return osal.program(binary)

    def _emit(self, **event):
        try:
            self.hub.emit(dict(event, source="claude"))
        except Exception:
            pass

    # ---------- polling ----------
    def fetch(self):
        out = self._run([*self._claude(), "agents", "--json", "--all"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15)
        if out.returncode != 0:
            raise RuntimeError(_clip(out.stderr or out.stdout))
        data = json.loads(out.stdout or "[]")
        if isinstance(data, dict):
            data = data.get("agents") or data.get("sessions") or []
        return [a for a in data if isinstance(a, dict)]

    def poll_once(self):
        """One poll; returns the list of events' ids changed. Errors become one `error` event, never an exception."""
        try:
            agents = self.fetch()
        except Exception as exc:
            self._emit(session="", kind="error", summary=_clip(f"claude agents poll failed: {exc}"),
                       data={"error": str(exc), "where": "background"})
            return []
        seen, changed = {}, []
        for a in agents:
            key = a.get("id") or a.get("sessionId")
            if not key:
                continue
            seen[key] = a
            sig = (a.get("state"), a.get("status"), a.get("waitingFor"), a.get("name"))
            if self._known.get(key, {}).get("sig") != sig:
                changed.append(key)
                self._emit(session=a.get("sessionId") or key, kind="session_update",
                           summary=_clip(f"{a.get('name') or key}: {a.get('state') or a.get('status') or '?'}"),
                           data={"background": True, "id": key, "name": a.get("name"), "state": a.get("state"),
                                 "status": a.get("status"), "waiting_for": a.get("waitingFor"), "cwd": a.get("cwd"),
                                 "agent_kind": a.get("kind"), "started": a.get("startedAt")})
            self._known[key] = {"sig": sig, "agent": a}
        for key in [k for k in self._known if k not in seen]:
            gone = self._known.pop(key)["agent"]
            changed.append(key)
            self._emit(session=gone.get("sessionId") or key, kind="session_update", summary=_clip(f"{gone.get('name') or key}: gone"),
                       data={"background": True, "id": key, "state": "done", "cwd": gone.get("cwd")})
        return changed

    def start(self, interval=POLL_SECONDS):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                self.poll_once()
                self._stop.wait(interval)
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop_polling(self):
        self._stop.set()

    # ---------- actions ----------
    def action(self, session_id, action, cwd=None):
        """stop | logs | attach | respawn -> {"ok", "output"}; attach is interactive, so it opens a terminal instead."""
        if action not in ACTIONS:
            return {"ok": False, "output": f"unknown action {action}"}
        if action == "attach":
            return self._terminal([*self._claude(), "attach", session_id], cwd)
        out = self._run([*self._claude(), action, session_id], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30, cwd=cwd or None)
        return {"ok": out.returncode == 0, "output": (out.stdout or "") + (out.stderr or "")}

    def open_terminal(self, session_id, cwd=None, remote_control=False):
        argv = self._claude() + (["--remote-control"] if remote_control else []) + ["--resume", session_id]
        return self._terminal(argv, cwd)

    def open_terminal_rc(self, session_id, cwd=None):
        return self.open_terminal(session_id, cwd, remote_control=True)

    def _terminal(self, argv, cwd):
        cmd = terminal_command(argv, cwd=cwd)
        if not cmd:
            return {"ok": False, "output": "no terminal emulator found (tried " + ", ".join(t[0] for t in TERMINALS) + ")"}
        extra = osal.new_console_kwargs() if osal.OS == "windows" else {"start_new_session": True}
        subprocess.Popen(cmd, cwd=cwd or None, stdout=None if osal.OS == "windows" else subprocess.DEVNULL,
                         stderr=None if osal.OS == "windows" else subprocess.DEVNULL, **extra)
        return {"ok": True, "output": " ".join(argv)}
