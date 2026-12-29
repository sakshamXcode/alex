"""`troupe face open|stop|status|serve` - start the Face server if needed and open its app window.

Stdlib only. `run(argv)` is the dispatcher; `serve` is forwarded to troupe.face.server.run.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

from .. import osal, paths

HOST = "127.0.0.1"
PORT = 7377
PILL_SIZE = (260, 120)
BROWSERS = ("google-chrome", "chromium", "chromium-browser", "brave-browser", "brave")


def token_path():
    return os.path.join(paths.troupe_home(), "face.token")


def pid_path():
    return os.path.join(paths.troupe_home(), "face.pid")


def read_token():
    try:
        with open(token_path(), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def app_url(token, page=""):
    return f"http://{HOST}:{PORT}/{page}" + (f"?t={token}" if token else "")


def is_running(token=None, timeout=1.0):
    """True when the server answers /api/state with our token."""
    token = read_token() if token is None else token
    if not token:
        return False
    req = urllib.request.Request(f"http://{HOST}:{PORT}/api/state", headers={"X-Troupe-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_server():
    """Spawn `python3 -m troupe face serve --no-open` detached (no console window on Windows)."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [os.path.dirname(paths.PACKAGE_DIR)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return subprocess.Popen(
        [osal.python_exe(windowless=True), "-m", "troupe", "face", "serve", "--no-open"], env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, **osal.detach_kwargs())


def _has_service():
    return osal.OS == "linux" and \
        os.path.exists(os.path.expanduser("~/.config/systemd/user/troupe-face.service")) and shutil.which("systemctl")


def ensure_server(wait=5.0):
    if is_running():
        return True
    if _has_service():
        # Start the real user service (not a detached copy that would later block it from binding the port).
        subprocess.run(["systemctl", "--user", "start", "troupe-face"], capture_output=True, timeout=10)
    else:
        start_server()
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(0.25)
        if is_running():
            return True
    return False


def browser_command(url, size=None):
    """argv that opens `url` as an app window (optional (w, h)), else the default browser, else None.
    Linux: Chrome/Chromium/Brave on PATH, then xdg-open. macOS/Windows: installed Chrome/Brave/Edge (osal),
    then `open` on macOS; Windows returns None and callers fall back to osal.open_url."""
    extra = [f"--window-size={size[0]},{size[1]}"] if size else []
    if osal.OS != "linux":
        found = osal.find_app_browsers()
        if found:
            return [found[0], f"--app={url}"] + extra
        if osal.OS == "macos" and shutil.which("open"):
            return [shutil.which("open"), url]
        return None
    for name in BROWSERS:
        exe = shutil.which(name)
        if exe:
            return [exe, f"--app={url}"] + extra
    exe = shutil.which("xdg-open")
    return [exe, url] if exe else None


def desktop_environment():
    """Use the current desktop session when a user service started before login.

    ALEX's systemd listener can start before GNOME imports DISPLAY and
    XAUTHORITY. Query the user manager at launch time and copy only the
    variables needed to open a local window.
    """
    env = dict(os.environ)
    if osal.OS != "linux":
        return env
    try:
        result = subprocess.run(["systemctl", "--user", "show-environment"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2)
    except (OSError, subprocess.SubprocessError):
        return env
    if result.returncode:
        return env
    allowed = {"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE",
               "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"}
    for line in result.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep and key in allowed and value and not env.get(key):
            env[key] = value
    return env


def open_window(pill=False):
    up = ensure_server()
    url = app_url(read_token(), "static/pill.html" if pill else "")
    cmd = browser_command(url, PILL_SIZE if pill else None)
    if not up:
        print("face: server did not answer within 5 s; opening anyway", file=sys.stderr)
    if not cmd:
        if osal.OS != "linux" and osal.open_url(url):
            print("face: opened Face in the default browser")
            return 0 if up else 1
        print(f"face: no browser found; open {url}")
        return 1 if not up else 0
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, env=desktop_environment(), **osal.detach_kwargs())
    print("face: opened local Face window")
    return 0 if up else 1


def _is_face_server(argv):
    """True only for a real Face server process: `<python> -m troupe face serve …` or `<…>/troupe face serve …`.
    Matching on argv (not on free text) means a shell or editor whose command line merely mentions
    "troupe face serve" is never touched."""
    if not argv:
        return False
    exe = os.path.basename(argv[0].replace("\\", "/")).lower()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    if exe.startswith("python") and argv[1:5] == ["-m", "troupe", "face", "serve"]:
        return True
    if exe == "troupe" and argv[1:3] == ["face", "serve"]:
        return True
    if exe.startswith("python") and len(argv) > 3 and os.path.basename(argv[1].replace("\\", "/")) == "troupe" \
            and argv[2:4] == ["face", "serve"]:
        return True
    return False


def _same_home(pid, proc_root="/proc"):
    """False only when that server clearly belongs to another troupe home (a second install or a test copy)."""
    try:
        with open(os.path.join(proc_root, str(pid), "environ"), "rb") as fh:
            env = dict(p.split("=", 1) for p in fh.read().decode("utf-8", "replace").split("\0") if "=" in p)
    except OSError:
        return True
    home = env.get("TROUPE_HOME") or (os.path.join(env["HOME"], ".troupe") if env.get("HOME") else "")
    return not home or os.path.realpath(home) == os.path.realpath(paths.troupe_home())


def _server_pids(proc_root="/proc"):
    if osal.OS != "linux":
        me = os.getpid()
        return [p["pid"] for p in osal.own_processes()
                if p["pid"] != me and "troupe" in (p.get("cmdline") or "") and _is_face_server(p.get("argv"))]
    me, uid = os.getpid(), os.getuid()
    found = []
    for name in os.listdir(proc_root):
        if not name.isdigit() or int(name) == me:
            continue
        try:
            if os.stat(os.path.join(proc_root, name)).st_uid != uid:
                continue
            with open(os.path.join(proc_root, name, "cmdline"), "rb") as fh:
                argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except OSError:
            continue
        if _is_face_server(argv) and _same_home(name, proc_root):
            found.append(int(name))
    return found


def stop():
    if _has_service() and subprocess.run(["systemctl", "--user", "is-active", "--quiet", "troupe-face"]).returncode == 0:
        subprocess.run(["systemctl", "--user", "stop", "troupe-face"], capture_output=True, timeout=15)
        print("face: stopped (service)")
        return 0
    pids = []
    try:
        with open(pid_path(), encoding="utf-8") as fh:
            pid = int(fh.read().strip())
        # A stale pid file may point at a reused PID: only trust it if that process IS a Face server.
        if pid in _server_pids():
            pids.append(pid)
    except (OSError, ValueError):
        pass
    try:
        pids += [p for p in _server_pids() if p not in pids]
    except OSError:
        pass
    if not pids:
        print("face: not running")
        return 0
    for pid in pids:
        osal.terminate(pid, force=osal.OS == "windows")    # a windowless server ignores a Windows close request
    print("face: stopped")
    return 0


def status():
    up = is_running()
    print(json.dumps({"running": up, "url": f"http://{HOST}:{PORT}/", "token_file": token_path(),
                      "token": bool(read_token())}))
    return 0 if up else 1


def run(argv):
    args = list(argv)
    sub = args[0] if args else "open"
    if sub == "--open":
        sub = "open"
    if sub == "serve":
        try:
            from . import server
        except ImportError:
            print("face: server module is not installed", file=sys.stderr)
            return 1
        return int(server.run(args) or 0)
    if sub == "open":
        return open_window()
    if sub == "pill":
        return open_window(pill=True)
    if sub == "stop":
        return stop()
    if sub == "status":
        return status()
    if sub == "autostart":
        return osal.autostart_cli("troupe-face", osal.self_cmd("face", "serve", "--no-open", windowless=True),
                                  "troupe Face server", args[1:])
    print("usage: troupe face [open|pill|stop|status|serve [--no-open]|autostart on|off|status]", file=sys.stderr)
    return 2
