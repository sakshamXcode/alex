#!/usr/bin/env python3
"""PreToolUse guard for every chat ALEX runs (its brain, its jobs, chats it opens).

Keeps ALEX out of system config, secrets and whatever the user marked off limits, and stops it committing or pushing.
The user's own list lives in <troupe home>/alex/off_limits.json (only the user edits it):
    {"folders": ["~/work"], "git_remotes": ["git.example.com"], "hosts": ["example.com"], "windows": ["Payroll"],
     "allow_connectors": false}
Off-limits folders are read-only and nothing in them is run; off-limits hosts are refused. It is a tripwire on the
obvious routes, not a sandbox: a script ALEX writes and runs can still reach anything the user can. Runs standalone
(no package import) so a broken troupe tree does not switch it off.
"""
import json
import os
import re
import shlex
import sys

HOME = os.path.expanduser("~")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
SYSTEM_PREFIXES = ("/etc", "/usr", "/boot", "/var", "/opt", "/root", "/lib", "/lib64", "/sbin", "/bin", "/sys",
                   "/System", "/Library", "/private/etc") + tuple(
                       os.environ[k] for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
                       if os.name == "nt" and os.environ.get(k))
# Under the home folder: remote access, credentials.
PRIVATE = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".config/gcloud", ".config/openvpn", ".cisco",
           ".claude/.credentials.json", ".codex/auth.json", ".troupe/face.token")
# Code that holds the locks. ALEX cannot edit it, and the restarter refuses code where it differs from the good copy.
LOCKED = ("troupe/alex/rails.py", "troupe/alex/desktop.py", "troupe/alex/reboot.py", "troupe/face/claude_chat.py")
NO_WRITE = (".claude/hooks", ".claude.json", ".gitconfig", ".npmrc", ".pypirc", ".config/pip", ".bashrc",
            ".bash_profile", ".profile", ".zshrc", ".config/autostart", ".config/systemd", "Library/LaunchAgents",
            ".config/dconf", ".local/share/applications") + tuple(os.path.join(REPO, p) for p in LOCKED)
# The same, in ALEX's own data folder.
NO_WRITE_ALEX = ("settings.json", "off_limits.json", "good.json", "snapshots")
# Databases and private-network addresses; the user's own hosts are added from off_limits.json.
PRIVATE_NET = re.compile(r"(mongodb(\+srv)?|postgres(ql)?|mysql|redis)://|"
                         r"\b(10\.\d+|172\.(1[6-9]|2\d|3[01])|192\.168)\.\d+\.\d+", re.I)
NETWORK = re.compile(r"^(python[\d.]*|node|deno|bun|curl|wget|nc|ncat|socat|telnet|perl|ruby|http)$")
# Never run inside off-limits folders: any of these could read .env and reach the servers behind it.
PROGRAMS = re.compile(r"^(python[\d.]*|node|npm|npx|yarn|pnpm|bun|deno|uvicorn|gunicorn|celery|flask|pytest|make|java|"
                      r"mvn|gradle|streamlit|bash|sh|zsh|source|\.|perl|ruby)$")
GIT_READS = {"log", "status", "diff", "show", "blame", "branch", "rev-parse", "ls-files", "grep", "shortlog",
             "rev-list", "for-each-ref", "cat-file", "describe"}
CLAUDE_SETTINGS = ".claude/settings.json"
# Settings ALEX may change by itself; every other one needs the user (mirrors tools_mcp.ALEX_MAY_SET).
MAY_SET = ("name", "user_title", "currency", "city", "lat", "lon", "weather_country_code", "speech_rate", "speech_pitch", "speech_voice_type",
           "voice_engine", "kitten_voice", "kitten_speed", "greet_on", "news_enabled", "weather_enabled", "muted",
           "front_model", "heavy_model", "agent_model", "tracker_model", "build_model")
# Programs that can reach ALEX's controls or the desktop from a command line.
RUNNERS = re.compile(r"^(python[\d.]*|py|node|deno|bun|curl|wget|nc|ncat|socat|telnet|(troupe|alex)(\.py|\.cmd)?|perl|"
                     r"ruby|bash|sh|zsh)$")
CONTROLS = re.compile(r"7377|face\.token|face_request|face_post|tools_mcp|alex[ ./]+reboot|mark_good|/api/(alex|git)/|"
                      r"settings\.(save|set_value)|\balex(\.py|\.cmd)?[\"']?\s+(set|setup|stop|uninstall|autostart)\b|troupe[ ./]+setup|"
                      r"consent_|off_limits|alex[ .]+desktop|\bdesktop\.(click|type_text|press|"
                      r"open_app|focus)|xtest|libxtst|disableallhooks", re.I)
STOPPERS = {"kill", "pkill", "killall", "xkill", "skill"}
OPENERS = {"xdg-open", "gtk-launch", "gio", "xdotool", "ydotool", "wtype", "gnome-terminal", "x-terminal-emulator",
           "konsole", "xterm", "tilix", "kitty", "alacritty", "systemd-run", "at"}
SECRET_NAME = re.compile(r"^(\.env(\..+)?|.+\.pem|.+\.key|id_(rsa|ed25519|ecdsa)|\.netrc|\.git-credentials)$")
SAFE_ENV = re.compile(r"\.(example|sample|template|dist)$")

FORBIDDEN = {"sudo", "su", "doas", "pkexec", "apt", "apt-get", "dpkg", "snap", "yum", "dnf", "nmcli", "iptables",
             "ufw", "nft", "openvpn", "wg", "wg-quick", "mkfs", "dd", "shutdown", "reboot", "poweroff", "halt",
             "mount", "umount", "useradd", "usermod", "userdel", "passwd", "visudo", "docker", "podman", "flatpak",
             "pipx", "timedatectl", "hostnamectl", "localectl", "loginctl", "sysctl", "modprobe", "insmod", "rmmod",
             "swapon", "swapoff", "resolvectl", "update-alternatives", "ifconfig", "route", "rfkill", "bluetoothctl",
             "gdbus", "dbus-send", "busctl", "gnome-extensions"}
REMOTE = {"ssh", "scp", "sftp", "ssh-add", "ssh-copy-id"}
WRAPPERS = {"env", "nohup", "nice", "ionice", "time", "timeout", "stdbuf", "setsid", "xargs", "command", "exec"}
WRITES_ALL = {"rm", "rmdir", "mv", "chmod", "chown", "tee", "truncate", "shred", "mkdir", "touch"}
WRITES_LAST = {"cp", "ln", "install", "rsync"}
READERS = {"cat", "head", "tail", "less", "more", "grep", "sed", "awk", "base64", "xxd", "od", "strings", "cp", "scp",
           "curl", "source", "."}
DB_CLIENTS = {"mongo", "mongosh", "mongodump", "mongoexport", "mongoimport", "mongorestore", "psql", "mysql",
              "redis-cli"}


def resolve(path, cwd):
    path = os.path.expandvars(os.path.expanduser(str(path)))
    if not os.path.isabs(path):
        path = os.path.join(cwd or HOME, path)
    return os.path.realpath(path)


def _under(path, root):
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def secret(path):
    name = os.path.basename(path)
    if SECRET_NAME.match(name) and not SAFE_ENV.search(name):
        return True
    return _under(path, os.path.join(os.path.dirname(alex_home()), "face.token")) or \
        any(_under(path, os.path.join(HOME, p)) for p in PRIVATE)


def alex_home():
    home = os.environ.get("TROUPE_HOME") or os.path.join(HOME, ".troupe")
    if not os.environ.get("TROUPE_HOME") and os.name == "nt" and os.environ.get("APPDATA") and not os.path.isdir(home):
        home = os.path.join(os.environ["APPDATA"], "troupe")
    return os.path.realpath(os.path.join(home, "alex"))


def _json(name):
    """{} when the file is not there. A file that is there but broken raises, so main() refuses."""
    path = os.path.join(alex_home(), name)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{name} must hold a JSON object")
    return data


def limits(key):
    """The user's own off-limits list for `key`: folders | git_remotes | hosts | windows."""
    val = _json("off_limits.json").get(key) or []
    return [str(v).strip() for v in ([val] if isinstance(val, str) else val) if str(v).strip()]


def net_blocked(text):
    """True when this command or address reaches a database, a private network or an off-limits host."""
    low = str(text or "").lower()
    return bool(PRIVATE_NET.search(low)) or any(h.lower() in low for h in limits("hosts"))


def off_limits(path):
    """True for anything in a folder or repo the user marked off limits."""
    if any(_under(path, os.path.realpath(os.path.join(HOME, os.path.expanduser(d)))) for d in limits("folders")):
        return True
    remotes = [r.lower() for r in limits("git_remotes")]
    folder = path
    while remotes and folder not in ("/", HOME, "") and folder != os.path.dirname(folder):
        try:
            with open(os.path.join(folder, ".git", "config"), encoding="utf-8", errors="replace") as fh:
                text = fh.read().lower()
                if any(r in text for r in remotes):
                    return True
        except OSError:
            pass
        folder = os.path.dirname(folder)
    return False


def private(path):
    """Why this file may not be read, or None."""
    if secret(path):
        return "holds secrets or access keys"
    return None


def why_no_write(path):
    if path in ("/dev/null", "/dev/stdout", "/dev/stderr"):
        return None
    if any(_under(path, p) for p in SYSTEM_PREFIXES):
        return f"{path} is system configuration"
    if secret(path):
        return f"{path} holds secrets or access keys"
    if any(_under(path, os.path.realpath(os.path.join(HOME, p))) for p in NO_WRITE) or \
            any(_under(path, os.path.join(alex_home(), p)) for p in NO_WRITE_ALEX):
        return f"{path} holds ALEX's locks; only the user edits it"
    if _under(path, REPO) and _json("settings.json").get("consent_self_edit") is not True:
        return "changing ALEX's own code is off (the user can allow it with `alex setup`)"
    if off_limits(path):
        return f"{path} is off limits, which is read-only for ALEX"
    return None


def _segments(cmd):
    """Split a shell line at ; | & newlines and subshells, leaving quoted text alone."""
    try:
        lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars="();<>|&")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = cmd.split()
    seg = []
    for tok in tokens:
        if tok and set(tok) <= set("();|&"):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(tok)
    if seg:
        yield seg


def _strip(seg):
    """Drop VAR=x and wrapper commands so `env A=1 timeout 5 sudo x` is seen as sudo."""
    while seg:
        head = os.path.basename(seg[0])
        if re.match(r"^\w+=", seg[0]):
            seg = seg[1:]
        elif head in WRAPPERS:
            seg = seg[1:]
            while seg and (seg[0].startswith("-") or re.match(r"^[\d.]+[smhd]?$", seg[0])):
                seg = seg[1:]
        else:
            break
    return seg


def settings_edit(tool, tool_input, path):
    """ALEX may change Claude Code's settings, but not switch off or drop the guard hooks."""
    try:
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
    except OSError:
        old = ""
    if tool == "Write":
        new = str(tool_input.get("content") or "")
    else:
        new = old
        for part in tool_input.get("edits") or [tool_input]:
            new = new.replace(str(part.get("old_string") or ""), str(part.get("new_string") or ""),
                              -1 if part.get("replace_all") else 1)
    try:
        before, after = json.loads(old or "{}"), json.loads(new)
    except ValueError:
        return "the settings file would no longer be valid JSON"
    if after.get("disableAllHooks"):
        return "that would switch off the guard hooks"

    def guards(data):
        return {(event, group.get("matcher"), hook.get("command"))
                for event, groups in (data.get("hooks") or {}).items() for group in groups
                for hook in group.get("hooks", [])
                if event == "PreToolUse" or "guard" in str(hook.get("command"))}

    if guards(before) - guards(after):
        return "that would remove or weaken one of the guard hooks"
    return None


def check_bash(cmd, cwd, depth=0):
    """The reason this command is refused, or None."""
    segments = list(_segments(cmd))
    heads = [os.path.basename(s[0]) for s in (_strip(list(seg)) for seg in segments) if s]
    if any(RUNNERS.match(h) for h in heads) and CONTROLS.search(cmd):
        return "that reaches ALEX's own controls, which need the user's tap"
    cwd = cwd or HOME
    for raw in segments:
        words, i = [], 0
        while i < len(raw):
            tok = raw[i]
            if tok and set(tok) <= set("<>&") and ">" in tok:          # redirect: the next word is written
                if i + 1 < len(raw):
                    if words and words[-1].isdigit():
                        words.pop()
                    target = raw[i + 1]
                    if not target.isdigit():
                        if resolve(target, cwd) == os.path.realpath(os.path.join(HOME, CLAUDE_SETTINGS)):
                            return "change Claude settings with the Edit tool so the guards can be checked"
                        why = why_no_write(resolve(target, cwd))
                        if why:
                            return why
                    i += 2
                    continue
            words.append(tok)
            i += 1
        seg = _strip(words)
        if not seg:
            continue
        head, rest = os.path.basename(seg[0]), seg[1:]
        args = [a for a in rest if not a.startswith("-") and a != "<"]
        if head == "cd":
            cwd = resolve(args[0] if args else HOME, cwd)
            continue
        if head in REMOTE or (head == "rsync" and any(re.match(r"^[\w.@-]+:", a) for a in args)):
            return f"`{head}` reaches another machine"
        if head in DB_CLIENTS:
            return "databases are off limits"
        if NETWORK.match(head) and net_blocked(cmd):
            return "that reaches a database, a private network or an off-limits host"
        if (head in ("gsettings", "dconf") and any(a in ("set", "reset", "write", "load", "reset-recursively") for a in args)) \
                or (head == "ip" and any(a in ("add", "del", "delete", "set", "flush", "change", "replace") for a in args)):
            return "desktop and network settings are not ALEX's to change"
        if (re.match(r"^pip[\d.]*$", head) or "pip" in rest) and any(a in ("install", "uninstall") for a in rest) \
                or (head in ("npm", "yarn", "pnpm") and any(a in ("-g", "--global", "global") for a in rest)):
            return "installing software needs the user"
        if PROGRAMS.match(head) or seg[0].startswith("./"):
            used = [seg[0]] if "/" in seg[0] else []
            if off_limits(cwd) or any(off_limits(resolve(a, cwd)) for a in used + [a for a in args if "/" in a]):
                return "running code in an off-limits folder is refused"
        if head in FORBIDDEN or head.startswith("mkfs."):
            return f"`{head}` changes the system"
        if head in STOPPERS and not (head == "kill" and args and all(a[:1] in "%$" for a in args)):
            return "stopping a program needs the user's tap (use agents_stop)"
        if head in OPENERS or (head == "crontab" and "-l" not in rest):
            return f"`{head}` goes around the guard (to open things use app_open)"
        if head in ("bash", "sh", "zsh") and depth < 3:
            for j, a in enumerate(rest[:-1]):
                if re.match(r"^-\w*c$", a):
                    why = check_bash(rest[j + 1], cwd, depth + 1)
                    if why:
                        return why
        if head == "systemctl" and "--user" not in rest and \
                any(a in ("start", "stop", "restart", "enable", "disable", "mask", "reload", "kill",
                          "daemon-reload", "set-default", "reboot", "poweroff") for a in args):
            return "system services are not ALEX's to change"
        if head == "systemctl" and any(a in ("stop", "kill", "disable", "mask") for a in args):
            return "stopping a service needs the user"
        if head == "systemctl" and any(a in ("restart", "start", "reload") for a in args) and \
                any(re.match(r"(troupe|alex)", a) for a in args):
            return "restart yourself with self_restart, which tests the code first"
        if head == "git":
            skip, sub = False, ""
            for a in rest:
                if skip:
                    skip = False
                elif a in ("-C", "-c", "--git-dir", "--work-tree"):
                    skip = True
                elif not a.startswith("-"):
                    sub = a
                    break
            if sub in ("commit", "push"):
                return f"ALEX never runs git {sub}; the user does that"
            if sub == "config" and any(a in ("--global", "--system") for a in rest):
                return "git's machine-wide settings are not ALEX's to change"
            if sub in ("clone", "remote", "submodule") and net_blocked(" ".join(rest)):
                return "that reaches a database, a private network or an off-limits host"
            where = [resolve(rest[j + 1], cwd) for j, a in enumerate(rest[:-1]) if a == "-C"]
            if off_limits(where[-1] if where else cwd) and sub not in GIT_READS \
                    and not (sub == "remote" and set(args) <= {"remote"}):
                return f"off-limits repos are read-only for ALEX (git {sub})"
        if head in READERS:
            for a in args:
                path = resolve(a.lstrip("@"), cwd)
                if private(path):
                    return f"{a} {private(path)}"
        targets = []
        if head in WRITES_ALL:
            targets = args
        elif head in WRITES_LAST and args:
            targets = args[-1:]
        elif head == "sed" and any(a == "--in-place" or re.match(r"^-\w*i", a) for a in rest):
            targets = args[1:]
        for t in targets:
            if resolve(t, cwd) == os.path.realpath(os.path.join(HOME, CLAUDE_SETTINGS)):
                return "change Claude settings with the Edit tool so the guards can be checked"
            why = why_no_write(resolve(t, cwd))
            if why:
                return why
    return None


def decide(tool, tool_input, cwd):
    """The reason this tool call is refused, or None."""
    tool_input = tool_input or {}
    if tool.startswith("mcp__") and not tool.startswith(("mcp__alex__", "mcp__troupe_face__")) \
            and _json("off_limits.json").get("allow_connectors") is not True:
        return "connectors reach other accounts (allow_connectors in off_limits.json is not on)"
    if tool == "WebFetch" and net_blocked(tool_input.get("url")):
        return "that reaches a database, a private network or an off-limits host"
    if tool == "mcp__alex__settings_set":
        key = str(tool_input.get("key") or "").strip()
        return None if key in MAY_SET else f"changing {key} needs the user"
    if tool == "Bash":
        return check_bash(str(tool_input.get("command") or ""), cwd)
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        if not path:
            return None
        full = resolve(path, cwd)
        if full == os.path.realpath(os.path.join(HOME, CLAUDE_SETTINGS)):
            return settings_edit(tool, tool_input, full)
        return why_no_write(full)
    if tool in ("Read", "Grep") and path and private(resolve(path, cwd)):
        return f"{path} {private(resolve(path, cwd))}"
    return None


def main():
    try:
        data = json.load(sys.stdin)
        why = decide(data.get("tool_name"), data.get("tool_input"), data.get("cwd") or os.getcwd())
    except Exception as exc:              # a guard that cannot judge says no
        why = f"the safety guard could not check this ({type(exc).__name__})"
    if why:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": f"ALEX guard: {why}. Do not work around it; tell the user."}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
