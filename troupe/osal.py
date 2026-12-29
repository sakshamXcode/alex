"""OS abstraction layer: one place for everything that differs between Linux, macOS and Windows. Stdlib only.

Callers never test sys.platform themselves; they ask this module. Every function degrades to a safe answer
(None / False / []) when the OS has no equivalent, so ALEX and Face never crash on a new platform.

    OS                                   "linux" | "macos" | "windows"
    python_exe() / self_cmd(*args)       argv that runs this package's CLI without relying on a shebang
    program(path)                        argv that starts another program (Windows: never through a .cmd)
    replace(src, dst)                    os.replace that waits while another process reads dst (Windows)
    detach_kwargs()                      Popen kwargs for a process that outlives its parent
    autostart_install/remove/status      user-level login start (systemd --user / XDG autostart, LaunchAgent,
                                         Startup folder). Never called implicitly; never needs admin/sudo.
    open_url(url)                        default browser
    mic_capture_cmd(rate, source)        argv that writes raw s16le mono PCM to stdout, or None
    pcm_player_cmd(rate)                 argv that plays raw s16le mono PCM from stdin, or None
    speak_cmd(text, rate, ...)           argv for the OS speech engine (spd-say / say / SAPI), or None
    mic_in_use_by_other(...) / screen_locked()   True/False, or None when unknown on this OS
    list_processes() / process_argv(pid) / terminate(pid, force) / current_uid()
    config_dir() / data_dir()            troupe's home (Linux/macOS: ~/.troupe; Windows: %APPDATA%\\troupe)
"""
import base64
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import webbrowser


def _detect(platform=None):
    p = platform or sys.platform
    if p.startswith("win") or p == "cygwin":
        return "windows"
    if p == "darwin":
        return "macos"
    return "linux"


OS = _detect()
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
PACKAGE_ROOT = os.path.dirname(PACKAGE_DIR)
LABEL_PREFIX = "com.troupe."            # macOS LaunchAgent label: com.troupe.<name>
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_DETACHED_PROCESS = 0x00000008
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_CONSOLE = 0x00000010


def _run(argv, timeout=5, **kw):
    """subprocess.run that never raises: CompletedProcess or None."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, **kw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ---------------------------------------------------------------- paths + self launch
def config_dir():
    """troupe's settings home. Same as paths.troupe_home() (which honours $TROUPE_HOME and keeps ~/.troupe)."""
    from . import paths
    return paths.troupe_home()


def data_dir():
    """Where troupe keeps state/logs. Kept together with config so existing installs never move."""
    return config_dir()


def logs_dir():
    path = os.path.join(data_dir(), "logs")
    os.makedirs(path, exist_ok=True)
    return path


def python_exe(windowless=False):
    """The running interpreter. windowless=True on Windows prefers pythonw.exe (no console window)."""
    exe = sys.executable or ("python" if OS == "windows" else "python3")
    if windowless and OS == "windows":
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(cand):
            return cand
    return exe


def troupe_launcher():
    return os.path.join(PACKAGE_ROOT, "bin", "troupe")


def self_cmd(*args, windowless=False):
    """argv that runs `troupe <args>` on any OS: <python> <root>/bin/troupe ... (bin/troupe fixes sys.path),
    else <python> -m troupe ... (callers then set PYTHONPATH, see self_env())."""
    launcher = troupe_launcher()
    if os.path.isfile(launcher):
        return [python_exe(windowless), launcher] + [str(a) for a in args]
    return [python_exe(windowless), "-m", "troupe"] + [str(a) for a in args]


def program(path):
    """argv that starts the program at `path`. On Windows npm installs a .cmd in front of the real program; everything passed
    to a .cmd goes through cmd.exe, which breaks quotes and new lines and can run part of a text as a command. So start what
    stands behind it, and give scripts the interpreter that a shebang names elsewhere."""
    if OS != "windows":
        return [path]
    kind = os.path.splitext(path)[1].lower()
    if kind in (".cmd", ".bat"):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                named = re.findall(r'"%(?:~dp0|dp0%)[\\/]?([^"%]+)"', fh.read())
        except OSError:
            named = []
        for rel in reversed(named):
            real = os.path.normpath(os.path.join(os.path.dirname(path), rel))
            if os.path.basename(real).lower() != "node.exe" and os.path.isfile(real):
                return program(real)
        raise RuntimeError(f"{path} hides the real program; set its .exe in ALEX's settings instead")
    if kind == ".py":
        return [python_exe(), path]
    if kind in (".js", ".mjs", ".cjs"):
        return [shutil.which("node") or "node", path]
    return [path]


def self_env(base=None):
    """Environment with PYTHONPATH pointing at this package's root (for `-m troupe` launches)."""
    env = dict(os.environ if base is None else base)
    env["PYTHONPATH"] = os.pathsep.join([PACKAGE_ROOT] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


def shell_join(argv):
    """Quote argv for a human to paste into this OS's shell."""
    if OS == "windows":
        return subprocess.list2cmdline([str(a) for a in argv])
    return " ".join(shlex.quote(str(a)) for a in argv)


def bare_program(path):
    """A program path that needs no quotes in any Windows shell: "C:/Program Files/x.exe" becomes "C:/PROGRA~1/x.exe".
    Quoted as before when Windows keeps no short names on that drive."""
    odd = re.compile(r"[^\w:./~+-]")
    if odd.search(path.replace("\\", "/")):
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(1024)
            if 0 < ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024) < 1024:
                path = buf.value
        except (AttributeError, OSError):       # not really Windows (tests)
            pass
    path = path.replace("\\", "/")
    return f'"{path}"' if odd.search(path) else path


def hook_shell_join(argv):
    """A command string for AI-tool hook/command configs. POSIX: shlex quoting. Windows: forward slashes, the program
    without quotes and the rest in double quotes, which both shells of Claude Code there run: Git Bash, and PowerShell
    when Git Bash is missing (it would only print a line that starts with a quote)."""
    if OS != "windows":
        return " ".join(shlex.quote(str(a)) for a in argv)
    out = [bare_program(str(argv[0]))]
    for a in argv[1:]:
        a = str(a).replace("\\", "/")
        out.append('"%s"' % a.replace('"', '\\"') if (not a or re.search(r'[\s"&|<>^()%!]', a) or "/" in a) else a)
    return " ".join(out)


def detach_kwargs():
    """Popen kwargs so the child survives us and gets no terminal signals."""
    if OS == "windows":
        return {"creationflags": _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def no_window_kwargs():
    """Popen kwargs that keep a console helper (ffmpeg, PowerShell...) from flashing a window on Windows."""
    return {"creationflags": _CREATE_NO_WINDOW} if OS == "windows" else {}


def new_console_kwargs():
    """Popen kwargs that open the child in its own visible console window (Windows only; {} elsewhere)."""
    return {"creationflags": _CREATE_NEW_CONSOLE} if OS == "windows" else {}


def has_display():
    """Can a GUI window be opened? Linux needs DISPLAY/WAYLAND_DISPLAY; macOS and Windows always have a desktop."""
    if OS != "linux":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def open_url(url):
    """Open url in the default browser. True when something was launched."""
    try:
        if webbrowser.open(url):
            return True
    except Exception:
        pass
    if OS == "linux" and shutil.which("xdg-open"):
        try:
            subprocess.Popen([shutil.which("xdg-open"), url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **detach_kwargs())
            return True
        except OSError:
            return False
    return False


# ---------------------------------------------------------------- browsers (for --app windows)
_LINUX_BROWSERS = ("google-chrome", "chromium", "chromium-browser", "brave-browser", "brave", "microsoft-edge")
_MAC_BROWSERS = ("Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium",
                 "Brave Browser.app/Contents/MacOS/Brave Browser", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
_WIN_BROWSERS = (r"Google\Chrome\Application\chrome.exe", r"BraveSoftware\Brave-Browser\Application\brave.exe",
                 r"Chromium\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")


def find_app_browsers():
    """Chromium-family browsers that support --app/--user-data-dir, best first."""
    found = []
    if OS == "macos":
        for root in ("/Applications", os.path.expanduser("~/Applications")):
            found += [os.path.join(root, rel) for rel in _MAC_BROWSERS if os.path.isfile(os.path.join(root, rel))]
    elif OS == "windows":
        roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        for rel in _WIN_BROWSERS:
            for root in roots:
                if root and os.path.isfile(os.path.join(root, rel)):
                    found.append(os.path.join(root, rel))
                    break
        for name in ("chrome", "msedge", "brave"):
            exe = shutil.which(name)
            if exe and exe not in found:
                found.append(exe)
    else:
        found = [shutil.which(n) for n in _LINUX_BROWSERS if shutil.which(n)]
    return found


# ---------------------------------------------------------------- autostart (user level only)
def _safe_name(name):
    n = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-.")
    if not n:
        raise ValueError("autostart name is empty")
    return n


def _home():
    return os.path.expanduser("~")


def _systemd_unit_path(name):
    return os.path.join(_home(), ".config", "systemd", "user", f"{name}.service")


def _xdg_desktop_path(name):
    return os.path.join(_home(), ".config", "autostart", f"{name}.desktop")


def _launch_agent_path(name):
    return os.path.join(_home(), "Library", "LaunchAgents", f"{LABEL_PREFIX}{name}.plist")


def _startup_dir():
    appdata = os.environ.get("APPDATA") or os.path.join(_home(), "AppData", "Roaming")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def _startup_path(name):
    return os.path.join(_startup_dir(), f"{name}.vbs")


def _systemd_quote(arg):
    arg = str(arg)
    if arg and not re.search(r'[\s"\'\\$%;]', arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$").replace("%", "%%") + '"'


def systemd_unit_text(argv, description=""):
    return ("[Unit]\nDescription={d}\n\n[Service]\nExecStart={cmd}\nEnvironment=PYTHONPATH={root}\n"
            "Restart=on-failure\n\n[Install]\nWantedBy=default.target\n").format(
        d=(description or "troupe").replace("\n", " "), cmd=" ".join(_systemd_quote(a) for a in argv),
        root=PACKAGE_ROOT)


def xdg_desktop_text(argv, description="", name="troupe"):
    exec_line = " ".join('"%s"' % str(a).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`")
                         .replace("$", "\\$") if re.search(r'[\s"\'\\$`]', str(a)) else str(a) for a in argv)
    exec_line = exec_line.replace("%", "%%")
    return ("[Desktop Entry]\nType=Application\nName={n}\nComment={d}\nExec={e}\nTerminal=false\n"
            "X-GNOME-Autostart-enabled=true\n").format(n=name, d=(description or name).replace("\n", " "), e=exec_line)


def launch_agent_bytes(name, argv, description=""):
    path_env = os.environ.get("PATH") or ""
    extra = [p for p in ("/opt/homebrew/bin", "/usr/local/bin") if p not in path_env.split(os.pathsep)]
    data = {
        "Label": LABEL_PREFIX + name,
        "ProgramArguments": [str(a) for a in argv],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},       # like systemd Restart=on-failure
        "ProcessType": "Interactive",
        "EnvironmentVariables": {"PATH": os.pathsep.join([p for p in [path_env] + extra if p]),
                                 "PYTHONPATH": PACKAGE_ROOT},
        "StandardOutPath": os.path.join(data_dir(), "logs", f"{name}.log"),
        "StandardErrorPath": os.path.join(data_dir(), "logs", f"{name}.log"),
    }
    if description:
        data["Comment"] = description
    return plistlib.dumps(data)


def startup_vbs_text(argv, description=""):
    """A hidden (window style 0) launcher for the Windows Startup folder. VBScript strings double their quotes."""
    cmd = subprocess.list2cmdline([str(a) for a in argv]).replace('"', '""')
    return ("' {d}\r\n' Written by troupe. Delete this file to stop it starting at login.\r\n"
            'CreateObject("WScript.Shell").Run "{c}", 0, False\r\n').format(
        d=(description or "troupe").replace("\n", " "), c=cmd)


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    replace(tmp, path)
    return path


def replace(src, dst, wait=1.0):
    """os.replace that waits out a reader. Windows refuses to replace a file while someone has it open, and
    several ALEX processes read these small files; elsewhere this is plain os.replace."""
    end = time.monotonic() + wait
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if OS != "windows" or time.monotonic() >= end:
                raise
            time.sleep(0.02)


def confirm(question, assume_yes=False, stream=None):
    """Ask a yes/no question on the terminal. Never assumes yes unless told to; no terminal -> False."""
    if assume_yes:
        return True
    stdin = stream or sys.stdin
    try:
        if not stdin.isatty():
            return False
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, OSError, ValueError):
        return False


def autostart_cli(name, argv, description, args, out=None):
    """Shared `... autostart on|off|status [--yes] [--now]` handler. Asks before writing anything."""
    out = out or sys.stdout
    sub = args[0] if args else "status"
    if sub == "status":
        print(f"{description} at login: {'on' if autostart_status(name) else 'off'}", file=out)
        return 0
    if sub == "off":
        print(f"{description}: removed from login" if autostart_remove(name)
              else f"{description}: was not set to start at login", file=out)
        return 0
    if sub != "on":
        print("usage: autostart on|off|status [--yes] [--now]", file=sys.stderr)
        return 2
    print(f"This adds a login entry (user level, no admin) that runs:\n  {shell_join(argv)}", file=out)
    if not confirm("Allow this?", "--yes" in args):
        print("nothing changed (run with --yes to confirm without a prompt)", file=out)
        return 1
    path = autostart_install(name, argv, description, start_now="--now" in args)
    print(f"{description} will start at login: {path}", file=out)
    return 0


def autostart_install(name, argv, description="", enable=True, start_now=False):
    """Start `argv` at the user's login. Returns the path written. User level only (no admin/sudo ever).

    Linux: systemd --user unit (+ `systemctl --user daemon-reload` and `enable` when enable=True) when systemctl
    exists, else an XDG autostart .desktop. macOS: ~/Library/LaunchAgents/com.troupe.<name>.plist (RunAtLoad; runs
    from next login, or now with start_now). Windows: <name>.vbs in the per-user Startup folder."""
    name = _safe_name(name)
    argv = [str(a) for a in argv]
    if not argv:
        raise ValueError("autostart argv is empty")
    if OS == "macos":
        os.makedirs(os.path.join(data_dir(), "logs"), exist_ok=True)
        path = _write(_launch_agent_path(name), launch_agent_bytes(name, argv, description))
        if start_now and shutil.which("launchctl"):
            _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL_PREFIX}{name}"])
            _run(["launchctl", "bootstrap", f"gui/{os.getuid()}", path])
        return path
    if OS == "windows":
        path = _write(_startup_path(name), startup_vbs_text(argv, description))
        if start_now:
            try:
                subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, **detach_kwargs())
            except OSError:
                pass
        return path
    systemctl = shutil.which("systemctl")
    if systemctl:
        path = _write(_systemd_unit_path(name), systemd_unit_text(argv, description))
        if enable:
            _run([systemctl, "--user", "daemon-reload"])
            _run([systemctl, "--user", "enable"] + (["--now"] if start_now else []) + [f"{name}.service"])
        return path
    return _write(_xdg_desktop_path(name), xdg_desktop_text(argv, description, name))


def autostart_remove(name):
    """Undo autostart_install. True when something was removed."""
    name = _safe_name(name)
    removed = False
    if OS == "macos":
        path = _launch_agent_path(name)
        if os.path.exists(path) and shutil.which("launchctl"):
            _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL_PREFIX}{name}"])
        paths_ = [path]
    elif OS == "windows":
        paths_ = [_startup_path(name)]
    else:
        unit = _systemd_unit_path(name)
        systemctl = shutil.which("systemctl")
        if os.path.exists(unit) and systemctl:
            _run([systemctl, "--user", "disable", "--now", f"{name}.service"], timeout=15)
        paths_ = [unit, _xdg_desktop_path(name)]
    for p in paths_:
        try:
            os.unlink(p)
            removed = True
        except FileNotFoundError:
            pass
        except OSError:
            pass
    if removed and OS == "linux" and shutil.which("systemctl"):
        _run([shutil.which("systemctl"), "--user", "daemon-reload"])
    return removed


def autostart_status(name):
    """True when `name` is set to start at login."""
    name = _safe_name(name)
    if OS == "macos":
        return os.path.isfile(_launch_agent_path(name))
    if OS == "windows":
        return os.path.isfile(_startup_path(name))
    unit = _systemd_unit_path(name)
    if os.path.isfile(unit):
        systemctl = shutil.which("systemctl")
        if not systemctl:
            return False
        out = _run([systemctl, "--user", "is-enabled", f"{name}.service"])
        return bool(out and out.stdout.strip() in ("enabled", "enabled-runtime", "linked"))
    desktop = _xdg_desktop_path(name)
    if os.path.isfile(desktop):
        try:
            with open(desktop, encoding="utf-8") as fh:
                return "X-GNOME-Autostart-enabled=false" not in fh.read()
        except OSError:
            return False
    return False


# ---------------------------------------------------------------- audio
def _dshow_audio_devices():
    """Audio capture device names ffmpeg's dshow sees (Windows)."""
    ff = shutil.which("ffmpeg")
    if not ff:
        return []
    out = _run([ff, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], timeout=8)
    if not out:
        return []
    names, audio_section = [], False
    for line in (out.stderr or "").splitlines():
        if "DirectShow audio devices" in line:
            audio_section = True
            continue
        if "DirectShow video devices" in line:
            audio_section = False
            continue
        if "Alternative name" in line:
            continue
        m = re.search(r'"([^"]+)"(\s*\((audio|video)\))?', line)
        if not m:
            continue
        kind = m.group(3)
        if kind == "audio" or (kind is None and audio_section):
            names.append(m.group(1))
    return names


def mic_capture_cmd(rate=16000, source=None):
    """argv writing raw signed 16-bit little-endian mono PCM at `rate` to stdout, or None (ears then explain
    that the offline listener needs a capture tool; Home's browser speech still works)."""
    rate = int(rate)
    source = str(source or "").strip() or None
    if OS == "linux":
        if shutil.which("parecord"):
            cmd = ["parecord", "--raw", "--format=s16le", f"--rate={rate}", "--channels=1"]
            return cmd + [f"--device={source}"] if source else cmd
        if shutil.which("arecord"):
            return ["arecord", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"]
        return None
    if OS == "macos":
        if shutil.which("rec") and not source:
            return [shutil.which("rec"), "-q", "-t", "raw", "-r", str(rate), "-e", "signed-integer", "-b", "16",
                    "-c", "1", "-"]
        if shutil.which("ffmpeg"):
            dev = source if source and source.startswith(":") else ":" + (source or "default")
            return [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "avfoundation", "-i", dev,
                    "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]
        if shutil.which("rec"):
            return [shutil.which("rec"), "-q", "-t", "raw", "-r", str(rate), "-e", "signed-integer", "-b", "16",
                    "-c", "1", "-"]
        return None
    # windows
    if shutil.which("ffmpeg"):
        name = source or next(iter(_dshow_audio_devices()), None)
        if name:
            return [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "dshow",
                    "-i", f"audio={name}", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]
    if shutil.which("sox"):
        return [shutil.which("sox"), "-q", "-t", "waveaudio", source or "default", "-t", "raw", "-r", str(rate),
                "-e", "signed-integer", "-b", "16", "-c", "1", "-"]
    return None


def mic_capture_hint():
    """One line telling the user what to install for the offline listener on this OS."""
    return {"linux": "install PulseAudio/PipeWire tools (parecord) or alsa-utils (arecord)",
            "macos": "install sox (`brew install sox`) or ffmpeg (`brew install ffmpeg`)",
            "windows": "install ffmpeg (`winget install ffmpeg`) and allow microphone access for desktop apps"}[OS]


def pcm_player_cmd(rate):
    """argv that plays raw s16le mono PCM at `rate` from stdin, or None."""
    rate = int(rate)
    if OS == "linux":
        player = shutil.which("paplay") or shutil.which("aplay")
        if not player:
            return None
        if os.path.basename(player) == "paplay":
            return [player, "--raw", f"--rate={rate}", "--channels=1", "--format=s16le"]
        return [player, "-q", "-r", str(rate), "-f", "S16_LE", "-t", "raw"]
    play = shutil.which("play") if OS == "macos" else None
    if play:
        return [play, "-q", "-t", "raw", "-r", str(rate), "-e", "signed-integer", "-b", "16", "-c", "1", "-"]
    ffplay = shutil.which("ffplay")
    if ffplay:
        return [ffplay, "-nodisp", "-autoexit", "-loglevel", "error", "-f", "s16le", "-ar", str(rate),
                "-ac", "1", "-i", "-"]
    if OS == "windows" and shutil.which("sox"):
        return [shutil.which("sox"), "-q", "-t", "raw", "-r", str(rate), "-e", "signed-integer", "-b", "16",
                "-c", "1", "-", "-t", "waveaudio", "default"]
    return None


def speech_engines():
    """OS speech engines present here, best first: spd-say (Linux), say (macOS), sapi (Windows)."""
    found = []
    if OS == "linux" and shutil.which("spd-say"):
        found.append("spd-say")
    if OS == "macos" and shutil.which("say"):
        found.append("say")
    if OS == "windows" and (shutil.which("powershell") or shutil.which("pwsh")):
        found.append("sapi")
    return found


def _ps_encoded(script):
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _ps_quote(text):
    """PowerShell single-quoted literal (no expansion); typographic single quotes are quote chars there too."""
    return "'" + re.sub("['\u2018\u2019\u201a\u201b]", "''", text) + "'"


def speak_cmd(text, rate=0, engine=None, voice_type=None, pitch=None):
    """argv speaking `text` with the OS engine, or None. rate is -100..100 (0 = normal) like spd-say.
    engine: None/'auto' = best for this OS; 'spd-say' | 'say' | 'sapi' force one (None when absent)."""
    text = str(text or "").strip()
    try:
        rate = max(-100, min(100, int(rate or 0)))
    except (TypeError, ValueError):
        rate = 0
    engines = speech_engines()
    if engine in (None, "", "auto"):
        engine = engines[0] if engines else None
    if not text or engine not in engines:
        return None
    if engine == "spd-say":
        cmd = ["spd-say", "-w", "-r", str(rate)]
        if voice_type:
            cmd += ["-t", str(voice_type)]
        if pitch:
            cmd += ["-p", str(int(pitch))]
        return cmd + ["--", text]
    if engine == "say":
        cmd = [shutil.which("say") or "say"]
        if rate:
            cmd += ["-r", str(int(max(90, min(360, 180 * (1 + rate / 100.0)))))]
        return cmd + [(" " + text) if text.startswith("-") else text]
    ps = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
    script = ("Add-Type -AssemblyName System.Speech; "
              "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.Rate = {int(round(rate / 10.0))}; $s.Speak({_ps_quote(text)})")
    return [ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", _ps_encoded(script)]


# ---------------------------------------------------------------- mic / lock state
def _pactl_capture_blocks():
    out = _run(["pactl", "list", "source-outputs"], timeout=3)
    if not out or out.returncode:
        return None
    return out.stdout.split("Source Output #")[1:]


def mic_in_use_by_other(own_pid=None, ignore_pids=(), own_names=("ALEX", "parecord")):
    """Is another app recording from the microphone? True/False, or None when this OS cannot tell.

    Linux: PulseAudio/PipeWire capture clients (pactl), skipping our own pid and `ignore_pids` (e.g. ALEX's Home
    browser). Windows: the per-user microphone consent store says which desktop apps are recording now.
    macOS: no stdlib-readable source -> None."""
    ignore = {int(p) for p in (ignore_pids or ())}
    if OS == "linux":
        if not shutil.which("pactl"):
            return None
        blocks = _pactl_capture_blocks()
        if blocks is None:
            return None
        names = "|".join(re.escape(n) for n in own_names)
        for block in blocks:
            m = re.search(r'application\.process\.id\s*=\s*"?(\d+)', block)
            pid = int(m.group(1)) if m else None
            if pid is not None and (pid == own_pid or pid in ignore):
                continue
            if not re.search(r'application\.name\s*=\s*"?(?:' + names + r')"?', block, re.I):
                return True
        return False
    if OS == "windows":
        return _windows_mic_in_use()
    return None


def _windows_mic_in_use(skip=("ffmpeg", "sox")):
    try:
        import winreg
    except ImportError:
        return None
    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base)
    except OSError:
        return None

    def in_use(key):
        try:
            stop = winreg.QueryValueEx(key, "LastUsedTimeStop")[0]
            start = winreg.QueryValueEx(key, "LastUsedTimeStart")[0]
            return bool(start) and not stop
        except OSError:
            return False

    def walk(key, depth):
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                return False
            i += 1
            try:
                child = winreg.OpenKey(key, sub)
            except OSError:
                continue
            app = sub.replace("#", "\\").lower()
            if not any(s in os.path.basename(app) for s in skip) and in_use(child):
                return True
            if depth and walk(child, depth - 1):
                return True

    try:
        return walk(root, 1)
    except OSError:
        return None


def screen_locked():
    """True/False, or None when unknown. Linux: logind LockedHint. macOS: ioreg CGSSessionScreenIsLocked.
    Windows: the input desktop cannot be switched to while the lock screen is up."""
    if OS == "linux":
        session = os.environ.get("XDG_SESSION_ID")
        if not session or not shutil.which("loginctl"):
            return None
        out = _run(["loginctl", "show-session", session, "-p", "LockedHint", "--value"], timeout=3)
        if not out or out.returncode:
            return None
        return out.stdout.strip().lower() in ("yes", "true")
    if OS == "macos":
        if not shutil.which("ioreg"):
            return None
        out = _run(["ioreg", "-n", "Root", "-d1"], timeout=3)
        if not out or out.returncode:
            return None
        return bool(re.search(r'"CGSSessionScreenIsLocked"\s*=\s*Yes', out.stdout))
    try:
        import ctypes
        user32 = ctypes.windll.user32
        desk = user32.OpenInputDesktop(0, False, 0x0100)      # DESKTOP_SWITCHDESKTOP
        if not desk:
            return True
        try:
            return not user32.SwitchDesktop(desk)
        finally:
            user32.CloseDesktop(desk)
    except Exception:
        return None


# ---------------------------------------------------------------- processes
def current_uid():
    """Owner key comparable with list_processes()['uid']: the POSIX uid, or the Windows session id."""
    if hasattr(os, "getuid"):
        return os.getuid()
    try:
        import ctypes
        sid = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:
        pass
    return -1


def split_windows_cmdline(cmd):
    """CommandLineToArgvW rules (quotes, 2n / 2n+1 backslashes) in pure Python."""
    args, cur, i, quoted, have = [], [], 0, False, False
    cmd = cmd or ""
    while i < len(cmd):
        c = cmd[i]
        if c == "\\":
            j = i
            while j < len(cmd) and cmd[j] == "\\":
                j += 1
            n = j - i
            if j < len(cmd) and cmd[j] == '"':
                cur.append("\\" * (n // 2))
                if n % 2:
                    cur.append('"')
                    i = j + 1
                else:
                    i = j
                have = True
                continue
            cur.append("\\" * n)
            i, have = j, True
            continue
        if c == '"':
            if quoted and i + 1 < len(cmd) and cmd[i + 1] == '"':
                cur.append('"')
                i += 2
                continue
            quoted, have = not quoted, True
            i += 1
            continue
        if c in " \t" and not quoted:
            if have or cur:
                args.append("".join(cur))
                cur, have = [], False
            i += 1
            continue
        cur.append(c)
        have = True
        i += 1
    if have or cur:
        args.append("".join(cur))
    return args


def parse_cpu_time(text):
    """ps TIME '[[dd-]hh:]mm:ss[.cc]' -> seconds."""
    text = (text or "").strip()
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d) if d.isdigit() else 0
    secs = 0.0
    try:
        for part in text.split(":"):
            secs = secs * 60 + float(part)
    except ValueError:
        return 0.0
    return days * 86400 + secs


def parse_ps_mac(main_out, comm_out=""):
    """Parse `ps -axww -o pid=,ppid=,uid=,user=,rss=,time=,lstart=,args=` (+ optional `-o pid=,comm=`)."""
    comms = {}
    for line in (comm_out or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            comms[int(parts[0])] = parts[1].strip()
    procs = []
    for line in (main_out or "").splitlines():
        f = line.split()
        if len(f) < 11 or not f[0].isdigit():
            continue
        try:
            pid, ppid, uid, rss = int(f[0]), int(f[1]), int(f[2]), int(f[4])
        except ValueError:
            continue
        try:
            start = time.mktime(time.strptime(" ".join(f[6:11]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            start = None
        m = re.match(r"\s*(?:\S+\s+){11}(.*)$", line)
        cmdline = m.group(1).strip() if m else ""
        exe = comms.get(pid) or (cmdline.split()[0] if cmdline else "")
        argv = cmdline.split()
        if exe and cmdline.startswith(exe):           # keep a spaced executable path as one argv[0]
            argv = [exe] + cmdline[len(exe):].split()
        procs.append({"pid": pid, "ppid": ppid, "uid": uid, "user": f[3], "rss_kb": rss,
                      "cpu_time": parse_cpu_time(f[5]), "start": start, "name": os.path.basename(exe) or "?",
                      "exe": exe, "cmdline": cmdline, "argv": argv})
    return procs


WIN_PS_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue'; $e=[datetime]'1970-01-01';"
    "try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{};"
    "Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{"
    "pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; name=$_.Name; cmd=$_.CommandLine; exe=$_.ExecutablePath;"
    "ws=[int64]$_.WorkingSetSize; k=[int64]$_.KernelModeTime; u=[int64]$_.UserModeTime; sid=[int]$_.SessionId;"
    "start=$(if ($_.CreationDate) { [int64](($_.CreationDate.ToUniversalTime() - $e).TotalMilliseconds) } else { 0 })"
    "} } | ConvertTo-Json -Compress")


def parse_win_processes(text):
    """Parse the JSON WIN_PS_SCRIPT prints (one object or a list)."""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    procs = []
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict):
            continue
        try:
            pid = int(d.get("pid"))
        except (TypeError, ValueError):
            continue
        cmd = d.get("cmd") or ""
        name = d.get("name") or ""
        start_ms = int(d.get("start") or 0)
        procs.append({"pid": pid, "ppid": int(d.get("ppid") or 0), "uid": int(d.get("sid") if d.get("sid") is not None else -1),
                      "user": "", "rss_kb": int(d.get("ws") or 0) // 1024,
                      "cpu_time": (int(d.get("k") or 0) + int(d.get("u") or 0)) / 1e7,
                      "start": start_ms / 1000.0 if start_ms else None, "name": name,
                      "exe": d.get("exe") or "", "cmdline": cmd,
                      "argv": split_windows_cmdline(cmd) if cmd else ([d["exe"]] if d.get("exe") else [])})
    return procs


def _linux_processes(proc_root="/proc"):
    clk = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    page_kb = (os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096) // 1024
    btime = 0.0
    try:
        with open(os.path.join(proc_root, "stat"), encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("btime"):
                    btime = float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    procs = []
    try:
        names = [n for n in os.listdir(proc_root) if n.isdigit()]
    except OSError:
        return procs
    for n in names:
        base = os.path.join(proc_root, n)
        try:
            with open(os.path.join(base, "stat"), encoding="utf-8", errors="replace") as fh:
                stat = fh.read()
            with open(os.path.join(base, "cmdline"), "rb") as fh:
                argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
            uid = os.stat(base).st_uid
            name = stat[stat.index("(") + 1:stat.rindex(")")]
            f = stat[stat.rindex(")") + 2:].split()
            procs.append({"pid": int(n), "ppid": int(f[1]), "uid": uid, "user": str(uid),
                          "rss_kb": int(f[21]) * page_kb, "cpu_time": (int(f[11]) + int(f[12])) / clk,
                          "start": btime + int(f[19]) / clk if btime else None, "name": name,
                          "exe": argv[0] if argv else "", "cmdline": " ".join(argv), "argv": argv})
        except (OSError, ValueError, IndexError):
            continue
    return procs


_proc_cache = {"t": 0.0, "list": []}


def list_processes(max_age=0.0, proc_root="/proc"):
    """[{pid, ppid, name, exe, cmdline, argv, rss_kb, cpu_time (s), uid, user, start (epoch s or None)}].
    max_age > 0 reuses a listing that is at most that many seconds old (PowerShell is slow to start)."""
    now = time.time()
    if max_age and now - _proc_cache["t"] <= max_age:
        return list(_proc_cache["list"])
    if OS == "linux":
        procs = _linux_processes(proc_root)
    elif OS == "macos":
        env = dict(os.environ, LC_ALL="C", LANG="C")
        main = _run(["ps", "-axww", "-o", "pid=,ppid=,uid=,user=,rss=,time=,lstart=,args="], timeout=10, env=env)
        comm = _run(["ps", "-axww", "-o", "pid=,comm="], timeout=10, env=env)
        procs = parse_ps_mac(main.stdout if main else "", comm.stdout if comm else "")
    else:
        ps = shutil.which("powershell") or shutil.which("pwsh")
        out = _run([ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", _ps_encoded(WIN_PS_SCRIPT)],
                   timeout=30, creationflags=_CREATE_NO_WINDOW) if ps else None
        procs = parse_win_processes(out.stdout if out and out.returncode == 0 else "")
    _proc_cache.update(t=now, list=procs)
    return list(procs)


def _mac_argv(pid):
    """Exact argv of a macOS process via sysctl(KERN_PROCARGS2) (ctypes), or None."""
    try:
        import ctypes
        import ctypes.util
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        mib = (ctypes.c_int * 3)(1, 49, int(pid))           # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t(0)
        if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
            return None
        return parse_procargs2(buf.raw[:size.value])
    except Exception:
        return None


def parse_procargs2(raw):
    if len(raw) < 4:
        return None
    argc = int.from_bytes(raw[:4], sys.byteorder)
    rest = raw[4:]
    end = rest.find(b"\0")
    if end < 0:
        return None
    rest = rest[end:].lstrip(b"\0")                         # skip exec path + padding
    parts = rest.split(b"\0")
    return [p.decode("utf-8", "replace") for p in parts[:argc]]


def process_argv(pid, proc_root="/proc"):
    """Exact argv of one process ([] when gone/unreadable)."""
    if OS == "linux":
        try:
            with open(os.path.join(proc_root, str(pid), "cmdline"), "rb") as fh:
                return [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except OSError:
            return []
    if OS == "macos":
        argv = _mac_argv(pid)
        if argv is not None:
            return argv
    for p in list_processes(max_age=2.0):
        if p["pid"] == int(pid):
            return list(p["argv"])
    return []


def own_processes(max_age=0.0):
    """list_processes() limited to this user (Windows: this logon session)."""
    me = current_uid()
    return [p for p in list_processes(max_age) if p.get("uid") == me]


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if OS == "windows":
        return any(p["pid"] == pid for p in list_processes(max_age=1.0))
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def process_actions():
    """Control Room actions this OS supports. Windows has no pause/resume signal."""
    return ("stop", "force_stop") if OS == "windows" else ("pause", "resume", "stop", "force_stop")


def signal_process(pid, action):
    """pause | resume | stop | force_stop one pid. Returns the signal/method name. Raises OSError subclasses
    (ProcessLookupError, PermissionError) like os.kill; ValueError for an action this OS cannot do."""
    pid = int(pid)
    if OS == "windows":
        if action == "stop":
            exe = shutil.which("taskkill")
            out = _run([exe, "/PID", str(pid)], timeout=10) if exe else None
            if out is None or out.returncode != 0:
                text = ((out.stdout or "") + (out.stderr or "")) if out else ""
                if "not found" in text.lower():
                    raise ProcessLookupError(pid)
                raise PermissionError(text.strip()[:120] or "taskkill failed")
            return "WM_CLOSE"
        if action == "force_stop":
            os.kill(pid, signal.SIGTERM)          # TerminateProcess on Windows
            return "TerminateProcess"
        raise ValueError(f"{action} is not supported on Windows")
    sig = {"pause": signal.SIGSTOP, "resume": signal.SIGCONT, "stop": signal.SIGTERM,
           "force_stop": signal.SIGKILL}[action]
    os.kill(pid, sig)
    return sig.name


def terminate(pid, force=False):
    """Stop one process (graceful unless force). True when the request was delivered."""
    try:
        signal_process(pid, "force_stop" if force else "stop")
        return True
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------- host numbers (non-Linux; Linux reads /proc)
def memory():
    """{"total", "available"} bytes, or None."""
    if OS == "macos":
        total = _run(["sysctl", "-n", "hw.memsize"])
        vm = _run(["vm_stat"])
        try:
            tot = int(total.stdout.strip())
        except (AttributeError, ValueError):
            return None
        free = 0
        if vm and vm.returncode == 0:
            m = re.search(r"page size of (\d+)", vm.stdout)
            page = int(m.group(1)) if m else 4096
            for key in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
                mm = re.search(re.escape(key) + r":\s+(\d+)", vm.stdout)
                if mm:
                    free += int(mm.group(1)) * page
        return {"total": tot, "available": min(free, tot)}
    if OS == "windows":
        try:
            import ctypes

            class MEMSTAT(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = MEMSTAT()
            st.dwLength = ctypes.sizeof(MEMSTAT)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return {"total": int(st.ullTotalPhys), "available": int(st.ullAvailPhys)}
        except Exception:
            return None
    return None


def battery():
    """{"percent", "status"} or None."""
    if OS == "macos":
        out = _run(["pmset", "-g", "batt"])
        m = re.search(r"(\d+)%;\s*([a-zA-Z ]+)", out.stdout if out else "")
        return {"percent": int(m.group(1)), "status": m.group(2).strip().title()} if m else None
    if OS == "windows":
        try:
            import ctypes

            class PS(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                            ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            st = PS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                pct = st.BatteryLifePercent & 0xFF
                if pct <= 100 and (st.BatteryFlag & 0xFF) != 128:
                    return {"percent": pct, "status": "Charging" if st.ACLineStatus == 1 else "Discharging"}
        except Exception:
            return None
    return None


def load_average():
    try:
        return list(os.getloadavg())
    except (AttributeError, OSError):
        return [0.0, 0.0, 0.0]
