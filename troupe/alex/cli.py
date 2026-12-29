"""`troupe alex status|set|home|control|ears|brain|questions|autostart` - settings, screens and the user's open decisions."""
import importlib
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid

from . import settings, window
from .. import osal
from ..face import launch

SERVICES = ("alex-ears.service",)
AUTOSTART_NAME = "alex-ears"            # same name as the Linux unit troupe install --alex writes
AUTOSTART_CMDS = (["troupe install --alex", "systemctl --user enable --now alex-ears.service"]
                  if osal.OS == "linux" else ["troupe alex autostart on"])
NEEDS = {
    "ears": "a microphone and offline STT (Vosk model or whisper.cpp binary + model); tts_engine",
    "brain": "an installed Claude or Gemini CLI, or an explicitly selected API key; starts only when asked",
    "weather": "city (or lat/lon) - a network call",
    "news": "news_feeds - a network call",
    "mail": "mail_route (m365_connector or graph) after a company-policy check",
}

QUESTIONS = (
    ("Your city (weather) and your name (greetings)",
     ["troupe alex set city Pune", "troupe alex set name <name>", "troupe alex set weather_enabled on"]),
    ("Speech-to-text engine: local Vosk or whisper.cpp; browser fallback while Home is open",
     ["troupe alex set stt_engine vosk", "troupe alex set vosk_model /path/to/vosk-model",
      "troupe alex set stt_engine browser", "troupe alex set stt_engine whisper",
      "troupe alex set whisper_bin /path/to/whisper-cli", "troupe alex set whisper_model /path/to/model.bin"]),
    ("Voice out: auto (best on this machine), local KittenTTS Micro Bruno, Piper, or the OS voice "
     "(spd-say on Linux, say on macOS, sapi on Windows)",
     ["troupe alex set tts_engine kitten", "troupe alex set kitten_voice bruno",
      "troupe alex set kitten_speed 1.1", "troupe alex set tts_engine piper"]),
    ("Outlook route (read-only + drafts) and whether company policy allows it",
     ["troupe alex set mail_route off", "troupe alex set mail_route m365_connector", "troupe alex set mail_route graph"]),
    ("Daily AI cap (0 = no cap); big work asks you first",
     ["troupe alex set daily_token_cap 0", "troupe alex set big_work_tokens 100000"]),
    ("Limits: at most 3 AI workers and 3 GB of RAM for troupe",
     ["troupe alex set max_ai_workers 3", "troupe alex set troupe_ram_cap_mb 3072"]),
    ("Turn the listening ears and the brain on",
     ["troupe alex set ears_enabled on", "troupe alex set brain_enabled on"]),
    ("Enable only the local listener at login after speech recognition is configured",
     AUTOSTART_CMDS),
)


def _systemctl(*args):
    exe = shutil.which("systemctl") if osal.OS == "linux" else None
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--user", *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.stdout.strip() or out.stderr.strip() or "unknown").splitlines()[0]


def status():
    data = settings.load()
    print(f"settings: {settings.settings_path()}")
    if data.get("muted"):
        since = data.get("muted_at") or "an unknown date"
        print(f"!! MIC MUTED since {since} - run `troupe alex set muted false` or tap Unmute on Home")
    for feature, need in NEEDS.items():
        print(f"  {feature:<8} {'ON ' if settings.is_on(feature) else 'off'}  needs: {need}")
    print(f"  name={data['name'] or '-'} city={data['city'] or '-'} stt={data['stt_engine']} "
          f"tts={data['tts_engine']} mail={data['mail_route']} "
          f"token_cap={data['daily_token_cap'] or 'none'} big_work>{data['big_work_tokens']} tokens asks first "
          f"workers<={data['max_ai_workers']} ram<={data['troupe_ram_cap_mb']}MB")
    from . import providers
    found = providers.status(data)
    print(f"  provider={data['provider']} available: " +
          ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in found.items()))
    if osal.OS == "linux" and shutil.which("systemctl"):
        for unit in SERVICES:
            print(f"  {unit}: {_systemctl('is-active', unit) or 'n/a'} / {_systemctl('is-enabled', unit) or 'n/a'}")
    elif osal.OS == "linux":
        print("  systemctl not available; services state unknown")
    else:
        print(f"  listener at login: {'on' if osal.autostart_status(AUTOSTART_NAME) else 'off'} "
              f"(troupe alex autostart on|off)")
    return 0


def autostart(args):
    """`troupe alex autostart on|off|status [--yes] [--now]`: start the local wake listener at login (user level)."""
    return osal.autostart_cli(AUTOSTART_NAME, osal.self_cmd("alex", "ears", windowless=True),
                              "A.L.E.X local wake listener", list(args))


def set_cmd(args):
    if len(args) < 2:
        print("usage: troupe alex set <key> <value>", file=sys.stderr)
        return 2
    key, value = args[0], " ".join(args[1:])
    try:
        stored = settings.set_value(key, value)
    except settings.InvalidSetting as exc:
        print(f"alex: {exc}", file=sys.stderr)
        return 2
    print(f"{key} = {stored!r}")
    return 0


def _open(page, extra, profile=False):
    up = launch.ensure_server()
    url = launch.app_url(launch.read_token(), page)
    cmd = launch.browser_command(url)
    if not up:
        print("alex: Face server did not answer within 5 s; opening anyway", file=sys.stderr)
    if not cmd:
        print("alex: no browser found for Face Home", file=sys.stderr)
        return 1
    env = launch.desktop_environment()
    if osal.OS == "linux" and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        print("alex: desktop display unavailable; Face Home was not opened", file=sys.stderr)
        return 1
    if profile and cmd[1:2] and cmd[1].startswith("--app="):
        # Home gets its own browser profile: one process we can find exactly, separate from your own browsing.
        os.makedirs(window.profile_dir(), exist_ok=True)
        extra = ["--user-data-dir=" + window.profile_dir(), "--no-first-run", "--no-default-browser-check",
                 "--disable-session-crashed-bubble",
                 "--check-for-update-interval=31536000"]
        # Mic: Chrome asks once ("Allow"), and this dedicated profile remembers it. (No unsafe auto-allow flag.)   # no "Can't update Chrome" bubble over Home + list(extra)
    if extra and cmd[-1] != url:
        cmd = cmd[:-1] + extra + [cmd[-1]]
    elif extra:
        cmd = cmd[:2] + extra + cmd[2:]
    if osal.OS == "linux" and shutil.which("systemd-run"):
        # Own user scope: restarting the listener service must not kill the Home window.
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect"] + cmd
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, env=env, **osal.detach_kwargs())
    print("alex: opened Face Home", flush=True)
    return 0 if up else 1


def _home_window_open():
    """True when Face reports a live Home page (an SSE client seen within the last heartbeats)."""
    from . import tools_mcp
    res = tools_mcp.face_request("GET", "/api/alex/home_open", timeout=1)
    return bool(isinstance(res, dict) and res.get("open"))


def _raise_window(pids=None):
    """Bring the ALEX Home window to the front (X11 via libX11; wmctrl/xdotool if present). Linux only."""
    if osal.OS != "linux":
        return window.raise_window(pids=pids)
    env = launch.desktop_environment()
    if not env.get("DISPLAY"):
        return False
    if window.raise_window(env["DISPLAY"], pids=pids):
        return True
    for cmd in (["wmctrl", "-a", "A.L.E.X"], ["xdotool", "search", "--name", "A.L.E.X", "windowactivate"]):
        if shutil.which(cmd[0]):
            try:
                if subprocess.run(cmd, env=env, capture_output=True, timeout=3).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
    return False


def _wait_live(seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _home_window_open():
            return True
        time.sleep(0.5)
    return _home_window_open()


_home_lock = threading.Lock()
_last_launch = [0.0]


def home():
    # Two wake paths (stream + utterance) can fire together: serialise, and never launch twice within 10 s.
    with _home_lock:
        if time.time() - _last_launch[0] < 10.0:
            _raise_window(window.home_browser_pids() or None)
            print("alex: Home was just opened; not opening another", flush=True)
            return 0
        return _home()


def _home():
    """Exactly one Home window.
    - ALEX's own Home browser is running -> bring it to the front. Never restart it: a "not live" reading
      can be a busy or reconnecting page, and restarting it is what made new pages appear.
    - Not running, but a live Home page exists elsewhere -> raise it by title; open ALEX's own only if that fails.
    - Nothing -> open it."""
    from . import tools_mcp
    pids = window.home_browser_pids()
    if pids:
        if _raise_window(pids):
            print("alex: Face Home already open; brought it to the front", flush=True)
        else:
            print("alex: Face Home already open (could not raise it)", flush=True)
    elif _home_window_open() and _raise_window(None):
        print("alex: Face Home already open; brought it to the front", flush=True)
    else:
        _last_launch[0] = time.time()
        failed = _open("alex", ["--start-fullscreen"], profile=True)
        if failed:
            return failed
    result = tools_mcp.face_post("/api/alex/open", {"run_id": uuid.uuid4().hex})
    if result.get("ok") is False:
        print("alex: Face Home opened, but the briefing could not start", file=sys.stderr)
        return 1
    return 0


def control():
    return _open("control", [])


def _delegate(name, args):
    try:
        mod = importlib.import_module(f"troupe.alex.{name}")
    except ImportError:
        print(f"alex: troupe.alex.{name} is not installed yet", file=sys.stderr)
        return 1
    return int(mod.run(args) or 0)


def questions():
    print("Open decisions only you can make (nothing is on until you answer):")
    for i, (text, cmds) in enumerate(QUESTIONS, 1):
        print(f"{i}. {text}")
        for c in cmds:
            print(f"     {c}")
    return 0


def uninstall():
    """Remove only ALEX-owned local files; Face and Remote Control are untouched."""
    from .. import install, paths
    ours = osal.OS == "linux" and any(os.path.basename(p) == "alex-ears.service" and os.path.exists(p)
                                      for p in install.alex_files(os.path.expanduser("~")))
    if ours:                  # only this home's own listener, never one another install set up
        _systemctl("disable", "--now", "alex-ears.service")
    if osal.OS != "linux" and osal.autostart_remove(AUTOSTART_NAME):
        print("removed the login entry for the listener")
    for path in install.alex_files(os.path.expanduser("~")):
        try:
            os.unlink(path)
            print(f"removed {path}")
        except FileNotFoundError:
            pass
    shutil.rmtree(paths.alex_dir(), ignore_errors=True)
    if ours:
        _systemctl("daemon-reload")
    print("ALEX listener and local settings removed; Face and Remote Control untouched")
    return 0


def usage():
    print("usage: troupe alex status | set <key> <value> | home | open | control | ears | brain | spending | locate | "
          "questions | autostart on|off|status | uninstall",
          file=sys.stderr)
    return 2


def run(argv):
    args = list(argv)
    sub = args.pop(0) if args else "status"
    if sub == "status":
        return status()
    if sub == "set":
        return set_cmd(args)
    if sub in ("home", "open", "open-up"):
        return home()
    if sub == "spending":
        from . import spending
        import json
        print(json.dumps(spending.summary(), indent=2))
        return 0
    if sub == "control":
        return control()
    if sub in ("ears", "brain"):
        return _delegate(sub, args)
    if sub == "locate":
        from troupe.alex import locate
        return locate.run(args)
    if sub == "questions":
        return questions()
    if sub == "uninstall":
        return uninstall()
    if sub == "autostart":
        return autostart(args)
    return usage()
