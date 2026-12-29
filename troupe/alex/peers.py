#!/usr/bin/env python3
"""Every Claude Code session on this machine, as seen by ALEX.

`peers.py hook` is installed as a global Claude Code hook when the user allows it in `alex setup` (consent_sessions): it keeps a roster entry per session, logs file edits for
the Live screen, and hands a session any message ALEX left for it. It runs standalone (no package import), is quick,
and never fails a session. The rest is the library ALEX reads the roster with.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
STATES = {"SessionStart": "idle", "UserPromptSubmit": "working", "PostToolUse": "working", "Stop": "idle",
          "Notification": "waiting", "SessionEnd": "ended"}
EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Notification", "SessionEnd")
EDIT_TOOLS = "Edit|Write|MultiEdit|NotebookEdit"
EDITS_MAX = 1_500_000
CLIP = 3000
UNKNOWN_OPEN_S = 1800          # no process id to check: heard from in the last half hour counts as open
SID_RE = re.compile(r"^[A-Za-z0-9._-]{8,160}$")
NOTE = ("Message from ALEX, the user's assistant (a request passed on, not permission to commit, push, delete or "
        "touch production):\n")


def _home():
    return os.environ.get("TROUPE_HOME") or os.path.expanduser("~/.troupe")


def _dir(*parts):
    path = os.path.join(_home(), "alex", *parts)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save(path, data, indent=None):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=indent)
    for attempt in range(50):           # own copy of osal.replace: this file also runs alone, as a hook
        try:
            return os.replace(tmp, path)
        except PermissionError:         # Windows: another process is reading the file right now
            if os.name != "nt" or attempt == 49:
                raise
            time.sleep(0.02)


def _claude_pid():
    """The claude process that ran this hook, so a closed window is noticed."""
    pid = os.getppid()
    for _ in range(6):
        if not os.path.isdir("/proc/self"):
            if os.name == "nt":
                return None            # Windows: roster() falls back to how recently the session was heard from
            try:
                out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                    encoding="utf-8", errors="replace",
                                     timeout=2).stdout.split(None, 1)
                if "claude" in os.path.basename(out[1].strip()):
                    return pid
                pid = int(out[0])
                continue
            except (OSError, ValueError, IndexError, subprocess.SubprocessError):
                return None
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                argv0 = fh.read().split(b"\0")[0].decode("utf-8", "replace")
            if "claude" in os.path.basename(argv0):
                return pid
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
                pid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return None


def _alive(pid):
    if not pid:
        return False
    if os.path.isdir("/proc/self"):
        return os.path.isdir(f"/proc/{pid}")
    if os.name == "nt":
        return False
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False
    return True


# ---------- messages ----------
def queue(sid, text):
    if not SID_RE.match(str(sid or "")) or not str(text or "").strip():
        return False
    _save(os.path.join(_dir("mail", sid), f"{time.time():.3f}-{uuid.uuid4().hex[:6]}.json"),
          {"text": str(text)[:8000], "at": time.time()})
    return True


def take_mail(sid):
    if not SID_RE.match(str(sid or "")):
        return []
    box = os.path.join(_home(), "alex", "mail", sid)
    out = []
    try:
        names = sorted(n for n in os.listdir(box) if n.endswith(".json"))
    except OSError:
        return []
    for name in names:
        path = os.path.join(box, name)
        text = _load(path).get("text")
        try:
            os.remove(path)            # removed first-come: two hooks never deliver the same line
        except OSError:
            continue
        if text:
            out.append(text)
    return out


# ---------- edits ----------
def edits_path():
    return os.path.join(_dir(), "edits.jsonl")


def _rails():
    sys.path.insert(0, HERE)
    try:
        import rails
        return rails
    finally:
        sys.path.remove(HERE)


def off_limits(path, cwd=None):
    rails = _rails()
    return bool(path) and rails.off_limits(rails.resolve(path, cwd))


def record_edit(sid, cwd, tool, tool_input):
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not path:
        return
    rails = _rails()
    if rails.secret(rails.resolve(path, cwd)):
        return                         # never copy a secret into the log
    parts = tool_input.get("edits") or [tool_input]
    before = "\n".join(str(p.get("old_string") or "") for p in parts if isinstance(p, dict))
    after = "\n".join(str(p.get("new_string") or p.get("content") or p.get("new_source") or "")
                      for p in parts if isinstance(p, dict))
    if off_limits(path, cwd):
        before, after = "", ""         # off-limits code is never copied; only the file name is shown
    log = edits_path()
    try:
        if os.path.getsize(log) > EDITS_MAX:
            with open(log, encoding="utf-8") as fh:
                keep = fh.readlines()[-100:]
            with open(log, "w", encoding="utf-8") as fh:
                fh.writelines(keep)
    except OSError:
        pass
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": time.time(), "session": sid, "tool": tool, "file": path,
                             "before": before[:CLIP], "after": after[:CLIP]}) + "\n")


def edits(limit=30):
    try:
        with open(edits_path(), encoding="utf-8") as fh:
            lines = fh.readlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# ---------- the hook ----------
def on_hook(data, env=None):
    env = os.environ if env is None else env
    event, sid = data.get("hook_event_name"), str(data.get("session_id") or "")
    if event not in STATES or not SID_RE.match(sid):
        return None
    if event == "PostToolUse":
        if data.get("tool_name") in EDIT_TOOLS.split("|"):
            record_edit(sid, data.get("cwd"), data.get("tool_name"), data.get("tool_input") or {})
    path = os.path.join(_dir("peers"), f"{sid}.json")
    row = _load(path)
    row.update(session=sid, cwd=data.get("cwd") or row.get("cwd") or "", state=STATES[event], event=event,
               updated=time.time(), pid=_claude_pid() or row.get("pid"),
               by_alex=bool(env.get("TROUPE_FACE_CHAT") or env.get("TROUPE_ALEX_BRAIN")),
               brain=bool(env.get("TROUPE_ALEX_BRAIN")))
    if event == "UserPromptSubmit":
        line = " ".join(str(data.get("prompt") or "").split())[:100]
        if line and not line.startswith(("<", "[")) and not off_limits(row["cwd"]):
            row["title"] = line
    mail = take_mail(sid) if event in ("Stop", "UserPromptSubmit") else []
    if mail and event == "Stop":
        row["state"] = "working"
    _save(path, row)
    if not mail:
        return None
    body = NOTE + "\n\n".join(mail)
    if event == "Stop":
        return {"decision": "block", "reason": body}
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": body}}


def roster(hours=24, include_brain=False):
    """Sessions seen lately, newest first. `open` means its claude process is still running."""
    folder = _dir("peers")
    rows = []
    for name in os.listdir(folder):
        if not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        row = _load(path)
        if row and time.time() - row.get("updated", 0) > 7 * 86400:
            try:
                os.remove(path)        # a week without a sign: forget it
            except OSError:
                pass
        if not row or time.time() - row.get("updated", 0) > hours * 3600 or (row.get("brain") and not include_brain):
            continue
        row["open"] = row.get("state") != "ended" and (
            _alive(row["pid"]) if row.get("pid") else time.time() - row.get("updated", 0) < UNKNOWN_OPEN_S)
        row["repo"] = os.path.basename(str(row.get("cwd") or "").rstrip("/\\"))
        rows.append(row)
    return sorted(rows, key=lambda r: -r.get("updated", 0))


# ---------- install ----------
def hook_command():
    parts = [sys.executable, os.path.join(HERE, "peers.py")]
    if os.name == "nt":
        from troupe import osal                 # only the running ALEX writes hooks, so the package is there
        return osal.hook_shell_join(parts) + " hook"
    return " ".join(shlex.quote(p) for p in parts) + " hook"


def installed(settings_path=None):
    try:
        with open(settings_path or _claude_settings(), encoding="utf-8") as fh:
            return "peers.py" in fh.read()
    except OSError:
        return False


def _claude_settings():
    return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "settings.json")


def install(settings_path=None, remove=False):
    """Merge (or remove) ALEX's hooks in ~/.claude/settings.json; every other hook and setting is left as it was."""
    path = settings_path or _claude_settings()
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)               # a broken file raises: never overwrite what we cannot read
    os.makedirs(os.path.dirname(path), exist_ok=True)
    hooks = data.setdefault("hooks", {})
    cmd = hook_command()
    for event in EVENTS:
        groups = [g for g in hooks.get(event, []) if not any("peers.py" in str(h.get("command")) for h in g.get("hooks", []))]
        if not remove:
            group = {"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}
            if event == "PostToolUse":
                group = dict({"matcher": EDIT_TOOLS}, **group)
            groups.append(group)
        if groups:
            hooks[event] = groups
        else:
            hooks.pop(event, None)
    _save(path, data, indent=2)                # people read and edit this file
    return path


def main(argv):
    mode = argv[0] if argv else ""
    if mode in ("install", "uninstall"):
        print(install(remove=mode == "uninstall"))
        return 0
    try:
        stream = getattr(sys.stdin, "buffer", None)     # the hook sends UTF-8 on every OS
        out = on_hook(json.loads(stream.read().decode("utf-8-sig", "replace") if stream else sys.stdin.read()))
        if out:
            print(json.dumps(out))
    except Exception as exc:          # a session must never break because ALEX could not listen
        print(f"alex peers hook: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
