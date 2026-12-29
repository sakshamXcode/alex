"""One ALEX Home window: find it, raise it, or (re)open it.

Home runs in its own browser profile (~/.troupe/alex/home-profile), so the browser process that owns
the Home window can be found exactly by argv, never by free text. On X11 the window is raised with a
standard _NET_ACTIVE_WINDOW request through libX11 (ctypes, stdlib only; no wmctrl/xdotool needed).
On macOS/Windows the process lookup goes through troupe.osal and raising is a no-op (returns False).
"""
import ctypes
import ctypes.util
import os
import time

from .. import osal, paths

BROWSER_NAMES = ("chrome", "google-chrome", "chromium", "chromium-browser", "brave", "brave-browser",
                 "google chrome", "brave browser", "msedge", "microsoft edge", "microsoft-edge")
TITLE = "A.L.E.X"


def profile_dir():
    return os.path.join(paths.troupe_home(), "alex", "home-profile")


def _argv(pid, proc_root="/proc"):
    if osal.OS != "linux":
        return osal.process_argv(pid)
    try:
        with open(os.path.join(proc_root, str(pid), "cmdline"), "rb") as fh:
            argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
    except OSError:
        return []
    # Chrome rewrites its main-process cmdline into ONE space-joined string; split it back on " --".
    if len(argv) == 1 and " --" in argv[0]:
        head, *rest = argv[0].split(" --")
        argv = [head] + ["--" + r for r in rest]
    return argv


def is_home_browser(argv, profile=None):
    """True only for the MAIN browser process of the ALEX Home profile (not renderers/helpers)."""
    if not argv:
        return False
    exe = os.path.basename(argv[0].replace("\\", "/")).lower()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    if not any(exe == n or exe.startswith(n) for n in BROWSER_NAMES):
        return False
    want = "--user-data-dir=" + (profile or profile_dir())
    return want in argv and not any(a.startswith("--type=") for a in argv)


def home_browser_pids(proc_root="/proc", profile=None):
    if osal.OS != "linux":
        found = []
        for p in osal.own_processes(max_age=1.0):
            name = (p.get("name") or "").lower()
            if any(n in name for n in ("chrome", "chromium", "brave", "msedge", "edge")) and \
                    is_home_browser(_argv(p["pid"]), profile):
                found.append(p["pid"])
        return found
    uid, found = os.getuid(), []
    try:
        names = os.listdir(proc_root)
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        try:
            if os.stat(os.path.join(proc_root, name)).st_uid != uid:
                continue
        except OSError:
            continue
        if is_home_browser(_argv(name, proc_root), profile):
            found.append(int(name))
    return found


def close_home_browser(pids, wait=4.0):
    """Stop our own Home-profile browser (exact argv, re-checked), then force-stop leftovers."""
    pids = [p for p in pids if is_home_browser(_argv(p))]
    for p in pids:
        osal.terminate(p)
    deadline = time.time() + wait
    while time.time() < deadline and any(is_home_browser(_argv(p)) for p in pids):
        time.sleep(0.1)
    for p in pids:
        if is_home_browser(_argv(p)):
            osal.terminate(p, force=True)


# ---------------------------------------------------------------- X11 raise (ctypes)
class _XClientMessage(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("l", ctypes.c_long * 5)]


class _XEvent(ctypes.Union):
    _fields_ = [("xclient", _XClientMessage), ("pad", ctypes.c_long * 24)]


def _x11():
    name = ctypes.util.find_library("X11")
    if not name:
        return None
    x = ctypes.cdll.LoadLibrary(name)
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XGetWindowProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
                                     ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]
    x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.POINTER(_XEvent)]
    x.XMapRaised.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x.XFlush.argtypes = [ctypes.c_void_p]
    x.XFree.argtypes = [ctypes.c_void_p]
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    return x


def _prop(x, dpy, win, atom, req_type, max_len=4096):
    typ, fmt, n, after, data = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
    if x.XGetWindowProperty(dpy, win, atom, 0, max_len, 0, req_type, ctypes.byref(typ), ctypes.byref(fmt),
                            ctypes.byref(n), ctypes.byref(after), ctypes.byref(data)) != 0 or not data.value:
        return None, 0, 0
    return data, fmt.value, n.value


def raise_window(display=None, title=TITLE, pids=None):
    """Activate the top-level window whose _NET_WM_NAME contains `title` (or owned by `pids`). True on success.
    X11 (Linux) only; elsewhere this is a no-op that returns False."""
    if osal.OS != "linux":
        return False
    display = display or os.environ.get("DISPLAY")
    if not display:
        return False
    try:
        x = _x11()
    except Exception:
        return False
    if not x:
        return False
    dpy = x.XOpenDisplay(display.encode())
    if not dpy:
        return False
    try:
        root = x.XDefaultRootWindow(dpy)
        a = lambda n: x.XInternAtom(dpy, n.encode(), 0)
        clients, fmt, n = _prop(x, dpy, root, a("_NET_CLIENT_LIST"), 33)       # XA_WINDOW = 33
        if not clients:
            return False
        wins = list(ctypes.cast(clients, ctypes.POINTER(ctypes.c_ulong))[:n])
        x.XFree(clients)
        utf8, name_atom, pid_atom = a("UTF8_STRING"), a("_NET_WM_NAME"), a("_NET_WM_PID")
        target = None
        for w in reversed(wins):                          # newest first
            data, fmt, n = _prop(x, dpy, w, name_atom, utf8)
            name = ctypes.string_at(data, n).decode("utf-8", "replace") if data else ""
            if data:
                x.XFree(data)
            pid = None
            pdata, pfmt, pn = _prop(x, dpy, w, pid_atom, 6)                    # XA_CARDINAL = 6
            if pdata:
                pid = ctypes.cast(pdata, ctypes.POINTER(ctypes.c_ulong))[0]
                x.XFree(pdata)
            if (title and title in name) or (pids and pid in pids):
                target = w
                break
        if not target:
            return False
        ev = _XEvent()
        ev.xclient.type = 33                              # ClientMessage
        ev.xclient.send_event = 1
        ev.xclient.window = target
        ev.xclient.message_type = a("_NET_ACTIVE_WINDOW")
        ev.xclient.format = 32
        ev.xclient.l[0] = 2                               # source = pager: WMs honour it without focus-steal checks
        ev.xclient.l[1] = 0
        mask = (1 << 20) | (1 << 19)                      # SubstructureRedirect | SubstructureNotify
        x.XMapRaised(dpy, target)                         # un-minimise
        x.XSendEvent(dpy, root, 0, mask, ctypes.byref(ev))
        x.XFlush(dpy)
        return True
    except Exception:
        return False
    finally:
        x.XCloseDisplay(dpy)
