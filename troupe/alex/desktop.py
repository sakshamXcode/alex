"""ALEX's hands on the desktop (X11): list windows, look at one, click, type, open apps. Stdlib plus libX11/libXtst.

Linux with X11 only; elsewhere every call answers with a clear refusal. Only a short list of simple apps may be looked
at or used (ALLOWED); browsers are not on it, because that is where sign-ins live. Input only ever goes to the window
ALEX last looked at, while it is still in front, and never to secret, sign-in or payment windows, windows the user
listed in off_limits.json, or ALEX's own screens (so it cannot press its own Allow buttons). Off unless the user
allowed it in `alex setup` (consent_desktop). Locked file: ALEX cannot change it.
"""
import base64
import contextlib
import ctypes
import ctypes.util
import glob
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import time

from .. import paths
from ..face import launch
from . import rails, window

LOOK_MAX = 1280
ALLOWED = r"calculator|gedit|text.?editor|libreoffice|soffice|\beog\b|evince|totem|rhythmbox|\bvlc\b|clocks"
BLOCKED = (
    ("a file that holds secrets", r"\.env\b"),
    ("a terminal or code editor (use session_send or your own tools)",
     r"terminal|konsole|\bxterm\b|tilix|kitty|alacritty|terminator|^code$|^code -|visual studio code|cursor|jetbrains"),
    ("mail or chat", r"outlook|teams|gmail|thunderbird|evolution|slack|whatsapp|telegram"),
    ("a VPN or security tool",
     r"vpn|forti|globalprotect|anyconnect|cisco|zscaler|crowdstrike|defender|intune|company portal"),
    ("a password or system window",
     r"authentication required|password|keyring|bitwarden|1password|keepass|gnome-control-center|^settings$|"
     r"software (updater|center)|software & updates"),
    ("a sign-in or payment page", r"sign[ -]?in|log[ -]?in|\bbank|paypal|razorpay|payment|checkout"),
    ("ALEX's own screen", r"a\.l\.e\.x|\balex\b|troupe|127\.0\.0\.1|localhost:7377"),
)
KEYSYMS = {"enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "esc": 0xFF1B, "escape": 0xFF1B, "backspace": 0xFF08,
           "delete": 0xFFFF, "space": 0x20, "up": 0xFF52, "down": 0xFF54, "left": 0xFF51, "right": 0xFF53,
           "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
           **{f"f{n}": 0xFFBD + n for n in range(1, 13)}}
MODS = {"ctrl": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9}
BUTTONS = {"left": 1, "middle": 2, "right": 3}

_seen = {}          # the window ALEX last looked at: {"id", "x", "y", "scale"}


class Refused(Exception):
    pass


def blocked(title, cls=""):
    """Why ALEX may not touch a window with this title and class, or None."""
    text = f"{title or ''} {cls or ''}".lower()
    if any(w.lower() in text for w in rails.limits("windows") + rails.limits("hosts")) or \
            any(os.path.basename(os.path.normpath(f)).lower() in text for f in rails.limits("folders")):
        return "on your off-limits list"
    for why, pattern in BLOCKED:
        for text in (title, cls):
            if re.search(pattern, str(text or "").strip(), re.I):
                return why
    return None


def refusal(title, app):
    """Why this window may not be looked at or used, or None."""
    why = blocked(title, app)
    if why:
        return why
    if not re.search(ALLOWED, str(app or ""), re.I):
        return "not on the list of apps ALEX may use (browsers are off)"
    return None


def check_combo(combo):
    """(modifier keysyms, key keysym); refuses shortcuts that open a terminal, a run box or the system."""
    parts = [p for p in str(combo or "").lower().replace(" ", "").split("+") if p]
    if not parts:
        raise Refused("no key given")
    *mods, key = parts
    if any(m not in MODS for m in mods) or key in ("super", "meta", "win"):
        raise Refused(f"'{combo}' is not allowed (only ctrl, shift, alt with one key)")
    if ("ctrl" in mods and "alt" in mods) or ("alt" in mods and key in ("f2", "tab")):
        raise Refused(f"'{combo}' leaves the current window, which is not allowed")
    sym = KEYSYMS.get(key) or (ord(key) if len(key) == 1 else None)
    if not sym:
        raise Refused(f"unknown key '{key}'")
    return [MODS[m] for m in mods], sym


def _enabled():
    from . import settings
    if not settings.consented(None, "desktop"):
        raise Refused(settings.off_reason("desktop"))
    if not sys.platform.startswith("linux"):
        raise Refused("desktop control works only on Linux with X11 so far")


def _locked():
    try:
        out = subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.ScreenSaver", "--object-path",
                              "/org/gnome/ScreenSaver", "--method", "org.gnome.ScreenSaver.GetActive"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                                 env=launch.desktop_environment())
        return "true" in out.stdout
    except (OSError, subprocess.SubprocessError):
        return False


@contextlib.contextmanager
def _display():
    env = launch.desktop_environment()
    if env.get("XAUTHORITY"):
        os.environ.setdefault("XAUTHORITY", env["XAUTHORITY"])
    x = window._x11()
    dpy = x.XOpenDisplay(env.get("DISPLAY", "").encode()) if x and env.get("DISPLAY") else None
    if not dpy:
        raise Refused("no X11 display")
    try:
        yield x, dpy
    finally:
        x.XCloseDisplay(dpy)


def _value(x, dpy, win, name, kind):
    data, _fmt, n = window._prop(x, dpy, win, x.XInternAtom(dpy, name.encode(), 0), kind)
    if not data:
        return b"", 0
    raw = ctypes.string_at(data, n * (ctypes.sizeof(ctypes.c_ulong) if kind in (6, 33) else 1))
    x.XFree(data)
    return raw, n


def _longs(x, dpy, win, name, kind):
    raw, n = _value(x, dpy, win, name, kind)
    size = ctypes.sizeof(ctypes.c_ulong)
    return [int.from_bytes(raw[i * size:(i + 1) * size], "little") for i in range(n)]


def _info(x, dpy, win):
    utf8 = x.XInternAtom(dpy, b"UTF8_STRING", 0)
    title = _value(x, dpy, win, "_NET_WM_NAME", utf8)[0].decode("utf-8", "replace")
    cls = _value(x, dpy, win, "WM_CLASS", 31)[0].decode("utf-8", "replace").strip("\0").split("\0")[-1]
    root_ret, ignore = ctypes.c_ulong(), ctypes.c_int()
    w, h, border, depth = (ctypes.c_uint() for _ in range(4))
    x.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + [ctypes.c_void_p] * 7
    x.XGetGeometry(dpy, win, ctypes.byref(root_ret), ctypes.byref(ignore), ctypes.byref(ignore), ctypes.byref(w),
                   ctypes.byref(h), ctypes.byref(border), ctypes.byref(depth))
    left, top, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
    x.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    x.XTranslateCoordinates(dpy, win, x.XDefaultRootWindow(dpy), 0, 0, ctypes.byref(left), ctypes.byref(top),
                            ctypes.byref(child))
    # GTK apps draw an invisible shadow border inside their window; leave it out of the picture and the clicks.
    sl, sr, st, sb = (_longs(x, dpy, win, "_GTK_FRAME_EXTENTS", 6) + [0, 0, 0, 0])[:4]
    return {"id": win, "title": title, "app": cls, "x": left.value + sl, "y": top.value + st,
            "w": w.value - sl - sr, "h": h.value - st - sb, "inset": (sl, st)}


def _windows(x, dpy):
    root = x.XDefaultRootWindow(dpy)
    active = (_longs(x, dpy, root, "_NET_ACTIVE_WINDOW", 33) or [0])[0]
    rows = [_info(x, dpy, w) for w in _longs(x, dpy, root, "_NET_CLIENT_LIST", 33)]
    for row in rows:
        row["active"] = row["id"] == active
    return rows


def _log(what):
    try:
        with open(os.path.join(paths.alex_dir(), "actions.log"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "who": "alex-desktop",
                                 "action": what}) + "\n")
    except OSError:
        pass


def windows():
    _enabled()
    with _display() as (x, dpy):
        return [{"title": "(hidden)" if refusal(r["title"], r["app"]) else r["title"], "app": r["app"],
                 "active": r["active"], "usable": not refusal(r["title"], r["app"])} for r in _windows(x, dpy)]


def focus(title):
    _enabled()
    want = str(title or "").lower().strip()
    with _display() as (x, dpy):
        hits = [r for r in _windows(x, dpy) if want and (want in r["title"].lower() or want in r["app"].lower())]
        if not hits:
            raise Refused(f"no window matches '{title}'")
        target = hits[-1]
        why = refusal(target["title"], target["app"])
        if why:
            raise Refused(f"that is {why}")
        ev = window._XEvent()
        ev.xclient.type, ev.xclient.send_event, ev.xclient.window = 33, 1, target["id"]
        ev.xclient.message_type = x.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0)
        ev.xclient.format = 32
        ev.xclient.l[0] = 2
        x.XMapRaised(dpy, target["id"])
        x.XSendEvent(dpy, x.XDefaultRootWindow(dpy), 0, (1 << 20) | (1 << 19), ctypes.byref(ev))
        x.XFlush(dpy)
    _log(f"focus {target['title'][:80]}")
    time.sleep(0.4)
    return target["title"]


def _front(x, dpy):
    row = next((r for r in _windows(x, dpy) if r["active"]), None)
    if not row:
        raise Refused("no window is in front")
    why = refusal(row["title"], row["app"])
    if why:
        raise Refused(f"the window in front is {why}")
    return row


def look():
    """A picture of the window in front. Click positions are given in this picture's pixels."""
    _enabled()
    if _locked():
        raise Refused("the screen is locked")
    with _display() as (x, dpy):
        row = _front(x, dpy)
    # Only this window's own pixels: never the screen, so nothing behind or above it (mail, chat, popups) is seen.
    crop = f"{row['w']}x{row['h']}+{row['inset'][0]}+{row['inset'][1]}"
    done = subprocess.run(["import", "-silent", "-window", hex(row["id"]), "-crop", crop, "+repage", "-resize",
                           f"{LOOK_MAX}x{LOOK_MAX}>", "png:-"], capture_output=True, timeout=20,
                          env=launch.desktop_environment())
    if done.returncode or len(done.stdout) < 24:
        raise Refused("could not take the picture")
    width, height = struct.unpack(">II", done.stdout[16:24])
    _seen.update(id=row["id"], x=row["x"], y=row["y"], w=width, h=height, scale=row["w"] / width)
    _log(f"look {row['title'][:80]}")
    return {"_image": base64.b64encode(done.stdout).decode(), "title": row["title"], "width": width, "height": height}


@contextlib.contextmanager
def _input(what):
    """The display and XTest, only while the window ALEX looked at is still in front."""
    _enabled()
    if _locked():
        raise Refused("the screen is locked")
    lib = ctypes.util.find_library("Xtst")
    if not lib:
        raise Refused("libXtst is missing")
    xtst = ctypes.CDLL(lib)
    xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
    with _display() as (x, dpy):
        if _front(x, dpy)["id"] != _seen.get("id"):
            raise Refused("the window in front changed; look at the screen again first")
        yield x, dpy, xtst
        x.XFlush(dpy)
    _log(what)


def click(px, py, button="left", double=False):
    if button not in BUTTONS:
        raise Refused("button is left, middle or right")
    with _input(f"click {button} {int(px)},{int(py)}") as (x, dpy, xtst):
        px, py = int(px), int(py)
        if not (0 <= px < _seen["w"] and 0 <= py < _seen["h"]):
            raise Refused("that point is outside the window")
        xtst.XTestFakeMotionEvent(dpy, -1, _seen["x"] + round(px * _seen["scale"]),
                                  _seen["y"] + round(py * _seen["scale"]), 0)
        for _ in range(2 if double else 1):
            xtst.XTestFakeButtonEvent(dpy, BUTTONS[button], 1, 0)
            xtst.XTestFakeButtonEvent(dpy, BUTTONS[button], 0, 0)


def scroll(steps):
    steps = max(-20, min(int(steps), 20))
    with _input(f"scroll {steps}") as (x, dpy, xtst):
        xtst.XTestFakeMotionEvent(dpy, -1, _seen["x"] + round(_seen["w"] * _seen["scale"] / 2),
                                  _seen["y"] + round(_seen["h"] * _seen["scale"] / 2), 0)
        for _ in range(abs(steps)):
            button = 5 if steps > 0 else 4
            xtst.XTestFakeButtonEvent(dpy, button, 1, 0)
            xtst.XTestFakeButtonEvent(dpy, button, 0, 0)


def _tap(x, dpy, xtst, sym, mods=()):
    x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x.XKeysymToKeycode.restype = ctypes.c_ubyte
    x.XkbKeycodeToKeysym.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int, ctypes.c_int]
    x.XkbKeycodeToKeysym.restype = ctypes.c_ulong
    code = x.XKeysymToKeycode(dpy, sym)
    if not code:
        raise Refused(f"this keyboard cannot type {chr(sym & 0xFFFF)!r}")
    held = [x.XKeysymToKeycode(dpy, m) for m in mods]
    if x.XkbKeycodeToKeysym(dpy, code, 0, 0) != sym and x.XkbKeycodeToKeysym(dpy, code, 0, 1) == sym \
            and MODS["shift"] not in mods:
        held.append(x.XKeysymToKeycode(dpy, MODS["shift"]))
    for k in held:
        xtst.XTestFakeKeyEvent(dpy, k, 1, 0)
    xtst.XTestFakeKeyEvent(dpy, code, 1, 0)
    xtst.XTestFakeKeyEvent(dpy, code, 0, 0)
    for k in reversed(held):
        xtst.XTestFakeKeyEvent(dpy, k, 0, 0)


def type_text(text):
    text = str(text or "")
    if not text or len(text) > 4000:
        raise Refused("give 1 to 4000 characters")
    with _input(f"type {len(text)} characters") as (x, dpy, xtst):
        for ch in text:
            sym = KEYSYMS["enter"] if ch == "\n" else KEYSYMS["tab"] if ch == "\t" else ord(ch)
            _tap(x, dpy, xtst, sym if sym < 0x100 or sym >= 0xFF00 else 0x01000000 + sym)
            x.XFlush(dpy)
            time.sleep(0.008)


def press(combo):
    mods, sym = check_combo(combo)
    with _input(f"press {combo}") as (x, dpy, xtst):
        _tap(x, dpy, xtst, sym, mods)


def _desktop_entries():
    for folder in ("~/.local/share/applications", "/usr/share/applications", "/var/lib/snapd/desktop/applications"):
        for path in glob.glob(os.path.join(os.path.expanduser(folder), "*.desktop")):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    body = fh.read().split("\n[Desktop Action", 1)[0]
            except OSError:
                continue
            name = re.search(r"^Name=(.+)$", body, re.M)
            command = re.search(r"^Exec=(.+)$", body, re.M)
            if name and not re.search(r"^NoDisplay=true$", body, re.M):
                yield name.group(1).strip(), path, command.group(1) if command else ""


def open_command(target):
    """The command that opens an app name, web address or file, or Refused."""
    target = str(target or "").strip()
    if not target:
        raise Refused("nothing to open")
    if re.match(r"(?i)^https?://", target):
        why = blocked("", target) or blocked(target) or (rails.net_blocked(target) and "off limits")
        if why:
            raise Refused(f"that address is {why}")
        return ["xdg-open", target]
    path = os.path.expanduser(target)
    if os.path.isabs(path) and os.path.exists(path):
        path = os.path.realpath(path)
        if rails.private(path) or rails.off_limits(path) or path.endswith(".desktop") \
                or (os.path.isfile(path) and os.access(path, os.X_OK)):
            raise Refused("that file is off limits, holds secrets, or is a program")
        return ["xdg-open", path]
    want = target.lower()
    entries = list(_desktop_entries())
    hits = [e for e in entries if e[0].lower() == want] or [e for e in entries if want in e[0].lower()]
    if not hits:
        raise Refused(f"no app called '{target}'")
    name, entry, command = hits[0]
    words = shlex.split(command) if command else []
    program = os.path.basename(words[0]) if words else ""
    ident = os.path.basename(entry)[:-8]
    why = blocked(name, program) or blocked(ident) or \
        (None if re.search(ALLOWED, f"{program} {ident}", re.I) else "not on the list of apps ALEX may open")
    if why:
        raise Refused(f"that is {why}")
    return ["gtk-launch", os.path.basename(entry)[:-8]]


def open_app(target):
    _enabled()
    cmd = open_command(target)
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=launch.desktop_environment())
    _log(f"open {str(target)[:120]}")
    time.sleep(1.5)
    return " ".join(cmd[1:])
