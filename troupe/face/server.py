"""The Face server: HTTP + SSE on 127.0.0.1, token on every /api request. Stdlib only.

`python3 -m troupe face serve [--port N] [--no-open] [--no-background]` (launch.py forwards argv incl. "serve").
Construct `FaceServer(...)` in tests; `run(argv)` is the CLI entry. If a connector module cannot be imported its routes
answer 503 and the rest of the server keeps working.
"""
import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import queue
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from troupe import osal, paths
from troupe.face import sessions as sess
from troupe.face.flows import clip, tool_summary, verdict_events
from troupe.face.hub import Hub
from troupe.face.watchers import SeenIds, Watchers

try:
    from troupe.face.approvals import Approvals
except Exception:               # B3 module missing: routes answer 503
    Approvals = None
try:
    from troupe.face.claude_chat import ClaudeChat, find_claude
except Exception:
    ClaudeChat = find_claude = None
try:
    from troupe.face.codex_chat import CodexChat
except Exception:
    CodexChat = None
try:
    from troupe.face.background import Background
except Exception:
    Background = None

HOST = "127.0.0.1"
PORT = 7377
HEARTBEAT = 15
HOOK_WAIT = 600          # seconds a hook long-poll waits for the user's click
MAX_BODY = 25 * 1024 * 1024
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
DEFAULT_SETTINGS = {"claude_bin": "", "codex_bin": "", "watch_roots": [], "repos": [], "theme": "dark",
                    "motion": True, "voice": False, "autostart": False}
LIST_KEYS = ("watch_roots", "repos")
DECISIONS = ("allow", "allow_session", "allow_accept_edits", "deny")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
FALLBACK_PAGE = b"<!doctype html><meta charset=utf-8><title>troupe face</title><p>troupe face is running (web app not installed)."


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


# ---------- token + settings ----------
def token_path():
    return os.path.join(paths.troupe_home(), "face.token")


def ensure_token():
    """Read ~/.troupe/face.token, creating it (mode 0600) when missing."""
    path = token_path()
    try:
        with open(path, encoding="utf-8") as fh:
            tok = fh.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok + "\n")
    os.chmod(path, 0o600)
    return tok


def settings_path():
    return os.path.join(paths.face_dir(), "settings.json")


def load_settings():
    data = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_SETTINGS.items()}
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict):
            data.update(saved)
    except (OSError, ValueError):
        pass
    return data


def merge_settings(current, patch):
    """Accept known keys only, with sane types; list settings must be lists of strings."""
    if not isinstance(patch, dict):
        raise ApiError(400, "settings body must be an object")
    for key, default in DEFAULT_SETTINGS.items():
        if key not in patch:
            continue
        val = patch[key]
        if key in LIST_KEYS:
            if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
                raise ApiError(400, f"{key} must be a list of strings")
        elif isinstance(default, bool):
            val = bool(val)
        else:
            val = str(val)
        current[key] = val
    return current


def save_settings(settings):
    tmp = settings_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)
    osal.replace(tmp, settings_path())


# ---------- hook JSON -> events ----------
class HookMapper:
    """Turns raw Claude Code hook JSON into Face events. Shared tool ids dedupe against the watchers."""

    def __init__(self, seen):
        self.seen = seen
        self.waiting = {}     # session -> notification question id awaiting its answer
        self._n = 0

    def _close_wait(self, sid):
        qid = self.waiting.pop(sid, None)
        if qid:
            return [{"source": "hook", "session": sid, "kind": "answer", "summary": "Back to work",
                     "data": {"id": qid}}]
        return []

    def map(self, data):
        if not isinstance(data, dict):
            return []
        name, sid = str(data.get("hook_event_name") or ""), str(data.get("session_id") or "")
        base = {"source": "hook", "session": sid}
        agent_id, agent_type = data.get("agent_id") or "", data.get("agent_type") or ""
        worker = {"name": agent_type, "type": agent_type, "model": ""} if agent_id and agent_type else None
        ev = []
        if name == "UserPromptSubmit":
            prompt = str(data.get("prompt") or "")
            ev += self._close_wait(sid)
            ev.append(dict(base, kind="order", summary=clip(prompt, 200),
                           data={"prompt": prompt[:2000], "cwd": data.get("cwd") or ""}))
        elif name == "SubagentStart":
            ev.append(dict(base, kind="worker_start", summary=clip(data.get("description") or agent_type, 200),
                           worker=worker or {"name": agent_type, "type": agent_type},
                           data={"agent_id": agent_id, "agent_type": agent_type, "tool_use_id": data.get("tool_use_id") or "",
                                 "description": str(data.get("description") or "")[:500]}))
        elif name == "SubagentStop":
            text = str(data.get("last_assistant_message") or "")
            end = dict(base, kind="worker_end", summary=clip(text, 200) or f"{agent_type or 'worker'} finished",
                       worker=worker or {"name": agent_type, "type": agent_type},
                       data={"agent_id": agent_id, "text": text[:2000], "transcript": data.get("agent_transcript_path") or ""})
            ev.append(end)
            ev += verdict_events({k: v for k, v in end.items() if k != "kind"}, agent_type, text)
        elif name in ("PreToolUse", "PostToolUseFailure"):
            tool, tinput, tid = str(data.get("tool_name") or ""), data.get("tool_input") or {}, str(data.get("tool_use_id") or "")
            if name == "PreToolUse":
                ev += self._close_wait(sid)
                if tid and not self.seen.add("tool:" + tid):
                    return ev
                summary, kind = tool_summary(tool, tinput), "tool"
            else:
                summary, kind = f"{tool} failed", "activity"
            e = dict(base, kind=kind, summary=summary, data={"tool": tool, "tool_use_id": tid, "agent_id": agent_id,
                                                              "failed": name == "PostToolUseFailure"})
            if worker:
                e["worker"] = worker
            ev.append(e)
        elif name == "Notification":
            self._n += 1
            qid = f"n{self._n}-{int(time.time())}"
            self.waiting[sid] = qid
            msg = str(data.get("message") or "Claude is waiting for you")
            ev.append(dict(base, kind="question", summary=clip(msg, 200),
                           data={"id": qid, "notification": True, "text": msg[:500]}))
        elif name == "Stop":
            ev += self._close_wait(sid)
            text = str(data.get("last_assistant_message") or "")
            ev.append(dict(base, kind="turn_end", summary=clip(text, 200) or "Reply finished", data={"text": text[:2000]}))
        elif name in ("SessionStart", "SessionEnd"):
            ev.append(dict(base, kind="session_update", summary=name,
                           data={"cwd": data.get("cwd") or "", "ended": name == "SessionEnd"}))
        return [e for e in ev if e.get("session")]


# ---------- files for the @ picker ----------
def list_files(cwd, q, limit=50):
    if not cwd or not os.path.isdir(cwd):
        raise ApiError(400, "cwd must be an existing directory")
    names = []
    try:
        out = subprocess.run(["git", "-C", cwd, "ls-files", "-co", "--exclude-standard"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=10)
        if out.returncode == 0:
            names = out.stdout.splitlines()[:200000]
    except (OSError, subprocess.SubprocessError):
        pass
    if not names:
        for base, dirs, files in os.walk(cwd):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            rel = os.path.relpath(base, cwd)
            if rel.count(os.sep) > 6:
                dirs[:] = []
            names += [os.path.normpath(os.path.join(rel, f)) for f in files]
            if len(names) > 20000:
                break
    q = (q or "").strip().lower()
    if not q:
        return sorted(names, key=lambda n: (n.count("/"), n))[:limit]
    scored = []
    for n in names:
        low = n.lower()
        base = os.path.basename(low)
        if q in base:
            score = (0, base.find(q), len(n))
        elif q in low:
            score = (1, low.find(q), len(n))
        else:
            i, ok = -1, True
            for ch in q:
                i = low.find(ch, i + 1)
                if i < 0:
                    ok = False
                    break
            if not ok:
                continue
            score = (2, i, len(n))
        scored.append((score, n))
    scored.sort()
    return [n for _, n in scored[:limit]]


def iso_ts(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


# Tools pre-approved in chats ALEX starts. Empty by default: every Bash/Edit call raises an Allow card on the Desk.
# Setting `agent_bash_without_tap` true (a guarded setting) adds Bash; commit/push stay guarded by your own hooks.
ALEX_ALWAYS_ALLOWED = []


def _consent_off(what):
    """None when the user allowed `what` in `alex setup`; else {ok: False, off: ...} (the standard off answer)."""
    try:
        from troupe.alex import settings as alex_settings
        reason = alex_settings.off_reason(what)
    except Exception:
        reason = f"{what} is off - enable with `alex setup`"
    return {"ok": False, "off": reason, "error": reason} if reason else None


def alex_tools(extra=None):
    out = list(ALEX_ALWAYS_ALLOWED)
    try:
        from troupe.alex import settings as alex_settings
        if alex_settings.load().get("agent_bash_without_tap") is True and "Bash" not in out:
            out.append("Bash")
    except Exception:
        pass
    for t in extra or []:
        if t not in out:
            out.append(t)
    return out


def _checkpoint():
    """Keep a copy of ALEX's code before work that may change it."""
    try:
        from troupe.alex import reboot
        reboot.checkpoint()
    except Exception as exc:
        print(f"alex: could not keep a copy of the code: {exc}", file=sys.stderr)


def _off_limits(folder):
    from troupe.alex import rails
    return bool(folder) and rails.off_limits(os.path.realpath(folder))


def _python_code():
    try:
        from troupe.alex import reboot
        return reboot.python_code()
    except Exception:
        return None


def _remember_line(who, text):
    try:
        from troupe.alex import continuity
        continuity.add_line(who, text)
    except OSError:
        pass


def chat_cwd(face, value):
    """Resolve a folder entered in Face, including the ~/ paths shown in its UI."""
    if value is not None and not isinstance(value, str):
        raise ApiError(400, "Folder must be a path")
    value = (value or "").strip()
    if not value:
        for path in face._repos():
            if isinstance(path, str) and os.path.isdir(os.path.abspath(os.path.expanduser(path))):
                value = path
                break
        if not value:
            value = os.getcwd()
    cwd = os.path.abspath(os.path.expanduser(value))
    if not os.path.isdir(cwd):
        raise ApiError(400, f"Folder not found: {value}. Enter its full path or a ~/ path")
    return cwd


# ---------- A.L.E.X voice session helpers ----------
JOB_TIMEOUT_S = 3600           # a heavy job that runs over an hour is stopped and reported as failed
CONFIRM_S = 20                 # a held "I think you want me to..." lapses after 20 s
ALEX_IDLE_S = 10 * 60          # a wake-up session ends after 10 quiet minutes (or "Alex, sleep", or a new day)
HOME_STALE_S = HEARTBEAT * 2 + 5
PAGE_TIMEOUT = 8
PAGE_CHARS = 1200
FALLBACK_LINE = "I can't do that yet. Say 'news', 'weather' or 'open my desk'."
SPOKEN_ORD = ("One", "Two", "Three", "Four", "Five")


def _alex_day():
    """Same day rule as the greetings: a day starts at 5 am."""
    import datetime
    return (datetime.datetime.now() - datetime.timedelta(hours=5)).date().isoformat()


def _html_text(raw):
    """Readable text from an HTML page: drop scripts/styles/markup, unescape, collapse whitespace."""
    import html as htmllib
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head|nav|footer|header|form)\b.*?</\1\s*>", " ", raw)
    raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return " ".join(htmllib.unescape(raw).split())


def page_text(url, timeout=PAGE_TIMEOUT, limit=PAGE_CHARS):
    """First ~1200 readable characters of a story page ("" when it cannot be fetched)."""
    import urllib.request
    if not re.match(r"(?i)https?://", str(url or "")):
        return ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) troupe-alex"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read(800 * 1024)
        charset = (re.search(r"charset=([\w-]+)", ctype) or [None, "utf-8"])[1]
        try:
            body = raw.decode(charset, "replace")
        except LookupError:
            body = raw.decode("utf-8", "replace")
    except Exception:
        return ""
    text = _html_text(body) if "<" in body[:2000] else " ".join(body.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = cut.rfind(". ")
    return cut[:end + 1] if end > limit // 2 else cut + "…"


# ---------- the server object ----------
class FaceServer:
    SPEAK_NEEDS_HOME = True        # ALEX speaks only while its window is open, or after a "Hey Alex" order
    ORDER_SPEAK_S = 900            # how long a "Hey Alex" order may be answered aloud with the window closed
    def __init__(self, port=PORT, host=HOST, watch=True, background=True, backfill=True):
        self.settings = load_settings()
        self.token = ensure_token()
        self.hub = Hub()
        self.seen = SeenIds()
        self.mapper = HookMapper(self.seen)
        self.approvals = Approvals(self.hub) if Approvals else None
        self.managers = {}
        for ai, cls in (("claude", ClaudeChat), ("codex", CodexChat)):
            if cls is None:
                continue
            try:
                self.managers[ai] = cls(self.hub, self.settings)
            except Exception:
                pass
        self.chat_owner = {}
        self.names_path = os.path.join(paths.face_dir(), "session_names.json")
        self.index = sess.SessionIndex(lambda: self.settings, self._names, hub=self.hub, codex=self.managers.get("codex"))
        self.watchers = Watchers(self.hub, lambda: self.settings, backfill=backfill, seen=self.seen,
                                 repos_fn=self._repos) if watch else None
        self.background = None
        self._tracker_timer_on = bool(background)
        self._trk_mu = threading.Lock()
        try:                       # checks that were running when Face stopped are not running now
            from troupe.face import trackers as _trk
            _trk.clear_stale(0)
        except Exception:
            pass
        if background:
            threading.Thread(target=self._tracker_loop, daemon=True).start()
        if background and Background and find_claude and find_claude(self.settings):
            self.background = Background(self.hub, self.settings)
        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self.httpd.face = self
        self.port = self.httpd.server_address[1]
        self.host = host
        self._thread = None
        self._cwd_cache = (0.0, [])
        self.widgets = {}                # latest widget_update data per widget (A.L.E.X Home)
        self.widget_at = {}              # widget -> server time of its last update (ALEX answers "is it fresh?")
        self._load_widgets()
        self.notifications = []
        self._open_runs = set()
        self.home_clients = {}           # Home page SSE client id -> last seen (one window, never a second)
        self.alex_session = {"state": "asleep", "since": 0.0, "last": 0.0, "day": ""}
        self.nav_clients = {}          # ALEX window screens (Home, Desk, ...): id -> (screen, last seen)
        self.order_at = 0.0
        self._voice_lock, self._voice_wait, self._voice_worker = threading.Lock(), [], False
        self.screen = ""               # the screen behind ALEX's controller
        self.home_gone = set()         # Home pages that said goodbye; a late write must not revive them
        self.pending_confirm = None
        self.current_reply = ""
        self.hushed_at = 0.0             # "stop" / Home closed: speech from work started before this stays silent
        self.recent_spoken = []          # (time, text) ALEX said: the echo guard drops the mic hearing these
        self.reply_started = 0.0
        self.jobs, self.held_jobs, self._jobs_mu = {}, {}, threading.Lock()
        self.job_runner = None          # tests inject a fake; default runs `claude -p`
        self._session_lock = threading.Lock()
        self.live_seen = 0.0            # last time a Live page polled (one window is enough)
        self.recover_jobs()

    # ----- helpers used by routes -----
    def _names(self):
        try:
            with open(self.names_path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _repos(self):
        now = time.time()
        if now - self._cwd_cache[0] > 20:
            try:
                cwds = self.index.recent_cwds()
            except Exception:
                cwds = []
            self._cwd_cache = (now, cwds)
        return list(self.settings.get("repos") or []) + self._cwd_cache[1]

    def manager(self, ai):
        mgr = self.managers.get(ai)
        if mgr is None:
            raise ApiError(503, f"{ai} connector is not available")
        return mgr

    def manager_for_chat(self, chat_id):
        ai = self.chat_owner.get(chat_id)
        if ai:
            return self.manager(ai)
        for name, mgr in self.managers.items():
            if chat_id in getattr(mgr, "chats", {}):
                return mgr
        raise ApiError(404, f"unknown chat {chat_id}")

    def _widgets_path(self):
        return os.path.join(paths.troupe_home(), "alex", "widgets.json")

    def _load_widgets(self):
        """Widget data survives a Face restart, with its real update time, so ALEX can judge freshness."""
        try:
            with open(self._widgets_path(), encoding="utf-8") as fh:
                saved = json.load(fh)
            self.widgets.update(saved.get("widgets") or {})
            self.widget_at.update({k: float(v) for k, v in (saved.get("at") or {}).items()})
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save_widgets(self):
        try:
            path = self._widgets_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"widgets": {k: v for k, v in self.widgets.items() if k != "notifications"},
                           "at": self.widget_at}, fh, default=str)
            osal.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            pass

    def alex_event(self, kind, data, summary="", persist=True):
        """Emit an A.L.E.X event into the hub; widget_update / notification are also remembered for /api/alex/widgets."""
        data = data if isinstance(data, dict) else {}
        if kind == "widget_update" and data.get("widget"):
            self.widgets[str(data["widget"])] = data.get("data")
            self.widget_at[str(data["widget"])] = time.time()
            self._save_widgets()
        elif kind == "notification":
            self.notifications = (self.notifications + [data])[-50:]
            self.widget_at["notifications"] = time.time()
            self.widgets["notifications"] = self.notifications
        return self.hub.emit({"source": "alex", "kind": kind, "summary": summary or kind, "data": data}, persist=persist)

    def open_up(self, run_id):
        """One pass of public widgets for this explicit opening, never a timer."""
        if run_id in self._open_runs:
            return False
        self._open_runs.add(run_id)
        t0 = time.time()
        def work():
            from troupe.alex import settings as alex_settings, voice
            from troupe.alex.workers.scheduler import Scheduler
            cfg = alex_settings.load()
            # No spoken run-down on start-up. One short hello; the widgets fill in silently.
            who = alex_settings.address(cfg)
            hello = f"Hi{' ' + who if who else ''}, I'm ready. What can I do?"
            self.alex_event("greeting", {"text": hello}, hello)
            self.speak(hello, since=t0, wait_home=8.0)
            results = {}
            def post(widget, data):
                results[widget] = data
                self.alex_event("widget_update", {"widget": widget, "data": data}, widget + " ready")
            Scheduler(post=post, settings_fn=lambda: cfg).run_once(run_id)
            weather = results.get("weather") or {}
            now = weather.get("now") or {}
            pending = sum(1 for s in self.hub.sessions() if s.get("state") == "waiting")
            points = [] if alex_settings.is_on("mail") else ["Mail is off."]
            if weather.get("place"):
                points.append("Weather: " + weather["place"] + ", " + str(now.get("temp")) + "°C, " + now.get("text", ""))
            news = (results.get("news") or {}).get("items") or []
            if news:
                points.append("Top dev news: " + str(news[0].get("title", "")))
            points.append(str(pending) + " agent sessions waiting on you")
            self.alex_event("widget_update", {"widget": "briefing", "data": {
                "text": "Your ALEX home is ready.", "points": points, "at": time.time()}}, "Briefing ready")
            line = voice.greeting("open_up", {"name": alex_settings.address(cfg), "temp": now.get("temp"),
                                               "sky": now.get("text"), "agents": pending})
            # The longer greeting line is no longer spoken; the Briefing widget shows the points.
        threading.Thread(target=work, daemon=True).start()
        return True

    def refresh_widget(self, widget):
        from troupe.alex import settings as alex_settings
        cfg = dict(alex_settings.load(), _force=True)
        if widget not in ("weather", "news") or not cfg.get(widget + "_enabled"):
            return False
        def work():
            from troupe.alex.workers.scheduler import Scheduler
            Scheduler(post=lambda name, data: self.alex_event(
                "widget_update", {"widget": name, "data": data}, name + " refreshed"),
                settings_fn=lambda: cfg).run_worker(widget, cfg)
        threading.Thread(target=work, daemon=True).start()
        return True

    # ----- A.L.E.X wake-up session: asleep -> awake (one briefing) -> asleep -----
    def home_seen(self, client_id, gone=False):
        if not gone and client_id in self.home_gone:
            return
        if gone:
            if self.home_clients.pop(client_id, None) is not None and not self.home_open()["open"]:
                # A reload reconnects within a second or two; only a real close stops ALEX.
                threading.Timer(2.5, self._home_closed_check).start()
        else:
            self.home_clients[client_id] = time.time()

    def nav_seen(self, client_id, screen, gone=False):
        if gone:
            if self.nav_clients.pop(client_id, None) is not None and not self.ui_open():
                threading.Timer(2.5, self._home_closed_check).start()
            return
        self.nav_clients[client_id] = (screen, time.time())

    def nav_arrived(self, client_id, screen):
        """A new screen loaded in ALEX's one window: Home is no longer showing unless this is Home."""
        if screen != "home":
            self.home_clients.clear()     # the old Home stream is only noticed dead at its next heartbeat
        self.nav_seen(client_id, screen)

    def ui_open(self):
        """True while any screen of ALEX's window is up."""
        now = time.time()
        return self.home_open()["open"] or any(now - t <= HOME_STALE_S for _, t in list(self.nav_clients.values()))

    def order_open(self):
        return time.time() - self.order_at < self.ORDER_SPEAK_S

    def goto(self, screen):
        """Show one of ALEX's screens, from any screen or with the window closed."""
        threading.Thread(target=self._goto, args=(screen,), daemon=True).start()

    def _goto(self, screen):
        from troupe.alex import nav
        was_open = self.ui_open()
        try:
            if nav.show_window(was_open) == "opened":
                was_open = False
                self.nav_clients.clear()
                self.home_clients.clear()
        except Exception as exc:
            print(f"face: could not show the ALEX window: {exc}", file=sys.stderr)
        deadline = time.time() + 10.0
        while not was_open and not self.ui_open() and time.time() < deadline:
            time.sleep(0.3)
        self.alex_event("ui_command", {"action": "goto", "target": screen, "args": {}}, "goto " + screen,
                        persist=False)

    def _home_closed_check(self):
        if self.ui_open():                # moved to another screen, not closed
            return
        self.order_at = 0.0
        self.screen = ""
        self.hush()
        with self._session_lock:
            self.alex_session["state"] = "asleep"
        self.alex_event("alex_state", {"state": "idle", "text": "Home closed"}, "ALEX stopped: Home closed")

    def hush(self):
        """Stop speech now and keep anything already in flight (briefing, a late brain reply) silent."""
        from troupe.alex import voice
        self.hushed_at = time.time()
        with self._voice_lock:
            self._voice_wait.clear()
        self.current_reply = ""
        voice.stop()
        self.alex_event("speak_stop", {}, "ALEX stop", persist=False)

    def speak(self, text, since=None, wait_home=0.0):
        """Speak while ALEX is on screen or answering a spoken order, never for work older than the last stop, and
        only when the user allowed voice output in `alex setup` (otherwise the text stays on screen)."""
        from troupe.alex import voice
        if _consent_off("voice"):
            return False
        deadline = time.time() + wait_home
        while self.SPEAK_NEEDS_HOME and not (self.ui_open() or self.order_open()):
            if time.time() >= deadline:
                return False
            time.sleep(0.25)
        if since is not None and self._stopped_since(since):
            return False
        self.touch_session()              # the two quiet minutes start after ALEX stops talking
        self.recent_spoken.append((time.time(), str(text)))
        del self.recent_spoken[:-6]
        if self.home_open()["open"] and alex_voice_in_home():
            # Home plays the voice itself (Chrome echo cancellation removes it from the mic; Stop is instant).
            sid = secrets.token_hex(6)
            try:
                chunks = voice.split_for_speech(text)
            except Exception:
                chunks = [text]
            self.alex_event("speak", {"id": sid, "text": text, "chunks": chunks}, "ALEX speaking", persist=False)
            return True
        return self._speak_here(text)

    def _speak_here(self, text):
        """The laptop's own voice. A new line waits its turn: it never cuts the one being said."""
        from troupe.alex import voice
        with self._voice_lock:
            if not self._voice_wait and not voice.playback_active():
                return voice.speak(text)
            self._voice_wait.append((time.time(), text))
            del self._voice_wait[:-5]          # a long backlog drops the oldest, never the latest
            if not self._voice_worker:
                self._voice_worker = True
                threading.Thread(target=self._voice_next, daemon=True).start()
        return True

    def _voice_next(self):
        from troupe.alex import voice
        while True:
            time.sleep(0.2)
            with self._voice_lock:
                if not self._voice_wait:
                    self._voice_worker = False
                    return
                if not voice.playback_active():
                    queued, text = self._voice_wait.pop(0)
                    if queued >= self.hushed_at:
                        voice.speak(text)

    def is_echo(self, text, window=15.0):
        """True when `text` is mostly ALEX's own recent words (the mic heard the speaker)."""
        words = set(re.findall(r"[a-z0-9']+", str(text).lower()))
        if len(words) < 2:
            return False
        now = time.time()
        for at, said in self.recent_spoken:
            if now - at <= window:
                mine = set(re.findall(r"[a-z0-9']+", said.lower()))
                if mine and len(words & mine) / len(words) >= 0.6:
                    return True
        return False

    def home_open(self):
        now = time.time()
        live = [t for t in self.home_clients.values() if now - t <= HOME_STALE_S]
        return {"open": bool(live), "clients": len(live), "last_seen": max(live) if live else None,
                "awake": self.session_awake()}

    def session_awake(self):
        s = self.alex_session
        if s["state"] == "awake" and (time.time() - s["last"] > ALEX_IDLE_S or s["day"] != _alex_day()):
            s["state"] = "asleep"
        return s["state"] == "awake"

    def touch_session(self):
        if self.session_awake():
            self.alex_session["last"] = time.time()

    def wake(self, run_id):
        """First wake of a session briefs once (open_up); later wakes only take attention."""
        with self._session_lock:
            if self.session_awake():
                self.alex_session["last"] = time.time()
                first = False
            else:
                now = time.time()
                self.alex_session.update(state="awake", since=now, last=now, day=_alex_day())
                first = True
        self.warm_brain()
        threading.Thread(target=lambda: self.tracker_run(reason="wake"), daemon=True).start()  # overdue checks run now
        if first:
            return {"state": "awake", "briefing": self.open_up(run_id), "focused": False}
        self.alex_event("alex_state", {"state": "listening", "text": "Listening…"}, "ALEX listening")
        self.alex_event("ui_command", {"action": "focus", "target": "alex", "args": {}}, "focus alex")
        from troupe.alex import settings as alex_settings
        who = alex_settings.address()
        threading.Thread(target=lambda: self.speak(f"Yes, {who}?" if who else "Yes?", wait_home=4.0), daemon=True).start()
        return {"state": "awake", "briefing": False, "focused": True}

    def rouse(self):
        """Mark ALEX awake without a greeting: the wake phrase came together with the task."""
        with self._session_lock:
            now = time.time()
            if not self.session_awake():
                self.alex_session.update(state="awake", since=now, day=_alex_day())
            self.alex_session["last"] = now
        self.warm_brain()

    def warm_brain(self):
        """Start the brain (and its Claude child) on wake/open-up so the first question is not slow."""
        def work():
            try:
                from troupe.alex import brain
                brain.ensure_running()
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def sleep(self):
        self.hush()
        self.alex_session["state"] = "asleep"
        line = "Going to sleep. Say Alex, wake up, when you need me."
        self.alex_event("narration", {"text": line, "title": "Sleeping", "at": time.time()}, "ALEX sleeping")
        self.alex_event("alex_state", {"state": "idle", "text": "Sleeping"}, "ALEX sleeping")
        self.speak("Going to sleep.")
        return line

    def begin_reply(self, rid, text):
        """A line was heard: tell Home at once (stage heard), before anything is routed."""
        self.current_reply = rid
        self.reply_started = time.time()
        self.alex_event("reply", {"id": rid, "stage": "heard", "text": text}, "heard", persist=False)

    def reply_event(self, stage, text="", **extra):
        self.alex_event("reply", dict(extra, id=self.current_reply, stage=stage, text=text), stage, persist=False)

    def narrate(self, text, title="", widget="", index=None, detail="", items=None, reply=True, since=None):
        """Show what ALEX says on Home (narration card + state) and speak it. Text goes out before the voice starts."""
        from troupe.alex import voice
        self.touch_session()
        _remember_line("alex", text)
        if reply and self.current_reply:
            self.reply_event("done", text)
            self.current_reply = ""
        data = {"text": text, "title": title, "widget": widget, "index": index, "at": time.time()}
        if detail:
            data["detail"] = detail
        if items:
            data["items"] = items
        self.alex_event("narration", data, title or "ALEX says")
        if since is not None and self._stopped_since(since):
            return text                  # stopped: keep the text on screen, say nothing
        self.alex_event("alex_state", {"state": "speaking", "text": text[:160]}, "ALEX speaking")
        self.speak(text, since=since)
        return text

    def _stopped_since(self, since):
        """Was "stop" said after this work began? Windows' clock moves in steps of 15 ms, so the same moment counts."""
        return bool(self.hushed_at) and since <= self.hushed_at

    def stop_speaking(self):
        self.hush()
        self.touch_session()
        self.alex_event("narration", {"text": "", "stopped": True, "at": time.time()}, "ALEX stopped")
        self.alex_event("alex_state", {"state": "listening", "text": "Listening…"}, "ALEX listening")
        return "Stopped. I'm listening."

    def fallback_line(self, text=FALLBACK_LINE):
        """Never drop a command silently: say and show one short line."""
        return self.narrate(text, "ALEX")

    def _widget_pass(self, widget, force=False):
        from troupe.alex import settings as alex_settings
        from troupe.alex.workers.scheduler import Scheduler
        cfg = dict(alex_settings.load(), _force=True) if force else alex_settings.load()
        return Scheduler(post=lambda name, data: self.alex_event(
            "widget_update", {"widget": name, "data": data}, name + " ready"),
            settings_fn=lambda: cfg).run_worker(widget, cfg)

    def news_items(self, refresh=False):
        cached = self.widgets.get("news")
        items = cached.get("items") if isinstance(cached, dict) else None
        if refresh or not items:
            data = self._widget_pass("news", force=refresh) or {}
            items = data.get("items") if isinstance(data, dict) else None
            if not items and isinstance(data, dict) and data.get("off"):
                return [], data["off"]
        return list(items or []), ""

    def narrate_news(self, refresh=False):
        items, off = self.news_items(refresh)
        if not items:
            return self.fallback_line(off or "I couldn't get any dev news right now. Try 'refresh the news' in a minute.")
        top = items[:5]
        head = "Fresh dev news. " if refresh else "Top dev news. "
        text = head + " ".join(f"{SPOKEN_ORD[i]}: {str(it.get('title', '')).strip()}." for i, it in enumerate(top))
        return self.narrate(text, "Dev news", "news", 0, items=[
            {"title": it.get("title"), "url": it.get("url")} for it in top])

    def narrate_story(self, index=0, refresh=False):
        items, off = self.news_items(refresh)
        if not items:
            return self.fallback_line(off or "I couldn't get any dev news right now.")
        if index >= len(items):
            return self.fallback_line(f"I only have {len(items)} stories. Say 'the top one in detail'.")
        it = items[index]
        title = str(it.get("title") or "").strip()
        head = f"Number {index + 1}: {title}."
        page = page_text(it.get("url"))
        try:
            from troupe.alex import settings as alex_settings
            brain_on = alex_settings.is_on("brain")
        except Exception:
            brain_on = False
        if brain_on:
            try:
                from troupe.alex import brain
                prompt = ("Summarise this dev news story in 5 short sentences for ALEX to read aloud. "
                          f"Title: {title}. URL: {it.get('url', '')}. Page text: {page or '(page could not be fetched)'}")
                if brain.forward(prompt):
                    return self.narrate(head + " I've asked my brain for a five sentence summary; it follows shortly.",
                                        title, "news", index, detail=page)
            except Exception:
                pass                     # brain unavailable: read the page locally instead
        reading = page or "I couldn't open the page, so that's the headline for now."
        return self.narrate(head + " " + reading, title, "news", index, detail=page)

    def narrate_weather(self):
        w = self.widgets.get("weather")
        if not (isinstance(w, dict) and w.get("now")):
            w = self._widget_pass("weather") or {}
        now = (w or {}).get("now") if isinstance(w, dict) else None
        if not now:
            return self.fallback_line((w or {}).get("off") or (w or {}).get("error") or "I couldn't get the weather right now.")
        text = f"In {w.get('place') or 'your city'} it's {now.get('temp')} degrees and {now.get('text') or 'fair'}."
        hour = time.strftime("%Y-%m-%dT%H:00")
        upcoming = [h for h in (w.get("next") or []) if isinstance(h, dict) and str(h.get("time") or "") > hour][:3] \
            or [h for h in (w.get("next") or []) if isinstance(h, dict)][:3]
        if upcoming:
            text += " Next hours: " + "; ".join(
                f"{str(h.get('time') or '')[11:16]}, {h.get('temp')} degrees, {h.get('text') or ''}".rstrip(", ")
                for h in upcoming) + "."
        return self.narrate(text, "Weather", "weather")

    # ----- heavy jobs: the front desk hands big work to a background heavy worker -----
    def jobs_dir(self):
        return os.path.join(paths.alex_dir(), "jobs")

    def job_event(self, job):
        self.alex_event("job", {k: job[k] for k in ("id", "title", "state", "started", "summary", "finished") if k in job},
                        f"job {job['state']}: {job['title']}", persist=True)

    # ----- trackers: watched purchases/topics, re-checked every interval while ALEX is awake -----
    def _tracker_loop(self):
        while True:
            time.sleep(300)
            try:
                if self.session_awake():
                    self.tracker_run(reason="due")
            except Exception:
                pass

    def trackers_push(self):
        from troupe.face import trackers
        self.alex_event("widget_update", {"widget": "trackers", "data": {"items": trackers.public(), "at": time.time()}},
                        "trackers")

    def tracker_workdir(self):
        path = os.path.join(paths.troupe_home(), "alex", "work")
        os.makedirs(path, exist_ok=True)
        return path

    def tracker_run(self, ref=None, force=False, reason="due"):
        """Start checks: one tracker (ref), all (force), or only the overdue ones. Each is a web-search-only Desk chat."""
        from troupe.face import trackers
        with self._trk_mu:      # wake and the 5-minute loop can fire together: pick + mark running atomically
            return self._tracker_run(trackers, ref, force, reason)

    def _tracker_run(self, trackers, ref, force, reason):
        from troupe.alex import settings as alex_settings
        off = _consent_off("launch_agents")     # every check is a web-search agent session
        if off:
            return off
        trackers.clear_stale()
        items = trackers.load()
        if ref:
            t = trackers.find(items, ref)
            if not t:
                return {"ok": False, "error": f"no tracker matches '{ref}'", "trackers": [x["name"] for x in items]}
            if t.get("running"):
                return {"ok": True, "started": [], "already_running": [t["name"]]}
            todo = [t]
        else:
            todo = [t for t in (items if force else trackers.due(items)) if not t.get("running") and not t.get("paused")]
        if not todo:
            return {"ok": True, "started": [], "reason": reason}
        cfg = alex_settings.load()
        mgr = self.manager("claude")
        started = []
        for t in todo:
            try:
                cid = mgr.start(self.tracker_workdir(), model=t.get("model") or cfg.get("tracker_model") or "haiku",
                                mode="manual", allowed_tools=["WebSearch", "WebFetch", "TodoWrite"],
                                disallowed_tools=["Bash", "PowerShell", "Edit", "Write", "MultiEdit", "NotebookEdit", "Task", "Agent",
                                                  "Read", "Glob", "Grep"],
                                title=f"Tracker: {t['name']}", guard=True)
                self.chat_owner[cid] = "claude"
                mgr.chats[cid]["by_alex"] = True
                trackers.mark_running(t["id"], True, cid)
                mgr.ask(cid, trackers.brief(t), on_reply=lambda reply, tid=t["id"], c=cid: self._tracker_done(tid, c, reply))
                started.append(t["name"])
            except Exception as exc:
                trackers.mark_running(t["id"], False)
                self.alex_event("notification", {"id": "trk-" + t["id"], "source": "alex", "level": "warn",
                                                 "text": f"Tracker {t['name']} could not start: {str(exc)[:120]}", "actions": []})
        self.trackers_push()
        return {"ok": True, "started": started, "reason": reason}

    def _tracker_done(self, tid, cid, reply):
        from troupe.face import trackers
        failed = str(reply or "").startswith(("(the chat stopped", "(could not send"))
        t, run, changed = trackers.record(tid, reply, cid, failed)
        try:
            self.manager("claude").close(cid)      # free the process; the transcript stays on the Desk
        except Exception:
            pass
        self.trackers_push()
        if not t:
            return
        first = len(t.get("runs") or []) == 1
        from troupe.alex import settings as alex_settings
        if failed:
            line = alex_settings.addressed(f"the {t['name']} check failed: {str(reply)[:120]}")
        else:
            line = alex_settings.addressed(f"{t['name']}: {run.get('headline') or 'checked'}. "
                                           f"Advice: {run.get('recommendation') or 'unclear'}" + (" (changed)." if changed else "."))
        self.alex_event("notification", {"id": f"trk-{tid}-{int(time.time())}", "source": "alex",
                                         "level": "warn" if failed or changed else "info", "text": line, "actions": []}, line)
        if (changed or first or failed) and self.session_awake():
            self.narrate(line, f"Tracker · {t['name']}", widget="trackers", reply=False)

    # ----- ALEX changes its own code: a Claude Code chat in the troupe repo with edit rights -----
    def alex_build(self, request, model=None):
        from troupe.alex import settings as alex_settings
        off = _consent_off("self_edit")
        if off:
            return off
        repo = os.path.dirname(paths.PACKAGE_DIR)
        cfg = alex_settings.load()
        guide = (
            f"[ALEX build request from {alex_settings.who(cfg)}. You are changing troupe's OWN code (this repo). How it fits:\n"
            "- Home widgets: troupe/face/web/widgets/<id>.js exporting {id,title,aliases,layout,mount(body,ctx)}; "
            "register in troupe/face/web/home.js (import, DEFS, DEFAULT grid slot). Data reaches a widget through "
            "FaceServer.alex_event('widget_update', {widget, data}) and GET /api/alex/widgets.\n"
            "- Server routes: @route in troupe/face/server.py; ALEX voice tools: troupe/alex/tools_mcp.py TOOL_LIST; "
            "ALEX's standing orders: troupe/alex/ALEX.md. Stores live under paths.troupe_home().\n"
            "- Look for an existing component first and extend it; create one only if missing. Keep the bubblegum "
            "theme (theme.css tokens). Add/adjust tests in tests/ and run `python3 -m unittest discover -s tests` "
            "and `node --check` on changed JS. NEVER run build commands, never commit or push, never touch system "
            "files. End with 2 spoken sentences: what changed and whether Face needs a restart (Python changed) or "
            "only a page reload (JS/CSS changed). ALEX restarts itself with self_restart, which tests the code first.]\n")
        _checkpoint()
        before = _python_code()
        res = self.alex_ask(guide + str(request or ""), repo=repo, model=model or cfg.get("build_model") or "sonnet",
                            wait_s=2, title="ALEX build", mode="acceptEdits", allowed_tools=BUILD_SAFE_TOOLS)
        chat = getattr(self.managers.get("claude"), "chats", {}).get(res.get("chat_id"))
        if chat is not None:
            def built(_reply):
                self._restart_if_code_changed(before, str(request)[:200])
            if res.get("pending") and chat.get("done", 0) < chat.get("sent", 0):
                chat.setdefault("watchers", []).append((chat.get("sent", 0), built))
            else:
                built("")
        return res

    def alex_set_model(self, target, model):
        """Model control: front_desk / heavy / agent / tracker / build defaults, one tracker, or one live chat."""
        from troupe.alex import settings as alex_settings
        from troupe.face import trackers
        model = str(model or "").strip()
        if not model:
            return {"ok": False, "error": "model is required (haiku, sonnet, opus or a full model id)"}
        target = str(target or "").strip()
        keys = {"front_desk": "front_model", "heavy": "heavy_model", "agent": "agent_model",
                "tracker": "tracker_model", "build": "build_model"}
        if target in keys:
            cfg = alex_settings.load()
            cfg[keys[target]] = model
            alex_settings.save(cfg)
            note = " Restarting my front desk so it takes effect." if target == "front_desk" else ""
            if target == "front_desk":
                try:
                    from troupe.alex import brain
                    threading.Thread(target=brain.restart if hasattr(brain, "restart") else brain.ensure_running,
                                     daemon=True).start()
                except Exception:
                    pass
            return {"ok": True, "set": {keys[target]: model}, "text": f"{target} model is now {model}.{note}"}
        if target.startswith("tracker:"):
            t = trackers.update(target.split(":", 1)[1], model=model)
            return {"ok": bool(t), "text": f"{t['name']} checks now use {model}." if t else "no such tracker"}
        if target.startswith("chat:"):
            cid = target.split(":", 1)[1]
            try:
                self.manager_for_chat(cid).set_option(cid, "model", model)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "text": f"Chat {cid} will use {model} from its next turn."}
        return {"ok": False, "error": "target: front_desk|heavy|agent|tracker|build|tracker:<name>|chat:<chat_id>"}

    # ----- ALEX ↔ Claude Code: live Desk chats are ALEX's agents -----
    def alex_agents(self, recent_sessions=True):
        """Live Face chats (with their last reply), recent sessions, pending Allow requests and jobs."""
        mgr = self.managers.get("claude")
        live = []
        for cid, c in list(getattr(mgr, "chats", {}).items()):
            proc = c.get("proc")
            live.append({"chat_id": cid, "session": c.get("session_id"), "cwd": c.get("cwd"),
                         "repo": os.path.basename(str(c.get("cwd") or "").rstrip("/")),
                         "running": bool(proc and proc.poll() is None), "busy": bool(c.get("busy")),
                         "model": (c.get("info") or {}).get("model") or c["opts"].get("model"),
                         "idle_s": int(time.time() - c.get("last", time.time())), "queued": len(c.get("queue", [])),
                         "last_reply": clip(c.get("last_result") or "", 600), "by_alex": bool(c.get("by_alex"))})
        recent = [{"session": r.get("id"), "title": r.get("title"), "repo": r.get("repo"), "cwd": r.get("cwd"),
                   "live": r.get("live"), "updated": r.get("updated")}
                  for r in ((self.index.list("", "claude", 12) or []) if recent_sessions else [])]
        pending = self.approvals.pending() if self.approvals else []
        return {"live_chats": live, "recent_sessions": recent, "jobs": self.job_list()[-8:],
                "waiting_on_user": [{"tool": a.get("tool") or a.get("req_kind"), "chat_id": a.get("chat_id"),
                                     "what": clip(json.dumps(a.get("input") or a.get("questions") or {}), 160)}
                                    for a in pending]}

    def alex_ask(self, text, chat_id=None, session=None, repo=None, model=None, wait_s=40, title="", mode=None,
                 allowed_tools=None):
        """Send the user's ask to a Claude Code chat (live one, a past session, or a new one in a repo) and return its
        reply. If the reply takes longer than wait_s, ALEX gets {pending} now and speaks the reply when it lands.
        The chat shows on the Desk, so every Allow prompt it raises reaches the user there.
        Off unless the user allowed agent launching in `alex setup`."""
        from troupe.face import repos as repo_mod
        from troupe.alex import settings as alex_settings
        off = _consent_off("launch_agents")
        if off:
            return off
        mgr = self.manager("claude")
        text = str(text or "").strip()
        if not text:
            return {"ok": False, "error": "text is required"}
        cfg = alex_settings.load()
        note = ""
        if chat_id and chat_id not in mgr.chats:
            return {"ok": False, "error": f"no live chat {chat_id}; use agents_list"}
        if not chat_id and session:
            for cid, c in mgr.chats.items():
                if c.get("session_id") == session:
                    chat_id = cid
                    break
            if not chat_id:
                row = self.index.find("claude", session) or {}
                cwd = row.get("cwd") or None
                if not cwd or not os.path.isdir(cwd):
                    return {"ok": False, "error": "that session's folder is gone"}
                fork = sess.running_owner(session) == "external"
                chat_id = mgr.start(cwd, resume=session, model=model, mode=cfg.get("permission_mode") or "manual", fork=fork,
                                    allowed_tools=alex_tools(), guard=True)
                note = "forked (it is open in VS Code/terminal)" if fork else "resumed"
        if not chat_id:
            cwd = None
            if repo:
                hits = repo_mod.resolve(repo, repo_mod.places(repo_mod.scan(extra=self.index.recent_cwds() if hasattr(self.index, "recent_cwds") else ())))
                if not hits or hits[0][0] < 0.6:
                    return {"ok": False, "error": f"no repo matches '{repo}'", "candidates": [h[1] for h in hits[:5]]}
                if len(hits) > 1 and hits[1][0] > hits[0][0] - 0.01 and hits[1][1] != hits[0][1]:
                    return {"ok": False, "ambiguous": True, "candidates": [h[1] for h in hits[:4]],
                            "error": "several repos match; ask the user which one (say the folder names)"}
                cwd = hits[0][1]
            chat_id = mgr.start(chat_cwd(self, cwd), model=model or cfg.get("agent_model") or "sonnet",
                                mode=mode or cfg.get("permission_mode") or "manual", title=title,
                                allowed_tools=alex_tools(allowed_tools), guard=True)
            self.chat_owner[chat_id] = "claude"
            note = "new chat"
        chat = mgr.chats[chat_id]
        if not chat["opts"].get("guard") and _off_limits(chat.get("cwd")):
            return {"ok": False, "error": "that session is in an off-limits folder and has no guard: ALEX does not "
                    "give it orders. Reading it is fine."}
        chat["by_alex"] = True
        label = title or os.path.basename(str(chat.get("cwd") or "").rstrip("/")) or "the agent"
        state, mu = {"timed_out": False, "answered": False}, threading.Lock()

        def late(reply):
            with mu:
                if not state["timed_out"] or state["answered"]:
                    state["answered"] = True
                    return
                state["answered"] = True
            self.narrate(alex_settings.addressed(f"{label} answered: {summarize_result(reply)}", cfg), f"{label} replied",
                         reply=False)

        brief = (f"[From ALEX, on {alex_settings.who(cfg)}'s behalf. Start with a 1-3 sentence plain answer that can be read aloud, "
                 "then details if needed.]\n" + text)
        target = mgr.ask(chat_id, brief, on_reply=late)
        self.hub.emit({"source": "alex", "kind": "job", "summary": f"Asked {label}",
                       "data": {"id": "ask-" + chat_id, "title": f"Asking {label}", "state": "running", "chat_id": chat_id}})
        reply = mgr.wait_turn(chat_id, target, max(0, min(float(wait_s or 0), 100)))
        with mu:
            if reply is None:
                state["timed_out"] = True
            else:
                state["answered"] = True
        base = {"ok": True, "chat_id": chat_id, "session": chat.get("session_id"), "cwd": chat.get("cwd"), "how": note}
        if reply is None:
            return dict(base, pending=True, text=f"{label} is working on it; I'll say the answer when it lands. "
                        "It is visible on the Desk.")
        return dict(base, reply=clip(reply, 6000))

    def widgets_status(self):
        now = time.time()
        out = {}
        for name, data in self.widgets.items():
            at = self.widget_at.get(name)
            out[name] = {"updated_ago_s": int(now - at) if at else None, "updated": iso_ts(at) if at else None,
                         "data": data}
        return {"now": iso_ts(now), "widgets": out,
                "note": "Widgets missing here were never filled. Weather and news refresh only when the user opens "
                        "ALEX or asks; over an hour old counts as stale."}

    def start_job(self, title, brief, cwd=None, allowed_tools=None):
        """Big work: say so at once, hold for the on-screen tap if over big_work_tokens, else launch a heavy worker."""
        from troupe.alex import brain, settings as alex_settings
        off = _consent_off("launch_agents")
        if off:
            return off
        cfg = alex_settings.load()
        title = (str(title or "").strip() or "that job")[:100]
        brief = str(brief or "").strip()
        if not brief:
            return {"ok": False, "error": "brief is required"}
        job = {"id": uuid.uuid4().hex[:8], "title": title, "brief": brief, "state": "running",
               "started": time.time(), "cwd": cwd or os.path.expanduser("~"),
               "allowed_tools": list(allowed_tools or [])}   # pre-approved: these never wait on an Allow tap
        with self._jobs_mu:
            live = sum(1 for j in self.jobs.values() if j["state"] == "running")
            if live >= int(cfg.get("max_ai_workers") or 3):
                self.narrate("System busy: my heavy workers are all occupied. Ask me again in a bit.", "ALEX", reply=False)
                return {"ok": False, "error": "system busy", "running": live}
            est = len(brief) // 4 + brain.TYPICAL_WORKER_TOKENS
            threshold = cfg.get("big_work_tokens")
            threshold = 100000 if threshold is None else int(threshold)
            if threshold and est > threshold:
                job["state"] = "held"
                self.jobs[job["id"]] = job
                self.held_jobs[job["id"]] = job
        if job["state"] == "held":
            note = {"id": job["id"], "source": "alex", "level": "warn", "requires_tap": True,
                    "text": f"Start {title}? ~{round(est / 1000)}k tokens via a heavy worker",
                    "actions": [{"label": "Start", "say": brain.APPROVE_PREFIX + job["id"]},
                                {"label": "Cancel", "say": brain.DENY_PREFIX + job["id"]}]}
            self.alex_event("notification", note, note["text"])
            self.job_event(job)
            self.narrate(f"{title} is big work. Tap Start on screen to approve it.", "ALEX", reply=False)
            return {"ok": True, "id": job["id"], "state": "held"}
        self.jobs[job["id"]] = job
        self._launch_job(job, cfg)
        return {"ok": True, "id": job["id"], "state": "running"}

    def _launch_job(self, job, cfg):
        self.job_event(job)
        self.narrate(f"On it. A heavy worker is doing {job['title']}; I'll tell you when it's done.", "ALEX", reply=False)
        if self.job_runner:            # tests: the old plain-process path
            threading.Thread(target=self._run_job, args=(job, dict(cfg)), daemon=True).start()
            return
        # A Desk chat on the heavy model: the user can watch it, and its Allow prompts reach them (a bare `claude -p`
        # had no prompt tool, so every tool needing approval was silently denied).
        try:
            _checkpoint()
            mode = cfg.get("permission_mode") or "manual"
            mode = "manual" if mode == "bypassPermissions" else mode
            mgr = self.manager("claude")
            cid = mgr.start(chat_cwd(self, job["cwd"]), model=cfg.get("heavy_model") or "opus", mode=mode,
                            allowed_tools=alex_tools(job.get("allowed_tools")), guard=True)
            self.chat_owner[cid] = "claude"
            mgr.chats[cid]["by_alex"] = True
            job["chat_id"] = cid
            job["session"] = mgr.chats[cid].get("session_id")
            job["code_before"] = _python_code()
            self._save_job(job)          # on disk while running, so a restart can report and resume it
            mgr.ask(cid, "[ALEX job]\n" + job["brief"], on_reply=lambda reply: self._finish_job(job, reply))
        except Exception as exc:
            self._finish_job(job, None, f"it could not start: {str(exc)[:140]}")

    def _restart_if_code_changed(self, before, what):
        """A worker that changed ALEX's Python leaves the old code running until a restart: do that itself."""
        try:
            from troupe.alex import reboot
            if before and not _consent_off("self_edit") and reboot.python_code() != before:
                res = reboot.request(f"my own code changed: {what}"[:500], "Tell the user what changed.")
                if res.get("manual"):
                    self.narrate("My code changed. " + res["error"] + ".", "ALEX", reply=False)
        except Exception as exc:
            self.narrate(f"I changed my code but could not restart: {str(exc)[:100]}", "ALEX", reply=False)

    def _save_job(self, job, **extra):
        try:
            out_dir = os.path.join(self.jobs_dir(), job["id"])
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "job.json"), "w", encoding="utf-8") as fh:
                json.dump(dict(job, **extra), fh, default=str)
        except OSError:
            pass

    def recover_jobs(self):
        """Jobs that were running when Face stopped are marked interrupted, never left "running"."""
        try:
            names = os.listdir(self.jobs_dir())
        except OSError:
            return
        for name in names:
            try:
                with open(os.path.join(self.jobs_dir(), name, "job.json"), encoding="utf-8") as fh:
                    job = json.load(fh)
            except (OSError, ValueError):
                continue
            if job.get("state") == "running":
                job.update(state="failed", summary="cut off by a restart", interrupted=True, finished=time.time())
                self._save_job(job)
                self.jobs[job["id"]] = job

    def _finish_job(self, job, reply, error=""):
        failed = bool(error) or str(reply or "").startswith("(the chat stopped") or str(reply or "").startswith("(could not send")
        job["state"] = "failed" if failed else "done"
        job["summary"] = error or summarize_result(reply or "") or "finished with no text"
        job["finished"] = time.time()
        self._save_job(job, reply=reply)
        if not failed:
            self._restart_if_code_changed(job.get("code_before"), job["title"])
        self.job_event(job)
        ok = not failed
        from troupe.alex import settings as alex_settings
        line = alex_settings.addressed(f"{job['title']} is done: {job['summary']}" if ok
                                       else f"{job['title']} failed: {job['summary']}")
        self.alex_event("notification", {"id": "job-" + job["id"], "source": "alex", "level": "info" if ok else "warn",
                                         "text": line, "actions": []}, line)
        self.narrate(line, "Job done" if ok else "Job failed", reply=False)

    def release_job(self, jid, deny=False):
        """On-screen tap only (the approve route refuses voice/brain): start or drop a held job."""
        from troupe.alex import settings as alex_settings
        job = self.held_jobs.get(jid)
        if not job:
            return False
        if not deny:
            with self._jobs_mu:
                live = sum(1 for j in self.jobs.values() if j["state"] == "running")
            if live >= int(alex_settings.load().get("max_ai_workers") or 3):
                self.narrate("System busy: my heavy workers are all occupied. Tap Start again in a bit.", "ALEX", reply=False)
                return False
        self.held_jobs.pop(jid, None)
        if deny:
            job["state"] = "failed"
            job["summary"] = "Cancelled by you."
            self.job_event(job)
            return True
        job["state"], job["started"] = "running", time.time()
        self._launch_job(job, alex_settings.load())
        return True

    def job_argv(self, job, cfg):
        """claude -p on the heavy model with the brain's permission mode; never a bypass mode."""
        from troupe.face import claude_chat
        mode = cfg.get("permission_mode") or "manual"
        if mode == "bypassPermissions":
            mode = "manual"
        binary = claude_chat.find_claude(cfg)
        if not binary:
            raise RuntimeError("claude CLI not found")
        return [binary, "-p", "--output-format", "json", "--model", cfg.get("heavy_model") or "opus",
                "--permission-mode", mode, job["brief"]]

    def _run_job(self, job, cfg):
        out_dir = os.path.join(self.jobs_dir(), job["id"])
        try:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "brief.txt"), "w", encoding="utf-8") as fh:
                fh.write(job["brief"])
            runner = self.job_runner or self._claude_job
            code, result = runner(self.job_argv(job, cfg) if not self.job_runner else [], job["cwd"], out_dir)
            job["state"] = "done" if code == 0 else "failed"
            job["summary"] = summarize_result(result) if code == 0 else (summarize_result(result) or f"it exited with code {code}")
        except Exception as exc:        # a failed job still reports out loud, never silently
            job["state"], job["summary"] = "failed", f"it could not run: {str(exc)[:140]}"
        job["finished"] = time.time()
        try:
            with open(os.path.join(out_dir, "job.json"), "w", encoding="utf-8") as fh:
                json.dump({k: v for k, v in job.items()}, fh, default=str)
        except OSError:
            pass
        self.job_event(job)
        ok = job["state"] == "done"
        from troupe.alex import settings as alex_settings
        line = alex_settings.addressed(f"{job['title']} is done: {job['summary']}" if ok
                                       else f"{job['title']} failed: {job['summary']}")
        self.alex_event("notification", {"id": "job-" + job["id"], "source": "alex", "level": "info" if ok else "warn",
                                         "text": line, "actions": []}, line)
        self.narrate(line, "Job done" if ok else "Job failed", reply=False)

    def _claude_job(self, argv, cwd, out_dir):
        with open(os.path.join(out_dir, "err.log"), "wb") as err:
            proc = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                                  timeout=JOB_TIMEOUT_S)
        raw = proc.stdout.decode("utf-8", "replace")
        with open(os.path.join(out_dir, "out.json"), "w", encoding="utf-8") as fh:
            fh.write(raw)
        try:
            return proc.returncode, str(json.loads(raw).get("result") or "")
        except ValueError:
            return proc.returncode, raw

    def job_list(self):
        rows = {j["id"]: j for j in self.jobs.values()}
        try:
            for name in sorted(os.listdir(self.jobs_dir()))[-30:]:
                if name in rows:
                    continue
                with open(os.path.join(self.jobs_dir(), name, "job.json"), encoding="utf-8") as fh:
                    rows[name] = json.load(fh)
        except (OSError, ValueError):
            pass
        keep = ("id", "title", "state", "started", "finished", "summary", "cwd")
        return sorted(({k: j.get(k) for k in keep} for j in rows.values()), key=lambda j: -(j.get("started") or 0))

    def agents_line(self):
        rows = list(self.hub.sessions())
        waiting = sum(1 for r in rows if r.get("state") == "waiting")
        if not rows:
            return "No agent sessions are running right now."
        return (f"{len(rows)} agent session{'s' if len(rows) != 1 else ''}, "
                f"{waiting} waiting on you.")

    def doing_line(self):
        from troupe.alex import settings as alex_settings
        cfg = alex_settings.load()
        bits = ["I'm awake and listening." if self.session_awake() else "I'm resting, but I'm here."]
        if cfg.get("muted"):
            bits.append("Your microphone is muted, so I can't hear you until you unmute on Home.")
        bits.append("My brain is on." if cfg.get("brain_enabled") else "My brain is off, so I only do local commands.")
        return " ".join(bits)

    def ack_ui(self, cmd):
        """Every screen command gets a spoken, visible 'Done' line; news/weather open and read themselves out."""
        action, target = cmd.get("action"), str(cmd.get("target") or "")
        if action == "mute":
            return None
        if action == "open" and target == "news":
            return self.run_skill({"skill": "news"})
        if action == "open" and target == "weather":
            return self.run_skill({"skill": "weather"})
        name = target.replace("_", " ") if target and target != "focus" else "that"
        if action == "show" and target == "clock" and (cmd.get("args") or {}).get("kind") == "time":
            line = "It's " + str((cmd.get("args") or {}).get("text") or time.strftime("%H:%M")) + "."
        elif action == "open":
            line = f"Done. Opening {name}."
        elif action == "close":
            line = f"Done. Closed {name}."
        else:
            line = "Done."
        self.touch_session()
        self.narrate(line, "ALEX")
        return {"kind": "ui", "text": line}

    def run_skill(self, res):
        """Local voice skills (no AI cost). stop/sleep answer at once; news/weather speak from a thread."""
        name = res.get("skill")
        if name == "stop":
            return {"kind": "skill", "skill": name, "text": self.stop_speaking()}
        if name == "sleep":
            return {"kind": "skill", "skill": name, "text": self.sleep()}
        jobs = {"news": lambda: self.narrate_news(bool(res.get("refresh"))),
                "date": lambda: self.narrate(time.strftime("Today is %A, %d %B %Y."), "Date"),
                "agents": lambda: self.narrate(self.agents_line(), "Agents"),
                "doing": lambda: self.narrate(self.doing_line(), "ALEX"),
                "news_detail": lambda: self.narrate_story(int(res.get("index") or 0), bool(res.get("refresh"))),
                "weather": self.narrate_weather}
        job = jobs.get(name)
        if not job:
            return {"kind": "unknown", "text": self.fallback_line()}
        self.touch_session()
        self.alex_event("alex_state", {"state": "thinking", "text": "On it…"}, "ALEX thinking")

        def work():
            try:
                job()
            except Exception as exc:     # a skill failure still answers out loud
                self.fallback_line(f"That didn't work: {exc}")
        threading.Thread(target=work, daemon=True).start()
        labels = {"date": "Checking the date…", "agents": "Checking your agents…", "doing": "Checking…",
                  "news": "Getting the dev news…", "news_detail": "Reading that story…", "weather": "Checking the weather…"}
        return {"kind": "skill", "skill": name, "text": labels[name]}

    def ingest_hook(self, data):
        events = self.mapper.map(data)
        for e in events:
            self.hub.emit(e)
        return len(events)

    def ingest_inbox(self, cap=5000):
        """Hooks that fired while the Face was closed (~/.troupe/events/inbox.jsonl) are replayed once."""
        path = os.path.join(paths.events_dir(), "inbox.jsonl")
        if not os.path.exists(path):
            return 0
        done, n = os.path.join(paths.events_dir(), "inbox.done.jsonl"), 0
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            with open(done, "a", encoding="utf-8") as out:
                out.writelines(lines)
            os.remove(path)
        except OSError:
            return 0
        for line in lines[-cap:]:
            row = sess.loads(line)
            if row and isinstance(row.get("hook"), dict):
                try:
                    n += self.ingest_hook(row["hook"])
                except Exception:
                    pass
        return n

    # ----- lifecycle -----
    def start(self):
        from troupe.alex import voice
        voice.warmup()
        try:
            self.ingest_inbox()
        except Exception:
            pass
        if self.watchers:
            self.watchers.start()
        if self.background:
            self.background.start()
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        from troupe.alex import voice
        voice.shutdown()
        if self.watchers:
            self.watchers.stop()
        if self.background:
            try:
                self.background.stop_polling()
            except Exception:
                pass
        self.hub.close()
        for mgr in self.managers.values():
            try:
                for cid in list(getattr(mgr, "chats", {})):
                    mgr.close(cid)
                if hasattr(mgr, "shutdown"):
                    mgr.shutdown()
            except Exception:
                pass
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        self.httpd.server_close()


# ---------- request handler ----------
ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn
    return deco


class Handler(BaseHTTPRequestHandler):
    server_version = "troupe-face"
    sys_version = ""

    def log_message(self, *args):
        pass

    # ----- plumbing -----
    @property
    def face(self):
        return self.server.face

    def _send(self, status, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", page_policy(body))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1", "")

    def _authed(self):
        given = self.headers.get("X-Troupe-Token") or (self.query.get("t") or [""])[0]
        return bool(given) and hmac.compare_digest(given.encode(), self.face.token.encode())

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ApiError(413, "body too large")
        raw = self.rfile.read(n) if n else b""
        if not raw.strip():
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ApiError(400, "body is not valid JSON")

    def _dispatch(self, method):
        url = urlparse(self.path)
        self.query = parse_qs(url.query)
        path = unquote(url.path)
        try:
            if not self._host_ok():
                raise ApiError(403, "bad host")
            if method == "GET" and (path == "/" or path in ("/index.html", "/favicon.ico", "/home", "/control", "/guide", "/cosmos", "/live", "/alex")
                                    or path.startswith("/static/")):
                return self._static(path)
            if not path.startswith("/api/"):
                raise ApiError(404, "not found")
            if not self._authed():
                raise ApiError(401, "missing or wrong token")
            for m, rx, fn in ROUTES:
                if m == method and (match := rx.match(path)):
                    return fn(self, *[unquote(g) for g in match.groups()])
            raise ApiError(404, "no such route")
        except ApiError as e:
            self._send(e.status, {"error": e.message})
        except KeyError as e:
            self._send(404, {"error": str(e).strip("'\"")})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # a route bug answers 500, the server stays up
            self._send(500, {"error": clip(repr(e), 200)})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    # ----- static -----
    def _static(self, path):
        pages = {"/": "index.html", "/index.html": "index.html", "/home": "home.html", "/control": "control.html", "/guide": "guide.html", "/cosmos": "cosmos.html", "/live": "live.html", "/alex": "alex.html"}
        rel = pages.get(path) or (path[len("/static/"):] if path.startswith("/static/") else path.lstrip("/"))
        full = os.path.realpath(os.path.join(WEB_DIR, rel))
        if not (full == WEB_DIR or full.startswith(os.path.realpath(WEB_DIR) + os.sep)) or not os.path.isfile(full):
            if rel == "index.html":
                return self._send(200, FALLBACK_PAGE, "text/html; charset=utf-8")
            raise ApiError(404, "not found")
        ctype = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html",
                 ".svg": "image/svg+xml", ".json": "application/json", ".woff2": "font/woff2"}.get(
            os.path.splitext(full)[1].lower()) or mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as fh:
            data = fh.read()
        self._send(200, data, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""), {"Cache-Control": "no-cache"})


def page_policy(html):
    """What a page may load: only what this server serves. Its own inline scripts are named by their hash, so text from a feed, a mail or
    a chat that ever slips into a page cannot run, and no website can put a page in a frame to steal a tap."""
    own = re.findall(rb"<script>(.*?)</script>", html.replace(b"\r\n", b"\n"), re.S)   # browsers hash the text with plain line ends
    hashes = " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(s).digest()).decode() for s in own)
    return ("default-src 'self'; script-src 'self' " + hashes + "; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' data: blob:; "
            "connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")


def q1(h, name, default=""):
    return (h.query.get(name) or [default])[0]


def alex_voice_in_home():
    try:
        from troupe.alex import settings as alex_settings
        return alex_settings.load().get("voice_out", "home") == "home"
    except Exception:
        return True


# ---------- routes ----------
@route("GET", "/api/state")
def r_state(h):
    h._send(200, h.face.hub.state())


@route("GET", "/api/stream")
def r_stream(h):
    hub = h.face.hub
    since = q1(h, "since") or h.headers.get("Last-Event-ID") or ""
    home_id = None
    if q1(h, "page") == "home":
        cid = q1(h, "cid")
        home_id = cid if re.fullmatch(r"[A-Za-z0-9]{4,40}", cid or "") else secrets.token_hex(6)
    screen, nav_id = q1(h, "nav"), None
    if screen in ("home", "desk", "control", "cosmos", "guide", "live"):
        nav_id = secrets.token_hex(6)
    sub = hub.subscribe(int(since) if since.isdigit() else None)
    if home_id:
        h.face.home_seen(home_id)
    if nav_id:
        h.face.nav_arrived(nav_id, screen)
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("Connection", "close")
    h.end_headers()
    h.close_connection = True
    try:
        h.wfile.write(b"retry: 3000\n: connected\n\n")
        h.wfile.flush()
        while True:
            try:
                ev = sub.get(timeout=HEARTBEAT)
            except queue.Empty:
                h.wfile.write(b": heartbeat\n\n")
                h.wfile.flush()
                if home_id:
                    h.face.home_seen(home_id)
                if nav_id:
                    h.face.nav_seen(nav_id, screen)
                continue
            if ev is None:
                break
            payload = json.dumps(ev, ensure_ascii=False, default=str)
            h.wfile.write(f"id: {ev['id']}\nevent: {ev['kind']}\ndata: {payload}\n\n".encode("utf-8"))
            h.wfile.flush()
            if home_id:
                h.face.home_seen(home_id)   # a busy stream never hits the heartbeat; every write proves Home is alive
    except OSError:
        pass
    finally:
        hub.unsubscribe(sub)
        if home_id:
            h.face.home_seen(home_id, gone=True)
        if nav_id:
            h.face.nav_seen(nav_id, screen, gone=True)


@route("GET", "/api/sessions")
def r_sessions(h):
    source = q1(h, "source")
    if source not in ("", "claude", "codex"):
        raise ApiError(400, "source must be claude or codex")
    limit = q1(h, "limit", "200")
    h._send(200, h.face.index.list(q1(h, "q"), source, int(limit) if limit.isdigit() else 200))


@route("GET", r"/api/sessions/(claude|codex)/([^/]+)")
def r_session(h, source, sid):
    def num(name, default=None):
        v = q1(h, name)
        return int(v) if v.isdigit() else default
    data = sess.transcript_page(h.face.index, source, sid, num("limit", sess.PAGE_DEFAULT), num("before"), num("expand"))
    if data is None:
        raise ApiError(404, "transcript not found")
    h._send(200, data)


@route("POST", r"/api/sessions/(claude|codex)/([^/]+)/action")
def r_session_action(h, source, sid):
    body, face = h._body(), h.face
    action, value = body.get("action"), body.get("value")
    row = face.index.find(source, sid) or {}
    cwd = row.get("cwd") or None
    if action in ("open_terminal", "open_terminal_rc", "stop"):
        if source != "claude":
            raise ApiError(400, f"{action} is only available for Claude sessions")
        if not face.background:
            raise ApiError(503, "claude CLI not found (set claude_bin in settings)")
        if action == "stop":
            return h._send(200, face.background.action(sid, "stop", cwd))
        return h._send(200, face.background.open_terminal(sid, cwd, remote_control=(action == "open_terminal_rc")))
    if action == "rename":
        title = clip(value, 120)
        if not title:
            raise ApiError(400, "rename needs a value")
        names = face._names()
        names[sid] = title
        with open(face.names_path, "w", encoding="utf-8") as fh:
            json.dump(names, fh)
        face.hub.emit({"source": "face", "session": sid, "kind": "session_update", "summary": f"Renamed: {title}",
                       "data": {"title": title}})
        return h._send(200, {"ok": True, "title": title})
    if action == "fork":
        mgr = face.manager(source)
        cwd = chat_cwd(face, cwd)
        chat_id = mgr.start(cwd, resume=sid, fork=True)
        face.chat_owner[chat_id] = source
        return h._send(200, {"chat_id": chat_id, "cwd": cwd})
    if action == "export":
        data = sess.transcript(face.index, source, sid)
        if data is None:
            raise ApiError(404, "transcript not found")
        return h._send(200, {"ok": True, "filename": f"{sid}.md", "markdown": sess.to_markdown(data)})
    raise ApiError(400, "action must be open_terminal|open_terminal_rc|stop|rename|fork|export")


@route("GET", "/api/flows")
def r_flows(h):
    h._send(200, h.face.hub.flows.list(session=q1(h, "session") or None, limit=100))


@route("GET", r"/api/flows/([^/]+)")
def r_flow(h, flow_id):
    flow = h.face.hub.flows.get(flow_id)
    if flow is None:
        raise ApiError(404, "unknown flow")
    h._send(200, flow)


@route("GET", "/api/history")
def r_history(h):
    h._send(200, h.face.hub.history(q1(h, "date")))


@route("POST", "/api/chat")
def r_chat_start(h):
    body, face = h._body(), h.face
    ai = body.get("ai") or "claude"
    if ai not in ("claude", "codex"):
        raise ApiError(400, "ai must be claude or codex")
    mgr = face.manager(ai)
    cwd = chat_cwd(face, body.get("cwd"))
    kwargs = {k: body.get(k) for k in ("resume", "model", "mode", "effort", "add_dirs")}
    resume = kwargs.get("resume")
    if resume and ai == "claude" and not body.get("fork"):
        # Never two writers. Face already runs it -> hand back that chat. Another program (VS Code, a terminal) runs
        # it -> no silent fork: answer 409 so the Desk asks the user (fork / continue the same session anyway).
        from troupe.face import sessions as _sessions
        for cid, c in list(getattr(mgr, "chats", {}).items()):
            # any chat Face holds on this session, even one the idle reaper paused (it respawns on the next send)
            if c.get("session_id") == str(resume) and not c.get("closed"):
                return h._send(200, {"chat_id": cid, "cwd": c.get("cwd") or cwd, "forked": False, "reused": True})
        on_busy = body.get("on_busy")
        if on_busy not in ("fork", "same") and _sessions.running_owner(str(resume)) == "external":
            raise ApiError(409, "open_elsewhere")
        if on_busy == "fork":
            kwargs["fork"] = True
    elif resume and body.get("fork"):
        kwargs["fork"] = True
    chat_id = mgr.start(cwd, **kwargs)
    face.chat_owner[chat_id] = ai
    h._send(200, {"chat_id": chat_id, "cwd": cwd, "forked": bool(kwargs.get("fork"))})


@route("POST", r"/api/chat/([^/]+)/send")
def r_chat_send(h, chat_id):
    body = h._body()
    text = str(body.get("text") or "")
    if not text and not body.get("attachments"):
        raise ApiError(400, "text is required")
    h.face.manager_for_chat(chat_id).send(chat_id, text, body.get("attachments"))
    h._send(200, {"ok": True})


@route("POST", r"/api/chat/([^/]+)/(interrupt|option|close)")
def r_chat_ctl(h, chat_id, what):
    mgr, body = h.face.manager_for_chat(chat_id), h._body()
    if what == "interrupt":
        mgr.interrupt(chat_id)
    elif what == "close":
        mgr.close(chat_id)
        h.face.chat_owner.pop(chat_id, None)
    else:
        if not body.get("key"):
            raise ApiError(400, "key is required")
        mgr.set_option(chat_id, str(body["key"]), body.get("value"))
    h._send(200, {"ok": True})


@route("GET", r"/api/chat/([^/]+)/commands")
def r_chat_commands(h, chat_id):
    h._send(200, h.face.manager_for_chat(chat_id).commands(chat_id))


@route("GET", "/api/files")
def r_files(h):
    h._send(200, list_files(q1(h, "cwd"), q1(h, "q")))


def _approvals(h):
    if h.face.approvals is None:
        raise ApiError(503, "approvals are not available")
    return h.face.approvals


@route("GET", "/api/approvals/pending")
def r_approvals_pending(h):
    """Approvals/questions still waiting for the user. The Desk draws a card for each when its chat is on screen,
    so a request that arrived while he was looking at another chat can never be lost."""
    h._send(200, {"pending": _approvals(h).pending()})


@route("POST", r"/api/approvals/([^/]+)")
def r_approval(h, req_id):
    body = h._body()
    decision = body.get("decision")
    if decision not in DECISIONS:
        raise ApiError(400, "decision must be allow|allow_session|deny")
    answer = {"decision": decision, "reason": str(body.get("reason") or "")}
    if decision == "allow_accept_edits":      # ExitPlanMode "Yes, auto-accept edits"
        answer = {"decision": "allow", "accept_edits": True, "reason": ""}
    ok = _approvals(h).resolve(req_id, answer)
    if not ok:
        raise ApiError(404, "unknown or already answered request")
    h._send(200, {"ok": True})


@route("POST", r"/api/questions/([^/]+)")
def r_question(h, req_id):
    answers = h._body().get("answers")
    if not isinstance(answers, dict):
        raise ApiError(400, "answers must be an object")
    if not _approvals(h).resolve(req_id, {"answers": answers}):
        raise ApiError(404, "unknown or already answered request")
    h._send(200, {"ok": True})


@route("POST", "/api/hook")
def r_hook(h):
    h._send(200, {"ok": True, "events": h.face.ingest_hook(h._body())})


def _hook_wait(h, kind, empty):
    """Create the request, long-poll for the click, and always close the card (timeout -> default answer)."""
    broker = _approvals(h)
    payload = h._body()
    if kind == "approval" and broker.session_allows(payload):
        return {"decision": "allow", "reason": "allowed for this session in the troupe Face"}
    req = broker.create(kind, payload)
    answer = broker.wait(req, HOOK_WAIT)
    if answer is None:
        broker.resolve(req, empty)
        answer = empty
    broker.discard(req)
    return answer


@route("POST", "/api/hook/approval")
def r_hook_approval(h):
    ans = _hook_wait(h, "approval", {"decision": "deny", "reason": "no answer in the troupe Face"})
    h._send(200, {"decision": ans.get("decision"), "reason": ans.get("reason", "")})


@route("POST", "/api/hook/question")
def r_hook_question(h):
    ans = _hook_wait(h, "question", {"answers": {}})
    h._send(200, {"answers": ans.get("answers") or {}})


@route("POST", "/api/bus")
def r_bus(h):
    body = h._body()
    to, text = str(body.get("to") or ""), str(body.get("body") or body.get("text") or "")
    if not to or not text:
        raise ApiError(400, "to and body are required")
    try:
        from troupe import bus
    except Exception:
        raise ApiError(503, "bus is not available")
    if bus.is_codex_recipient(to):
        raise ApiError(403, "Face cannot dispatch new work to Codex or broadcast to it")
    h._send(200, bus.send(str(body.get("sender") or "face"), to, text, body.get("thread")))


@route("GET", "/api/settings")
def r_settings(h):
    h._send(200, h.face.settings)


@route("POST", "/api/settings")
def r_settings_save(h):
    merge_settings(h.face.settings, h._body())
    save_settings(h.face.settings)
    h._send(200, h.face.settings)


# ---------- Cosmos: the orrery map ----------
@route("GET", "/api/cosmos")
def r_cosmos(h):
    """Parts of the ecosystem for the orrery: agent files (suits) and known git repos (names only)."""
    suits = []
    ad = os.path.expanduser(os.path.join("~", ".claude", "agents"))
    if os.path.isdir(ad):
        suits = sorted(n[:-3] for n in os.listdir(ad) if n.endswith(".md"))
    try:
        from troupe.face import repos as _repos
        names = [os.path.basename(r) for r in _repos.scan()][:60]
    except Exception:
        names = []
    h._send(200, {"suits": suits, "repos": names})


# ---------- A.L.E.X: Control Room + Home ----------
ALEX_KINDS = ("ui_command", "widget_update", "alex_state", "transcript", "clap", "greeting", "sys_sample", "sys_action", "notification_action",
              "swarm", "notification", "narration", "reply", "job")
UI_ACTIONS = ("move", "zoom", "resize", "close", "open", "focus", "layout", "show", "back")
SYS_PROXY = ("voice", "brain", "alex")      # a stop/pause must come from an on-screen tap, never voice or the brain


def summarize_result(text, limit=240):
    """One or two sentences of a heavy worker's final answer, for speaking."""
    t = " ".join(str(text or "").split())
    if len(t) <= limit:
        return t
    cut = re.match(r"(.{40,%d}?[.!?])(?:\s|$)" % limit, t)
    two = re.match(r"(.{40,%d}?[.!?]\s+[^.!?]{3,}?[.!?])(?:\s|$)" % limit, t)
    return (two or cut).group(1) if (two or cut) else t[:limit].rsplit(" ", 1)[0] + "…"


def _alex(name, what):
    """Import a troupe.alex module lazily; 503 when its builder has not shipped it yet."""
    try:
        import importlib
        return importlib.import_module("troupe.alex." + name)
    except Exception:
        raise ApiError(503, f"{what} is not available")


@route("GET", "/api/sys")
def r_sys(h):
    try:
        from troupe.face import sysmon
        snap = sysmon.snapshot()
    except ImportError:
        raise ApiError(503, "system monitor is not available")
    h._send(200, snap)


@route("POST", "/api/sys/action")
def r_sys_action(h):
    body = h._body()
    if not isinstance(body, dict) or body.get("pid") is None or body.get("start") is None or not body.get("action"):
        raise ApiError(400, "pid, start and action are required")
    try:
        from troupe.face import sysmon
    except ImportError:
        raise ApiError(503, "system monitor is not available")
    off = _consent_off("control_stop")
    if off:
        res = {"ok": False, "reason": off["off"]}
    elif str(body.get("via") or "").lower() in SYS_PROXY:
        res = {"ok": False, "reason": "needs an on-screen tap"}
    else:
        res = sysmon.act(body["pid"], body["start"], str(body["action"]), who="control-room")
    h.face.alex_event("sys_action", {"pid": body["pid"], "action": body["action"], "result": res},
                      f"{body['action']} {body['pid']}: {'ok' if res['ok'] else res['reason']}")
    h._send(200 if res["ok"] else 403, res if res["ok"] else dict(res, error=res["reason"]))


@route("GET", "/api/alex/settings")
def r_alex_settings(h):
    h._send(200, _alex("settings", "A.L.E.X settings").load())


@route("POST", "/api/alex/settings")
def r_alex_settings_save(h):
    mod, patch = _alex("settings", "A.L.E.X settings"), h._body()
    if not isinstance(patch, dict):
        raise ApiError(400, "settings body must be an object")
    if any(str(k).startswith("consent_") or k in ("consent_log", "setup_done_at") for k in patch):
        raise ApiError(403, "permissions change only with `alex setup`")
    cur = mod.load()
    cur.update({k: v for k, v in patch.items() if k in cur})      # known keys only
    if "muted" in patch:
        cur["muted_at"] = ""
        mod.stamp_mute(cur)
    mod.save(cur)
    h._send(200, mod.load())


@route("POST", "/api/alex/ui")
def r_alex_ui(h):
    body = h._body()
    action = body.get("action")
    if action not in UI_ACTIONS:
        raise ApiError(400, "action must be " + "|".join(UI_ACTIONS))
    cmd = {"action": action, "target": str(body.get("target") or ""), "args": body.get("args") or {}}
    if body.get("requires_tap"):
        cmd["requires_tap"] = True
    summary = f"{action} {cmd['target']}".strip()
    if h.face.screen not in ("", "home") and cmd["target"] != "alex":
        _on_home(h.face, cmd, summary)     # the widgets are on Home: show it first
    else:
        h.face.alex_event("ui_command", cmd, summary)
    h._send(200, {"ok": True, "command": cmd})


@route("POST", "/api/alex/say")
def r_alex_say(h):
    body = h._body()
    text = str(body.get("text") or "").strip()
    if not text:
        raise ApiError(400, "text is required")
    wake_only = re.fullmatch(r"(?i)\s*(?:(?:hey|ok|okay|good morning)[, ]+)?alex[,.! ]+wake[ -]?up[.!? ]*", text)
    bare_name = re.fullmatch(r"(?i)\s*(?:(?:hey|ok|okay) )?alex\b[.!?, ]*", text)
    if body.get("order"):
        h.face.order_at = time.time()      # "Alex, wake up, ...": answer aloud even with the window closed
        if not wake_only:
            h.face.rouse()
    ambient = bool(body.get("ambient"))        # heard while awake without ALEX's name
    if not wake_only and (body.get("voice") or ambient or bare_name) and not h.face.session_awake():
        return h._send(200, {"kind": "asleep", "text": "Say \u201cAlex, wake up\u201d."})
    if wake_only or bare_name:
        res = h.face.wake(secrets.token_hex(8))
        if res["briefing"]:
            return h._send(200, dict(res, kind="opened", text="ALEX Home is opening."))
        return h._send(200, dict(res, kind="focused", text="Listening."))
    city = re.fullmatch(r"(?i)\s*(?:alex[, ]+)?(?:set|change|switch)\s+(?:the\s+)?(?:weather\s+)?city\s+to\s+([\w .,'-]{2,80})\s*[.! ]*", text)
    if city:
        name = city.group(1).strip(" .,!?")
        mod = _alex("settings", "A.L.E.X settings")
        cfg = mod.load()
        cfg.update(city=name, lat=None, lon=None)
        mod.save(cfg)
        started = h.face.refresh_widget("weather")
        return h._send(200, {"kind": "city", "city": name, "refresh_started": started,
                             "text": "Weather city set to " + name + "."})
    refresh = re.fullmatch(r"(?i)\s*(?:alex[, ]+)?(?:refresh|update|reload)\s+(?:the\s+)?(weather)\s*[.! ]*", text)
    if refresh:
        started = h.face.refresh_widget(refresh.group(1).lower())
        return h._send(200, {"kind": "refresh", "started": started, "text": "Refreshing " + refresh.group(1) if started else "That widget is off."})
    intents = _alex("intents", "A.L.E.X intents")
    if h.face.is_echo(text):
        # The mic heard ALEX's own voice: never answer it (no self-talk loops).
        return h._send(200, {"kind": "echo", "text": ""})
    if body.get("silent_ok"):
        # Home already ran this screen action itself (instant JS fast path) and showed its own line:
        # record it, keep the session warm, but never run it twice, ask again, or speak a second "Done".
        h.face.touch_session()
        return h._send(200, {"kind": "fast", "text": text})
    rid, t0 = uuid.uuid4().hex[:8], time.time()
    _remember_line("you", text)
    h.face.begin_reply(rid, text)
    from troupe.alex import nav
    hit = nav.screen_for(text)
    if hit and (hit[1] or h.face.screen not in ("", "home") or not h.face.home_open()["open"]):
        h.face.pending_confirm = None
        h.face.touch_session()
        h.face.goto(hit[0])
        line = "Coming back." if hit[0] == "home" else "Opening it."
        h.face.narrate(line, "ALEX")
        return h._send(200, {"kind": "goto", "screen": hit[0], "text": line})
    ans = intents.answer(text)
    if ans:
        return h._send(200, answer_pending(h, ans))
    res = intents.route(text, body.get("focus"))
    if not isinstance(res, dict):
        res = {"kind": "unknown"}
    h.face.pending_confirm = None          # a new command replaces any held question
    h.face.touch_session()
    conf = float(res.get("confidence", 1.0))
    unsure = res.get("kind") in ("skill", "ui") and conf < intents.ACT_NOW
    if ambient and (unsure or (res.get("kind") in ("brain", "unknown") and not res.get("request", True))):
        return h._send(200, {"kind": "unclear", "confidence": conf, "text": ""})     # talk in the room: stay quiet
    if res.get("kind") in ("skill", "ui") and conf < intents.ACT_NOW:
        # Unsure: never act. Ask first, hold one pending action for 20 s.
        h.face.pending_confirm = {"res": res, "text": text, "expires": time.time() + CONFIRM_S}
        line = f"I think you want me to {res.get('action_label') or 'do that'}. Say yes and I'll do it."
        h.face.narrate(line, "ALEX")
        return h._send(200, {"kind": "confirm", "confidence": conf, "action_label": res.get("action_label"), "text": line})
    if res.get("kind") in ("brain", "unknown") and not res.get("request", True):
        line = h.face.fallback_line("Sorry, I didn't catch that. Try 'Alex, refresh the news'.")
        return h._send(200, {"kind": "unclear", "confidence": conf, "text": line})
    h._send(200, execute_say(h, res, text, rid, t0))


def _on_home(face, cmd, summary):
    def work():
        deadline = time.time() + 12.0
        while not (face.home_open()["open"] and face.screen in ("", "home")) and time.time() < deadline:
            time.sleep(0.3)
        time.sleep(2.0)                  # let the widgets connect before they are told what to do
        face.alex_event("ui_command", cmd, summary)
    face.goto("home")
    threading.Thread(target=work, daemon=True).start()


@route("POST", "/api/alex/doze")
def r_alex_doze(h):
    """A call began or the screen locked: go to sleep without a word."""
    was = h.face.session_awake()
    h.face.alex_session["state"] = "asleep"
    if was:
        h.face.alex_event("alex_state", {"state": "idle", "text": "Sleeping"}, "ALEX dozed off")
    h._send(200, {"ok": True, "slept": was})


@route("POST", "/api/alex/screen")
def r_alex_screen(h):
    screen = str(h._body().get("screen") or "")
    h.face.screen = screen if screen in ("home", "desk", "control", "cosmos", "guide", "live") else ""
    h._send(200, {"ok": True, "screen": h.face.screen})


@route("POST", "/api/alex/goto")
def r_alex_goto(h):
    screen = str(h._body().get("screen") or "")
    if screen not in ("home", "desk", "control", "cosmos", "guide", "live"):
        raise ApiError(400, "screen must be home|desk|control|cosmos|guide|live")
    h.face.goto(screen)
    h._send(200, {"ok": True, "screen": screen})


def answer_pending(h, ans):
    """yes / no to a held "I think you want me to..." question. Only local news/weather/screen actions are ever
    held here; big-work and requires_tap items are never released by voice (they need the on-screen tap)."""
    pend = getattr(h.face, "pending_confirm", None)
    h.face.pending_confirm = None
    if not pend or time.time() > pend["expires"]:
        line = h.face.fallback_line("Nothing pending.")
        return {"kind": "none_pending", "text": line}
    if ans == "no":
        return {"kind": "cancelled", "text": h.face.fallback_line("Okay, cancelled.")}
    res = pend["res"]
    cmd = res.get("command") if isinstance(res.get("command"), dict) else {}
    if res.get("requires_tap") or cmd.get("requires_tap"):
        return {"kind": "needs_tap", "text": h.face.fallback_line("That needs your tap on screen.")}
    return execute_say(h, res, pend["text"])


def execute_say(h, res, text, rid=None, t0=None):
    """Run one routed line: action + immediate spoken/visible acknowledgement. Returns the response dict."""
    if res.get("kind") == "skill":
        return h.face.run_skill(res)
    if res.get("kind") == "ui" and isinstance(res.get("command"), dict):
        cmd = res["command"]
        summary = f"{cmd.get('action', '')} {cmd.get('target', '')}".strip()
        away = h.face.screen not in ("", "home") or (h.face.order_open() and not h.face.home_open()["open"])
        if away and cmd.get("action") != "mute":
            _on_home(h.face, cmd, summary)     # a widget order from another screen: go Home, then do it
        else:
            h.face.alex_event("ui_command", cmd, summary)
        try:
            said = h.face.ack_ui(cmd)
        except Exception:
            said = None
        if said:
            res = dict(res, **{k: v for k, v in said.items() if k in ("text", "skill")})
    elif res.get("kind") == "brain":
        # Hand over first (fast), acknowledge in parallel (seen + spoken); if the brain cannot run, say why out loud.
        h.face.reply_event("thinking")
        h.face.alex_event("alex_state", {"state": "thinking", "text": "On it…"}, "ALEX thinking")
        ack = threading.Thread(target=lambda: h.face.narrate("On it.", "ALEX", reply=False), daemon=True)
        ack.start()
        forwarded, why = False, ""
        try:
            if _alex("settings", "A.L.E.X settings").is_on("brain"):
                brain = _alex("brain", "A.L.E.X brain")
                send = getattr(brain, "forward", None) or getattr(brain, "ask", None) or getattr(brain, "say", None)
                if send:
                    if getattr(brain, "forward", None):
                        forwarded = bool(send(res.get("text") or text, reply_id=rid, t0=t0))
                    else:
                        forwarded = bool(send(res.get("text") or text))
                    why = getattr(brain, "last_error", "") or ""
            else:
                why = "the brain is switched off. Run troupe alex set brain_enabled true"
        except ApiError:
            pass
        except Exception as exc:
            why = str(exc)[:120]
        ack.join(2)
        res = dict(res, forwarded=forwarded)
        if not forwarded:
            h.face.reply_event("error", "I couldn't pass that to my brain: " + (why or "it is not available") + ".")
            res["text"] = h.face.fallback_line("I couldn't pass that to my brain: " + (why or "it is not available") + ".")
            h.face.alex_event("alex_state", {"state": "idle", "text": ""}, "ALEX idle")
    else:
        res = dict(res, kind="unknown", text=h.face.fallback_line())
    return res


@route("GET", "/api/alex/widgets")
def r_alex_widgets(h):
    h._send(200, dict(h.face.widgets))


@route("POST", "/api/alex/open")
def r_alex_open(h):
    body = h._body()
    run_id = str(body.get("run_id") or secrets.token_hex(8))[:80]
    res = h.face.wake(run_id)
    h._send(200, dict(res, ok=True, started=res["briefing"], run_id=run_id))


@route("GET", "/api/alex/home_open")
def r_alex_home_open(h):
    h._send(200, h.face.home_open())


@route("POST", "/api/alex/home_bye")
def r_alex_home_bye(h):
    """Home's pagehide beacon: forget that window at once so the next wake opens a new one."""
    cid = q1(h, "cid")
    h.face.home_seen(cid, gone=True)
    if cid:
        h.face.home_gone.add(cid[:40])
    h._send(200, {"ok": True})


# ---------- Desk Commit / Push buttons: only the user's tap on the Desk reaches these (ALEX has no tool for them) ----------
# A self-build chat may run only checks that cannot execute repo code or write files; running tests (which executes
# code the chat just edited) and everything else asks the user on the Desk.
BUILD_SAFE_TOOLS = ["Read", "Grep", "Glob", "Bash(node --check:*)", "Bash(python3 -m py_compile:*)",
                    "Bash(git status:*)", "Bash(ls:*)"]
PROTECTED_BRANCHES = ("master", "main", "prod", "production", "stage", "staging")


def _git_repo(h, cwd):
    from troupe.face import repos as repo_mod
    top = repo_mod.toplevel(cwd or "")
    if not top:
        raise ApiError(400, "not a git repo")
    return top


@route("GET", "/api/git/status")
def r_git_status(h):
    """A repo -> its status. A workspace folder (holds repos, is not one) -> the repos inside, so the user picks one."""
    from troupe.face import repos as repo_mod
    cwd = os.path.abspath(os.path.expanduser(q1(h, "cwd") or ""))
    if not os.path.isdir(cwd) and (q1(h, "cwd") or "").strip():    # a loose name or slightly wrong path
        hits = repo_mod.resolve(q1(h, "cwd"))
        if hits and hits[0][0] >= 0.6:
            cwd = hits[0][1]
    top = repo_mod.toplevel(cwd)
    if top:
        return h._send(200, dict(repo_mod.info(top), kind="repo", protected=PROTECTED_BRANCHES))
    if not os.path.isdir(cwd):
        raise ApiError(400, "folder not found")
    kids = [r for r in repo_mod.scan(extra=[os.path.join(cwd, d) for d in os.listdir(cwd)
                                           if os.path.isdir(os.path.join(cwd, d))]) if r.startswith(cwd.rstrip("/") + "/")]
    if not kids:
        raise ApiError(400, "not a git repo, and no repos inside it")
    h._send(200, {"kind": "folder", "path": cwd, "name": os.path.basename(cwd),
                  "repos": [{k: v for k, v in repo_mod.info(k, 1).items() if k in ("path", "name", "branch", "changed", "ahead")}
                            for k in kids[:20]]})


def _git_run(top, *args, timeout=60):
    p = subprocess.run(["git", "-C", top, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    return p.returncode, p.stdout.decode("utf-8", "replace")[-4000:]


@route("POST", "/api/git/commit")
def r_git_commit(h):
    b = h._body()
    if b.get("via") != "desk-tap":
        raise ApiError(403, "commit only from the Desk button")
    top = _git_repo(h, b.get("cwd"))
    msg = str(b.get("message") or "").strip()
    files = [str(f) for f in (b.get("files") or []) if str(f).strip()]
    if not msg or not files:
        raise ApiError(400, "pick files and write a message")
    code, out = _git_run(top, "add", "--", *files)
    if code == 0:
        code, out = _git_run(top, "commit", "-m", msg, "--", *files)
    h._send(200 if code == 0 else 409, {"ok": code == 0, "output": out})


@route("POST", "/api/git/push")
def r_git_push(h):
    from troupe.face import repos as repo_mod
    b = h._body()
    if b.get("via") != "desk-tap":
        raise ApiError(403, "push only from the Desk button")
    top = _git_repo(h, b.get("cwd"))
    branch = repo_mod.info(top)["branch"]
    if branch in PROTECTED_BRANCHES or branch.startswith(("release", "hotfix/prod")):
        raise ApiError(409, f"'{branch}' is protected: push it from the terminal so the stage guard runs")
    code, out = _git_run(top, "push", "-u", "origin", "HEAD", timeout=120)
    h._send(200 if code == 0 else 409, {"ok": code == 0, "output": out, "branch": branch})


@route("GET", "/api/alex/trackers")
def r_alex_trackers(h):
    from troupe.face import trackers
    h._send(200, {"items": trackers.public()})


@route("POST", "/api/alex/trackers")
def r_alex_trackers_do(h):
    """{action: create|update|delete|check, ...} — ALEX's tools and the Home widget buttons."""
    from troupe.face import trackers
    b, face = h._body(), h.face
    act = b.get("action")
    if act == "create":
        try:
            t, new = trackers.create(b.get("name"), b.get("goal"), b.get("context"), b.get("interval_h"), b.get("model"))
        except ValueError as exc:
            raise ApiError(400, str(exc))
        run = face.tracker_run(t["id"], reason="created") if new and b.get("check_now", True) else {}
        face.trackers_push()
        return h._send(200, {"ok": True, "created": new, "tracker": trackers.public([t])[0], "check": run})
    if act == "update":
        t = trackers.update(b.get("ref") or b.get("id") or b.get("name"), **{k: b.get(k) for k in
                            ("name", "goal", "context", "interval_h", "model", "paused")})
        face.trackers_push()
        return h._send(200 if t else 404, {"ok": bool(t)})
    if act == "delete":
        ok = trackers.delete(b.get("ref") or b.get("id") or b.get("name"))
        face.trackers_push()
        return h._send(200 if ok else 404, {"ok": ok})
    if act == "check":
        return h._send(200, face.tracker_run(b.get("ref") or b.get("id") or None, force=bool(b.get("all")), reason="asked"))
    raise ApiError(400, "action must be create|update|delete|check")


@route("POST", "/api/alex/build")
def r_alex_build(h):
    b = h._body()
    if not str(b.get("request") or "").strip():
        raise ApiError(400, "request is required")
    h._send(200, h.face.alex_build(b.get("request"), b.get("model")))


@route("POST", "/api/alex/model")
def r_alex_model(h):
    b = h._body()
    h._send(200, h.face.alex_set_model(b.get("target"), b.get("model")))


@route("GET", "/api/alex/agents")
def r_alex_agents(h):
    h._send(200, h.face.alex_agents())


@route("POST", "/api/alex/ask")
def r_alex_ask(h):
    b = h._body()
    if not isinstance(b, dict):
        raise ApiError(400, "body must be an object")
    h._send(200, h.face.alex_ask(b.get("text"), b.get("chat_id") or None, b.get("session") or None,
                                 b.get("repo") or None, b.get("model") or None, b.get("wait_s", 40), b.get("title") or ""))


@route("GET", "/api/alex/repos")
def r_alex_repos(h):
    from troupe.face import repos as repo_mod
    q = q1(h, "q")
    extra = h.face.index.recent_cwds() if hasattr(h.face.index, "recent_cwds") else ()
    all_repos = repo_mod.scan(extra=extra)
    if not q:
        return h._send(200, {"repos": all_repos})
    hits = repo_mod.resolve(q, repo_mod.places(all_repos))
    best = repo_mod.info(hits[0][1]) if hits and hits[0][0] >= 0.6 else None
    ambiguous = len(hits) > 1 and hits[1][0] > hits[0][0] - 0.01
    h._send(200, {"query": q, "matches": [{"score": sc, "path": p} for sc, p in hits], "best": best,
                  "ambiguous": ambiguous})


@route("GET", "/api/alex/widgets_status")
def r_alex_widgets_status(h):
    h._send(200, h.face.widgets_status())


# ----- sessions on this machine, the Live screen, and restarting -----
def _find_session(roster, ref):
    """A session by id, id prefix, or repo name; None when nothing or more than one open session fits."""
    ref = str(ref or "").strip()
    for test in (lambda r: r["session"] == ref,
                 lambda r: len(ref) >= 6 and r["session"].startswith(ref),
                 lambda r: r["open"] and ref.lower() in r["repo"].lower()):
        hits = [r for r in roster if ref and test(r)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None
    return None


@route("GET", "/api/alex/sessions")
def r_alex_sessions(h):
    from troupe.alex import peers
    h._send(200, {"ok": True, "sessions": peers.roster()[:30],
                  "note": _consent_off("sessions")["off"] if _consent_off("sessions") else
                  "Only sessions started after you allowed this appear here; see agents_list for older ones."})


@route("POST", "/api/alex/session_send")
def r_alex_session_send(h):
    from troupe.alex import peers
    body, face = h._body(), h.face
    text, ref = str(body.get("text") or "").strip(), str(body.get("session") or "").strip()
    if not text or not ref:
        raise ApiError(400, "session and text are required")
    if _consent_off("sessions"):
        return h._send(200, _consent_off("sessions"))
    row = _find_session(peers.roster(), ref)
    sid = row["session"] if row else ref
    mgr = face.manager("claude")
    for cid, chat in list(mgr.chats.items()):
        if chat.get("session_id") == sid:
            return h._send(200, face.alex_ask(text, chat_id=cid))
    if not body.get("copy"):
        if row and row["open"]:
            if _off_limits(row["cwd"]):
                return h._send(200, {"ok": False, "error": "that session is in an off-limits folder: ALEX "
                                     "reads it but does not give it orders"})
            peers.queue(sid, text)
            when = "when its current step ends" if row["state"] == "working" else \
                "the next time you type there; an idle window cannot be typed into"
            return h._send(200, {"ok": True, "queued": True, "repo": row["repo"], "text": f"It will read this {when}. "
                                 "Pass copy=true to run a copy of that session right now instead."})
        if not row and sess.running_owner(sid) == "external":
            return h._send(200, {"ok": False, "error": "that session started before ALEX could listen to it; "
                                 "pass copy=true to work in a copy of it"})
    h._send(200, face.alex_ask(text, session=sid))


@route("GET", "/api/alex/session_read")
def r_alex_session_read(h):
    from troupe.alex import peers
    ref = q1(h, "session")
    row = _find_session(peers.roster(), ref)
    data = sess.transcript(h.face.index, "claude", row["session"] if row else ref)
    if data is None:
        return h._send(200, {"ok": False, "error": "no such session"})
    last = max(1, min(int(q1(h, "last") or 8), 30))
    msgs = [{"role": m.get("role"), "text": clip(m.get("text") or "", 700)}
            for m in data.get("messages", []) if m.get("text") and m.get("kind") != "thinking"]
    h._send(200, {"ok": True, "messages": msgs[-last:]})


@route("GET", "/api/alex/live")
def r_alex_live(h):
    from troupe.alex import live
    face = h.face
    if q1(h, "page"):
        face.live_seen = time.time()
    agents = face.alex_agents(recent_sessions=False)
    h._send(200, dict(live.view(), ok=True, chats=agents["live_chats"], jobs=agents["jobs"],
                      waiting=agents["waiting_on_user"], state=face.alex_session.get("state")))


@route("POST", "/api/alex/show_live")
def r_alex_show_live(h):
    from troupe.face import launch
    h._body()
    face = h.face
    if time.time() - face.live_seen < 6:
        return h._send(200, {"ok": True, "text": "The Live screen is already open."})
    cmd = launch.browser_command(f"http://{face.host}:{face.port}/live?t={face.token}")
    if not cmd:
        return h._send(200, {"ok": False, "error": "no browser found"})
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=launch.desktop_environment())
    face.live_seen = time.time()
    h._send(200, {"ok": True, "text": "Opening the Live screen."})


@route("POST", "/api/alex/restart")
def r_alex_restart(h):
    from troupe.alex import reboot
    if _consent_off("self_edit"):
        return h._send(200, _consent_off("self_edit"))
    body, face = h._body(), h.face
    agents = face.alex_agents()
    cut = [{"session": c["session"], "repo": c["repo"]} for c in agents["live_chats"] if c["busy"]]
    h._send(200, reboot.request(body.get("reason") or "asked by the user", body.get("next_step"), cut,
                                undo=bool(body.get("undo"))))


@route("POST", "/api/alex/brain_start")
def r_alex_brain_start(h):
    from troupe.alex import brain
    ok = brain.ensure_running()
    h._send(200, {"ok": ok, "error": "" if ok else brain.last_error})


@route("POST", "/api/alex/system_note")
def r_alex_system_note(h):
    from troupe.alex import brain
    text = str(h._body().get("text") or "").strip()
    if not text:
        raise ApiError(400, "text is required")
    ok = brain.forward(text, sender="system")
    h._send(200, {"ok": ok, "error": "" if ok else brain.last_error})


@route("GET", "/api/alex/jobs")
def r_alex_jobs(h):
    h._send(200, {"jobs": h.face.job_list()})


@route("POST", "/api/alex/job")
def r_alex_job(h):
    """The front desk (via the start_job MCP tool) hands big work to a background heavy worker."""
    body = h._body()
    if not isinstance(body, dict) or not str(body.get("brief") or "").strip():
        raise ApiError(400, "title and brief are required")
    cwd = str(body.get("cwd") or "").strip() or None
    if cwd and not os.path.isdir(os.path.expanduser(cwd)):
        raise ApiError(400, "cwd is not a directory")
    h._send(200, h.face.start_job(body.get("title"), body.get("brief"), os.path.expanduser(cwd) if cwd else None))


@route("GET", "/api/alex/tts")
def r_alex_tts(h):
    """One spoken chunk as WAV, from the warm local voice model (no network, no tokens)."""
    from troupe.alex import voice
    text = q1(h, "text").strip()
    if not text or len(text) > 600:
        raise ApiError(400, "text must be 1 to 600 characters")
    pcm = voice.synthesize(text)
    if not pcm:
        raise ApiError(503, "local voice is unavailable")
    h._send(200, voice.wav_bytes(pcm), "audio/wav")


@route("POST", "/api/alex/voice_state")
def r_alex_voice_state(h):
    """Home reports its own playback so the listener and the follow-up window know ALEX is talking."""
    from troupe.alex import voice
    body = h._body()
    playing = bool(body.get("playing"))
    token = "home-" + str(body.get("id") or "x")[:40]
    if playing:
        voice._mark_playing(token, str(body.get("text") or "")[:200])
        h.face.alex_event("alex_state", {"state": "speaking", "text": ""}, "ALEX speaking", persist=False)
    else:
        voice._clear_playing(token)
        h.face.alex_event("alex_state", {"state": "idle", "text": ""}, "ALEX done speaking", persist=False)
    h._send(200, {"ok": True})


@route("POST", "/api/alex/hush")
def r_alex_hush(h):
    h.face.hush()
    h.face.touch_session()
    h._send(200, {"ok": True})


@route("POST", "/api/alex/approve")
def r_alex_approve(h):
    """Big-work release: only an on-screen tap; voice, the brain and ALEX itself can never approve."""
    body = h._body()
    if not isinstance(body, dict):
        raise ApiError(400, "body must be an object")
    if str(body.get("via") or "").lower() in SYS_PROXY:
        raise ApiError(403, "needs an on-screen tap")
    nid = str(body.get("id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", nid):
        raise ApiError(400, "id is required")
    brain = _alex("brain", "A.L.E.X brain")
    deny = str(body.get("decision") or "approve").lower() == "deny"
    if nid in h.face.held_jobs:
        h.face.release_job(nid, deny)
        return h._send(200, {"ok": True, "id": nid, "decision": "deny" if deny else "approve", "job": True})
    from troupe import bus
    bus.send("tap", brain.AGENT, (brain.DENY_PREFIX if deny else brain.APPROVE_PREFIX) + nid)
    h._send(200, {"ok": True, "id": nid, "decision": "deny" if deny else "approve"})


@route("POST", "/api/alex/refresh")
def r_alex_refresh(h):
    widget = str(h._body().get("widget") or "").lower()
    if widget not in ("weather", "news"):
        raise ApiError(400, "widget must be weather or news")
    h._send(200, {"ok": h.face.refresh_widget(widget)})


@route("GET", "/api/alex/spending")
def r_alex_spending(h):
    from troupe.alex import spending
    h._send(200, spending.summary())


@route("GET", "/api/guide")
def r_guide(h):
    from troupe.alex import voice
    from troupe.face import guide_content
    data = guide_content.document()
    data["capabilities"] = {"claude_available": bool(find_claude and find_claude(h.face.settings)),
                            "local_voice_available": voice.available()}
    h._send(200, data)


@route("GET", "/api/guide/knowledge")
def r_guide_knowledge(h):
    from troupe.face import guide
    h._send(200, guide.knowledge())


@route("POST", "/api/guide/ask")
def r_guide_ask(h):
    from troupe.face import guide
    body = h._body()
    if not isinstance(body, dict):
        raise ApiError(400, "question body must be an object")
    try:
        row = guide.ask(body.get("question"), body.get("selection"), body.get("source_path"))
    except ValueError as exc:
        raise ApiError(400, str(exc)) from exc
    h._send(200, row)


@route("POST", r"/api/guide/knowledge/([a-f0-9]{32})/ai")
def r_guide_ai(h, item_id):
    from troupe.face import guide
    try:
        row = guide.enrich(item_id)
    except KeyError as exc:
        raise ApiError(404, "guide answer not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise ApiError(504, "Claude answer timed out after 90 seconds") from exc
    except RuntimeError as exc:
        raise ApiError(503, str(exc)) from exc
    h._send(200, row)


@route("POST", r"/api/guide/knowledge/([a-f0-9]{32})/delete")
def r_guide_delete(h, item_id):
    from troupe.face import guide
    if not guide.remove(item_id):
        raise ApiError(404, "guide answer not found")
    h._send(200, {"ok": True})


@route("GET", "/api/guide/source")
def r_guide_source(h):
    from troupe.face import guide
    try:
        h._send(200, guide.source(q1(h, "path")))
    except (ValueError, OSError) as exc:
        raise ApiError(400, str(exc)) from exc


@route("POST", "/api/guide/speak")
def r_guide_speak(h):
    from troupe.alex import voice
    body = h._body()
    if not isinstance(body, dict):
        raise ApiError(400, "speech body must be an object")
    text = str(body.get("text") or "").strip()
    if not text or len(text) > 4500:
        raise ApiError(400, "read-aloud text must be 1 to 4,500 characters")
    if not voice.speak(text):
        raise ApiError(503, "local speech engine is unavailable")
    h._send(200, {"ok": True})


@route("POST", "/api/guide/speak/stop")
def r_guide_speak_stop(h):
    from troupe.alex import voice
    voice.stop()
    h._send(200, {"ok": True})


@route("POST", "/api/alex/event")
def r_alex_event(h):
    body = h._body()
    kind = body.get("kind")
    if kind not in ALEX_KINDS:
        raise ApiError(400, "kind must be one of " + "|".join(ALEX_KINDS))
    data = body.get("data") if isinstance(body.get("data"), dict) else {k: v for k, v in body.items() if k != "kind"}
    if kind == "alex_state" and body.get("source") == "home" and data.get("state") in ("muted", "idle"):
        mod = _alex("settings", "A.L.E.X settings")
        mod.set_value("muted", data["state"] == "muted")
    ev = h.face.alex_event(kind, data, str(body.get("summary") or ""), persist=kind != "sys_sample")
    if kind == "transcript" and body.get("source") == "alex" and data.get("who") == "alex" \
            and data.get("final") and str(data.get("text") or "").strip():
        # the brain's answer: show it on Home and speak it with the same voice as the local skills
        since = h.face.reply_started      # a reply to a request made before the last "stop" stays silent
        threading.Thread(target=lambda: h.face.narrate(str(data["text"]).strip()[:6000], "ALEX", reply=False,
                                                       since=since), daemon=True).start()
    h._send(200, {"ok": True, "id": ev["id"]})


# ---------- CLI ----------
def run(argv=None):
    args = list(argv or [])
    if args and args[0] == "serve":
        args = args[1:]
    ap = argparse.ArgumentParser(prog="troupe face serve")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-open", action="store_true", help="do not open the app window")
    ap.add_argument("--no-background", action="store_true", help="do not poll `claude agents`")
    ap.add_argument("--no-backfill", action="store_true", help="emit existing transcript history at start")
    opts = ap.parse_args(args)
    try:
        face = FaceServer(port=opts.port, background=not opts.no_background, backfill=not opts.no_backfill)
    except OSError as exc:
        print(f"troupe face: cannot listen on {HOST}:{opts.port}: {exc}", file=sys.stderr)
        return 1
    pid_file = os.path.join(paths.troupe_home(), "face.pid")
    with open(pid_file, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    done = threading.Event()

    def bye(*_):
        done.set()
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    face.start()
    print(f"troupe face: http://{HOST}:{face.port}/ (token in {token_path()})", flush=True)
    if not opts.no_open:
        try:
            from troupe import osal
            from troupe.face import launch
            cmd = launch.browser_command(f"http://{HOST}:{face.port}/?t={face.token}")
            if cmd:
                subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 **osal.detach_kwargs())
            else:
                osal.open_url(f"http://{HOST}:{face.port}/?t={face.token}")
        except Exception:
            pass
    try:
        while not done.wait(0.5):
            pass
    finally:
        face.stop()
        try:
            os.remove(pid_file)
        except OSError:
            pass
    return 0
