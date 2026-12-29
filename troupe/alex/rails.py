#!/usr/bin/env python3
"""PreToolUse guard for every chat ALEX runs (its brain, its jobs, chats it opens).

Keeps ALEX out of system config, secrets and whatever the user marked off limits, and stops it committing or pushing.
The user's own list lives in <troupe home>/alex/off_limits.json (only the user edits it):
    {"folders": ["~/work"], "git_remotes": ["git.example.com"], "hosts": ["example.com"], "windows": ["Payroll"],
     "allow_connectors": false}
Off-limits folders are read-only and nothing in them is run; off-limits hosts are refused. It is a tripwire on the
obvious routes, not a sandbox: a script ALEX writes and runs can still reach anything the user can. Runs standalone
(no package import) so a broken troupe tree does not switch it off.
Commands are read the way Bash, PowerShell and cmd read them; Linux, macOS and Windows spellings are all known here.
"""
import glob
import json
import os
import re
import sys

WINDOWS = os.name == "nt"


def real(path):
    """Where a path really leads: links and Windows short names (C:/Users/ADMINI~1) followed, so one place has one spelling."""
    return os.path.realpath(re.sub(r"^[\\/]{2}[?.][\\/](?=[A-Za-z]:)", "", path) if WINDOWS else path)


HOME = real(os.path.expanduser("~"))          # the home folder itself can be reached through a link
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
SYSTEM_PREFIXES = ("/etc", "/usr", "/boot", "/var", "/opt", "/root", "/lib", "/lib64", "/sbin", "/bin", "/sys",
                   "/System", "/Library", "/private/etc") + tuple(
                       os.environ[k] for k in ("SystemRoot", "ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "ProgramData")
                       if WINDOWS and os.environ.get(k))
# Under the home folder: remote access, credentials.
PRIVATE = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".config/gcloud", ".config/openvpn", ".cisco",
           ".claude/.credentials.json", ".codex/auth.json", ".troupe/face.token", ".config/gh", ".docker/config.json",
           "Library/Keychains", "AppData/Roaming/gcloud", "AppData/Roaming/GitHub CLI", "AppData/Roaming/Microsoft/Credentials",
           "AppData/Local/Microsoft/Credentials", "AppData/Roaming/Microsoft/Protect", "AppData/Local/Microsoft/Vault")
# Code that holds the locks. ALEX cannot edit it, and the restarter refuses code where it differs from the good copy.
LOCKED = ("troupe/alex/rails.py", "troupe/alex/desktop.py", "troupe/alex/reboot.py", "troupe/face/claude_chat.py")
NO_WRITE = (".claude/hooks", ".claude.json", ".gitconfig", ".npmrc", ".pypirc", ".config/pip", ".bashrc",
            ".bash_profile", ".profile", ".zshrc", ".config/autostart", ".config/systemd", "Library/LaunchAgents",
            ".config/dconf", ".local/share/applications", "AppData/Roaming/Microsoft/Windows/Start Menu",
            "Documents/PowerShell", "Documents/WindowsPowerShell", "OneDrive/Documents/PowerShell",
            "OneDrive/Documents/WindowsPowerShell") + tuple(os.path.join(REPO, p) for p in LOCKED)
# The same, in ALEX's own data folder.
NO_WRITE_ALEX = ("settings.json", "off_limits.json", "good.json", "snapshots")
# Databases and private-network addresses; the user's own hosts are added from off_limits.json.
PRIVATE_NET = re.compile(r"(mongodb(\+srv)?|postgres(ql)?|mysql|redis)://|"
                         r"\b(10\.\d+|172\.(1[6-9]|2\d|3[01])|192\.168)\.\d+\.\d+", re.I)
NETWORK = re.compile(r"^(python[\d.]*|py|node|deno|bun|curl|wget|nc|ncat|socat|telnet|perl|ruby|http|iwr|irm|"
                     r"invoke-webrequest|invoke-restmethod)$")
# Never run inside off-limits folders: any of these could read .env and reach the servers behind it.
PROGRAMS = re.compile(r"^(python[\d.]*|node|npm|npx|yarn|pnpm|bun|deno|uvicorn|gunicorn|celery|flask|pytest|make|java|"
                      r"mvn|gradle|streamlit|bash|sh|zsh|source|\.|perl|ruby|py|dotnet|cargo|go|powershell|pwsh|cmd)$")
GIT_READS = {"log", "status", "diff", "show", "blame", "branch", "rev-parse", "ls-files", "grep", "shortlog",
             "rev-list", "for-each-ref", "cat-file", "describe"}
CLAUDE_SETTINGS = ".claude/settings.json"
# Settings ALEX may change by itself; every other one needs the user (mirrors tools_mcp.ALEX_MAY_SET).
MAY_SET = ("name", "user_title", "currency", "city", "lat", "lon", "weather_country_code", "speech_rate", "speech_pitch", "speech_voice_type",
           "voice_engine", "kitten_voice", "kitten_speed", "greet_on", "news_enabled", "weather_enabled", "muted",
           "front_model", "heavy_model", "agent_model", "tracker_model", "build_model")
# Programs that can reach ALEX's controls or the desktop from a command line.
RUNNERS = re.compile(r"^(python[\d.]*|py|node|deno|bun|curl|wget|nc|ncat|socat|telnet|(troupe|alex)(\.py)?|perl|"
                     r"ruby|bash|sh|zsh|powershell|pwsh|cmd|iwr|irm|invoke-webrequest|invoke-restmethod)$")
CONTROLS = re.compile(r"7377|face\.token|face_request|face_post|tools_mcp|alex[ ./]+reboot|mark_good|/api/(alex|git)/|"
                      r"settings\.(save|set_value)|\balex(\.py|\.cmd)?[\"']?\s+(set|setup|stop|uninstall|autostart)\b|troupe[ ./]+setup|"
                      r"consent_|off_limits|alex[ .]+desktop|\bdesktop\.(click|type_text|press|"
                      r"open_app|focus)|xtest|libxtst|disableallhooks", re.I)
STOPPERS = {"kill", "pkill", "killall", "xkill", "skill", "taskkill", "tskill", "stop-process", "spps"}
OPENERS = {"xdg-open", "gtk-launch", "gio", "xdotool", "ydotool", "wtype", "gnome-terminal", "x-terminal-emulator",
           "konsole", "xterm", "tilix", "kitty", "alacritty", "systemd-run", "at", "open", "osascript", "start", "start-process",
           "saps", "explorer", "rundll32", "mshta", "cscript", "wscript", "wt", "conhost", "wsl", "invoke-expression", "iex",
           "invoke-item", "ii", "start-job", "invoke-command", "icm"}
SECRET_NAME = re.compile(r"^(\.env(\..+)?|.+\.pem|.+\.key|id_(rsa|ed25519|ecdsa)|\.netrc|\.git-credentials)$", re.I)
SAFE_ENV = re.compile(r"\.(example|sample|template|dist)$", re.I)

FORBIDDEN = {"sudo", "su", "doas", "pkexec", "apt", "apt-get", "dpkg", "snap", "yum", "dnf", "nmcli", "iptables",
             "ufw", "nft", "openvpn", "wg", "wg-quick", "mkfs", "dd", "shutdown", "reboot", "poweroff", "halt",
             "mount", "umount", "useradd", "usermod", "userdel", "passwd", "visudo", "docker", "podman", "flatpak",
             "pipx", "timedatectl", "hostnamectl", "localectl", "loginctl", "sysctl", "modprobe", "insmod", "rmmod",
             "swapon", "swapoff", "resolvectl", "update-alternatives", "ifconfig", "route", "rfkill", "bluetoothctl",
             "gdbus", "dbus-send", "busctl", "gnome-extensions",
             # macOS
             "launchctl", "networksetup", "scutil", "systemsetup", "dscl", "security", "csrutil", "spctl", "softwareupdate", "pmset",
             # Windows
             "reg", "regedit", "regini", "schtasks", "sc", "netsh", "net", "net1", "diskpart", "format", "bcdedit", "takeown",
             "icacls", "cacls", "msiexec", "runas", "gsudo", "secedit", "wmic", "vssadmin", "dism", "setx", "powercfg", "logoff",
             "pnputil", "cmdkey", "vaultcmd", "wevtutil"}
# PowerShell commands that change the machine: services, tasks, users, firewall, software, Defender, execution policy.
PS_SYSTEM = re.compile(r"^(?!get-|test-|find-)\w+-(executionpolicy|service|computer|module|package|script|psresource|scheduled\w+|"
                       r"local(user|group\w*)|net\w+|dnsclient\w*|windowsoptionalfeature|windowscapability|appx\w+|mppreference|"
                       r"acl|psrepository|disk|partition|volume|timezone)$")
INSTALLERS = {"brew", "port", "winget", "choco", "scoop", "pacman", "zypper", "gem"}
REMOTE = {"ssh", "scp", "sftp", "ssh-add", "ssh-copy-id"}
WRAPPERS = {"env", "nohup", "nice", "ionice", "time", "timeout", "stdbuf", "setsid", "xargs", "command", "exec"}
REMOVES = {"rm", "rmdir", "mv", "chmod", "chown", "shred", "rd", "del", "erase", "move", "ren", "remove-item", "ri", "move-item",
           "mi", "rename-item", "rni"}                                       # these also reach what lies inside a folder
WRITES_ALL = REMOVES | {"tee", "truncate", "mkdir", "touch", "md", "new-item", "ni", "set-content", "add-content", "ac",
                        "clear-content", "clc", "out-file", "tee-object", "set-itemproperty", "sp", "new-itemproperty",
                        "remove-itemproperty", "rp", "clear-item", "cli", "set-item", "si"}
COPIES = {"cp", "copy", "copy-item", "cpi", "xcopy", "robocopy"}
WRITES_LAST = COPIES | {"ln", "install", "rsync", "expand-archive"}
READERS = COPIES | {"cat", "head", "tail", "less", "more", "grep", "sed", "awk", "base64", "xxd", "od", "strings", "scp",
                    "curl", "source", ".", "type", "gc", "get-content", "select-string", "sls", "findstr", "certutil"}
REGISTRY = re.compile(r"^(hk(lm|cu|cr|u|cc|ey_\w+):|registry::)", re.I)
DB_CLIENTS = {"mongo", "mongosh", "mongodump", "mongoexport", "mongoimport", "mongorestore", "psql", "mysql",
              "redis-cli"}


def _env(match):
    return os.environ.get(match.group(1) or match.group(2)) or match.group(0)


def resolve(path, cwd):
    path = re.sub(r"\$(?:\{env:(\w+)\}|env:(\w+))", _env, str(path), flags=re.I)          # PowerShell's $env:APPDATA
    path = re.sub(r"\$HOME\b|\$\{HOME\}", lambda m: HOME, path)
    path = os.path.expandvars(os.path.expanduser(path))
    if WINDOWS and path.startswith("/") and not path.startswith("//"):                    # Git Bash: /c/Users, /etc
        drive = re.match(r"^/([a-zA-Z])(?=/|$)", path)
        if drive:
            path = drive.group(1) + ":/" + path[3:]
        elif re.match(r"^/tmp(?=/|$)", path):
            path = (os.environ.get("TEMP") or HOME) + path[4:]
        else:
            path = (os.environ.get("ProgramFiles") or "C:/Program Files") + "/Git" + path
    if not os.path.isabs(path):
        path = os.path.join(cwd or HOME, path)
    return real(path)


def _under(path, root):
    path, root = os.path.normcase(path), os.path.normcase(root)
    if sys.platform == "darwin":                                                         # ~/.SSH is ~/.ssh there
        path, root = path.lower(), root.lower()
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _system(path):
    """True for the system's own folders. A home folder that lies below one (/var/home/me) is still the user's."""
    return any(_under(path, p) and not (HOME != p and _under(HOME, p) and _under(path, HOME)) for p in SYSTEM_PREFIXES)


def secret(path):
    path = real(path)
    name = os.path.basename(path)
    if SECRET_NAME.match(name) and not SAFE_ENV.search(name):
        return True
    return _under(path, os.path.join(os.path.dirname(alex_home()), "face.token")) or \
        any(_under(path, real(os.path.join(HOME, p))) for p in PRIVATE)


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
    path = real(path)
    if any(_under(path, real(os.path.join(HOME, os.path.expanduser(d)))) for d in limits("folders")):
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
    path = real(path)
    if _system(path):
        return f"{path} is system configuration"
    if secret(path):
        return f"{path} holds secrets or access keys"
    if any(_under(path, real(os.path.join(HOME, p))) for p in NO_WRITE) or \
            any(_under(path, os.path.join(alex_home(), p)) for p in NO_WRITE_ALEX):
        return f"{path} holds ALEX's locks; only the user edits it"
    if _under(path, REPO) and _json("settings.json").get("consent_self_edit") is not True:
        return "changing ALEX's own code is off (the user can allow it with `alex setup`)"
    if off_limits(path):
        return f"{path} is off limits, which is read-only for ALEX"
    return None


def why_no_remove(path):
    """Like why_no_write, for a command that also reaches everything inside: nothing guarded may lie in this folder."""
    path = real(path)
    keep = [HOME] + [os.path.join(HOME, p) for p in PRIVATE + NO_WRITE] + [os.path.join(alex_home(), p) for p in NO_WRITE_ALEX] + \
        [os.path.join(HOME, os.path.expanduser(d)) for d in limits("folders")] + [p for p in SYSTEM_PREFIXES if os.path.isabs(p)]
    inside = next((p for p in keep if _under(real(p), path) and os.path.exists(p)), None)
    return why_no_write(path) or (f"{path} contains {inside}, which must stay" if inside else None)


HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2[ \t]*(?=\n|$)|$)", re.S)
FED_TO_A_SHELL = re.compile(r"(?:^|[\s;|&(])(?:\S*/)?(?:ba|z|da)?sh\b[^\n;|&]*$")


def _segments(cmd, shell="bash"):
    """The simple commands in a command line, as lists of words: split at ; | & newlines, brackets, and inside $( ) too.
    Quoted text stays one word; > and < stay words of their own. shell: "bash", or "powershell" (also right for cmd)."""
    ps = shell == "powershell"
    if not ps:                                   # text of a here-document is data, unless a shell reads it
        cmd = HEREDOC.sub(lambda m: m.group(3) + "\n" + (m.group(4) if FED_TO_A_SHELL.search(cmd[:m.start()]) else ""), cmd)
    escape = "`" if ps else "\\"
    found, seg, word, quote, inner = [], [], None, None, []

    def end_word():
        nonlocal word
        if word is not None:
            seg.append(word)
        word = None

    def end_segment():
        nonlocal seg
        end_word()
        if seg:
            found.append(seg)
        seg = []

    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            if ch == quote:
                if ps and cmd[i + 1:i + 2] == quote:            # 'it''s'
                    word, i = word + ch, i + 1
                else:
                    quote = None
            elif ch == escape and quote == '"' and i + 1 < n:
                word, i = word + (cmd[i + 1] if ps or cmd[i + 1] in '"\\$`\n' else ch + cmd[i + 1]), i + 1
            else:
                if quote == '"' and (cmd.startswith("$(", i) or (ch == "`" and not ps)):
                    inner.append(re.split(r"`" if ch == "`" else r"\)", cmd[i + (1 if ch == "`" else 2):], maxsplit=1)[0])
                word += ch
        elif ch in "'\"":
            quote, word = ch, word or ""
        elif ch == escape and i + 1 < n:
            i += 1
            if cmd[i] != "\n":                                  # escaped newline: the command goes on
                word = (word or "") + cmd[i]
        elif ch == "#" and word is None:                        # a comment, only where a word could start
            i = (cmd.find("\n", i) if "\n" in cmd[i:] else n) - 1
        elif ch in " \t\r":
            end_word()
        elif ch in "<>&|":
            j = i
            while j < n and cmd[j] in "<>&|":
                j += 1
            run = cmd[i:j]
            if "<" in run or ">" in run:
                end_word()
                seg.append(run.replace("|", ""))
            else:
                end_segment()
            i = j - 1
        elif ch in ";()\n" or (ch == "`" and not ps) or (ch in "{}" and (ps or word is None) and not cmd.startswith("${", i - 1)):
            if ch in "{}" and word is not None and word.endswith("$"):
                word += ch
            else:
                end_segment()
        else:
            word = (word or "") + ch
        i += 1
    end_segment()
    yield from found
    for text in inner:
        yield from _segments(text, shell)
    if quote:                                                    # a quote that never ends: look at the rest as plain words too
        for part in re.split(r"[;|&()\n]+", cmd):
            if part.split():
                yield part.split()


def _base(word):
    return re.split(r"[/\\]", str(word).lower())[-1]


def _name(word):
    """The program a word starts, however it is spelled: C:\\Git\\cmd\\git.exe, /usr/bin/git and GIT are all git."""
    return re.sub(r"\.(exe|cmd|bat|com|ps1)$", "", _base(word)) or str(word)


def _strip(seg):
    """Drop VAR=x and wrapper commands so `env A=1 timeout 5 sudo x` is seen as sudo."""
    while seg:
        head = _name(seg[0])
        if re.match(r"^\w+=", seg[0]) or head in ("then", "do", "else", "elif", "if", "while", "until", "!", "foreach-object", "%"):
            seg = seg[1:]
        elif head in WRAPPERS:
            seg = seg[1:]
            while seg and (seg[0].startswith("-") or re.match(r"^[\d.]+[smhd]?$", seg[0])):
                seg = seg[1:]
        else:
            break
    return seg


def _values(args, windows_flags):
    """The paths in PowerShell and cmd arguments: `a,b` is two, `-Path:x` is x, `/s` is a switch."""
    out = []
    for a in args:
        named = re.match(r"^-\w+:(.+)$", a)
        a = named.group(1) if named else a
        if a.startswith("-") or a == "<" or (windows_flags and re.match(r"^/[\w-]{1,3}(:.*)?$", a)):
            continue
        out += [v for v in a.split(",") if v] if windows_flags else [a]
    return out


def _expand(path):
    """The files a path with * or ? stands for, and the folder itself when everything in it is meant."""
    if not re.search(r"[*?\[]", path):
        return [path]
    folder, last = os.path.split(path)
    return ([folder] if last in ("*", "*.*", ".*", "{*,.*}") else []) + [os.path.realpath(p) for p in glob.glob(path)[:300]] or [path]


def _nested(head, rest):
    """(command text, its shell) when this command runs another command line, else None. Text None: it cannot be read."""
    if head in ("bash", "sh", "zsh", "dash"):
        return next(((rest[j + 1], "bash") for j, a in enumerate(rest[:-1]) if re.match(r"^-\w*c$", a)), None)
    if head == "cmd":
        at = next((j for j, a in enumerate(rest) if re.match(r"^/{1,2}[ck]", a, re.I)), None)
        return (" ".join([rest[at].lstrip("/")[1:]] + rest[at + 1:]), "powershell") if at is not None else None
    if head in ("powershell", "pwsh"):
        j = 0
        while j < len(rest):
            a = rest[j].lower()
            if re.match(r"^-e(c|n\w*)?$", a):
                return None, "powershell"                        # -EncodedCommand
            if re.match(r"^-c(o\w*)?$", a):
                return " ".join(rest[j + 1:]), "powershell"
            if re.match(r"^-f(i\w*)?$", a):
                return None if len(rest) > j + 1 else (None, "powershell")
            if not a.startswith("-"):
                return " ".join(rest[j:]), "powershell"
            j += 2 if re.match(r"^-(ex|ep|v|w|psc|wo|o|i|config|cust|se)", a) and not re.match(r"^-(noni|nop|nol)", a) else 1
    return None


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


def _write_reason(word, cwd, removes=False):
    """Why a command may not write to (or remove) what this word names, or None."""
    if re.sub(r"^\\\\\.\\", "", str(word)).lower() in ("/dev/null", "/dev/stdout", "/dev/stderr", "nul", "$null"):
        return None
    if REGISTRY.match(word):
        return "the registry is system configuration"
    full = resolve(word, cwd)
    if full == real(os.path.join(HOME, CLAUDE_SETTINGS)):
        return "change Claude settings with the Edit tool so the guards can be checked"
    for path in _expand(full):
        why = why_no_remove(path) if removes else why_no_write(path)
        if why:
            return why
    return None


def check_command(cmd, cwd, shell="bash", depth=0):
    """The reason this command line is refused, or None."""
    segments = list(_segments(cmd, shell))
    ps = shell == "powershell"
    heads = [_name(s[0]) for s in (_strip(list(seg)) for seg in segments) if s]
    if any(RUNNERS.match(h) for h in heads) and CONTROLS.search(cmd):
        return "that reaches ALEX's own controls, which need the user's tap"
    cwd = real(cwd or HOME)
    for raw in segments:
        if ps and not WINDOWS:
            raw = [w.replace("\\", "/") for w in raw]               # PowerShell takes both on Linux and macOS
        words, i = [], 0
        while i < len(raw):
            tok = raw[i]
            if tok and set(tok) <= set("<>&") and ">" in tok:          # redirect: the next word is written
                if i + 1 < len(raw):
                    if words and (words[-1].isdigit() or words[-1] == "*"):
                        words.pop()
                    target = raw[i + 1]
                    if not target.isdigit():
                        why = _write_reason(target, cwd)
                        if why:
                            return why
                    i += 2
                    continue
            words.append(tok)
            i += 1
        seg = _strip(words)
        if ps and seg and re.match(r"^\$\w+$", seg[0]) and seg[1:2] == ["="]:     # $x = git push
            seg = seg[2:]
        if not seg:
            continue
        head, rest = _name(seg[0]), seg[1:]
        args = _values(rest, ps)
        if head in ("cd", "chdir", "pushd", "set-location", "sl", "push-location"):
            cwd = resolve(args[0] if args else HOME, cwd)
            continue
        if head in REMOTE or (head == "rsync" and any(re.match(r"^[\w.@-]+:", a) for a in args)):
            return f"`{head}` reaches another machine"
        if head in DB_CLIENTS:
            return "databases are off limits"
        if NETWORK.match(head) and net_blocked(cmd):
            return "that reaches a database, a private network or an off-limits host"
        if (head in ("gsettings", "dconf") and any(a in ("set", "reset", "write", "load", "reset-recursively") for a in args)) \
                or (head == "defaults" and any(a in ("write", "delete", "import", "rename") for a in args)) \
                or (head == "ip" and any(a in ("add", "del", "delete", "set", "flush", "change", "replace") for a in args)):
            return "desktop and network settings are not ALEX's to change"
        if (re.match(r"^pip[\d.]*$", head) or "pip" in rest) and any(a in ("install", "uninstall") for a in rest) \
                or (head in ("npm", "yarn", "pnpm") and any(a in ("-g", "--global", "global") for a in rest)) \
                or (head in INSTALLERS and not (args and args[0] in ("list", "search", "info", "show", "outdated", "status"))):
            return "installing software needs the user"
        local = seg[0].startswith(("./", ".\\"))
        if PROGRAMS.match(head) or local:
            used = [seg[0]] if "/" in seg[0] or (ps and "\\" in seg[0]) else []
            if off_limits(cwd) or any(off_limits(resolve(a, cwd)) for a in used + [a for a in args if "/" in a or "\\" in a]):
                return "running code in an off-limits folder is refused"
        if head in FORBIDDEN and not (ps and head == "sc" and not re.match(r"^sc\.exe$", _base(seg[0]))) or head.startswith("mkfs."):
            return f"`{head}` changes the system"
        if PS_SYSTEM.match(head):
            return f"`{seg[0]}` changes the system"
        if head in STOPPERS and not (head == "kill" and args and all(a[:1] in "%$" for a in args)):
            return "stopping a program needs the user's tap (use agents_stop)"
        if head in OPENERS or (head == "crontab" and "-l" not in rest):
            return f"`{head}` goes around the guard (to open things use app_open)"
        nested = _nested(head, rest)
        if nested:
            why = "a hidden command cannot be checked" if nested[0] is None or depth >= 3 else \
                check_command(nested[0], cwd, nested[1], depth + 1)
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
        if head == "gh" and "--push" in rest:
            return "ALEX never pushes; the user does that"
        if head in READERS:
            for a in args:
                for path in _expand(resolve(a.lstrip("@"), cwd)):
                    if private(path):
                        return f"{a} {private(path)}"
        targets = []
        if head in WRITES_ALL or (ps and head == "sc"):
            targets = args
        elif head in WRITES_LAST and args:
            named = [rest[j + 1] for j, a in enumerate(rest[:-1]) if re.match(r"^-des\w*$", a, re.I)]
            targets = named or args[-1:]
        elif head == "sed" and any(a == "--in-place" or re.match(r"^-\w*i", a) for a in rest):
            targets = args[1:]
        for word in targets:
            why = _write_reason(word, cwd, removes=head in REMOVES)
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
    if tool in ("Bash", "PowerShell"):
        cmd = str(tool_input.get("command") or "")
        why = check_command(cmd, cwd, tool.lower())
        if not why and WINDOWS and "\\" in cmd and tool == "Bash":      # C:\\x without quotes: Bash drops the \\, the writer meant it
            why = check_command(re.sub(r"(?:\b[A-Za-z]:|~)\\[^\s\"';|&<>]*", lambda m: m.group(0).replace("\\", "/"), cmd), cwd)
        return why
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        if not path:
            return None
        full = resolve(path, cwd)
        if full == real(os.path.join(HOME, CLAUDE_SETTINGS)):
            return settings_edit(tool, tool_input, full)
        return why_no_write(full)
    if tool in ("Read", "Grep") and path and private(resolve(path, cwd)):
        return f"{path} {private(resolve(path, cwd))}"
    return None


def main():
    try:
        stream = getattr(sys.stdin, "buffer", None)     # the hook sends UTF-8 on every OS
        data = json.loads(stream.read().decode("utf-8-sig", "replace") if stream else sys.stdin.read())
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
