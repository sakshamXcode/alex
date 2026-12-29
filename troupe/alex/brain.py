"""`troupe alex brain`: one selected subscription CLI or API provider, started on demand.

Text arrives from the Face server (POST /api/alex/say) through the troupe bus: the server calls
`forward(text)`, which sends a bus message to the agent "alex"; this process polls that inbox.
Usage is recorded per local user. Zero daily_token_cap means no hard cap.
Big work (swarm/research/multi-worker, or an estimate over big_work_tokens) waits for the user's tap.
"""
import json
import re
import socket
import uuid
import os
import subprocess
import sys
import threading
import time

from .. import bus, osal, paths
from ..face import claude_chat
from . import continuity, providers, reboot, spending, tools_mcp

AGENT = "alex"
POLL_SECONDS = 1.0
ALEX_MD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ALEX.md")
_start_lock = threading.Lock()


def _pid_path():
    return os.path.join(paths.alex_dir(), "brain.pid")


def _log_path():
    return os.path.join(paths.alex_dir(), "brain.log")


def _is_brain_argv(argv):
    """True only for `<python> -m troupe alex brain`: exact argv, never free text (see face/launch._is_face_server)."""
    return bool(argv) and os.path.basename(argv[0]).startswith("python") and argv[1:5] == ["-m", "troupe", "alex", "brain"]


def _is_brain_pid(pid, proc_root="/proc"):
    """The pid is alive, ours, and really a brain process (a reused pid number does not count)."""
    if osal.OS != "linux":
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False
        return any(p["pid"] == pid for p in osal.own_processes()) and _is_brain_argv(osal.process_argv(pid))
    try:
        pid = int(pid)
        if os.stat(os.path.join(proc_root, str(pid))).st_uid != os.getuid():
            return False
        with open(os.path.join(proc_root, str(pid), "cmdline"), "rb") as fh:
            argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
    except (OSError, ValueError):
        return False
    return _is_brain_argv(argv)


def _log_tail(n=300):
    try:
        with open(_log_path(), encoding="utf-8", errors="replace") as fh:
            tail = fh.read()[-n:].strip().splitlines()
        return tail[-1] if tail else ""
    except OSError:
        return ""


last_error = ""         # why the brain is not running (spoken to the user when forward() is False)


def restart(delay=15.0):
    """Stop the brain (after `delay`, so the reply that asked for it is spoken first) and start a fresh one, which
    picks up new settings such as the front-desk model."""
    import signal
    time.sleep(max(0.0, delay))
    try:
        with open(_pid_path(), encoding="utf-8") as fh:
            pid = fh.read().strip()
        if _is_brain_pid(pid):
            os.kill(int(pid), signal.SIGTERM)
            for _ in range(30):
                if not _is_brain_pid(pid):
                    break
                time.sleep(0.1)
    except (OSError, ValueError):
        pass
    return ensure_running()


def ensure_running(settle=0.6):
    """True when a live brain process exists (started now if needed). On False, `last_error` says why.
    The brain is spawned by the Face server, so it shares the troupe-face service cgroup: a service restart
    kills it, and the next forward() simply starts a fresh one (the pid file is checked by argv, not just kill 0)."""
    global last_error
    from . import settings
    if not settings.is_on("brain"):
        last_error = "the brain is switched off. Run troupe alex set brain_enabled true"
        return False
    with _start_lock:
        try:
            with open(_pid_path(), encoding="utf-8") as fh:
                if _is_brain_pid(fh.read().strip()):
                    last_error = ""
                    return True
        except OSError:
            pass
        env = dict(os.environ, PYTHONPATH=os.path.dirname(paths.PACKAGE_DIR))
        try:
            os.makedirs(paths.alex_dir(), exist_ok=True)
            log = open(_log_path(), "ab")
            log.write(f"\n--- brain start {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
            log.flush()
            proc = subprocess.Popen([osal.python_exe(windowless=True), "-m", "troupe", "alex", "brain"],
                                    env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=log, **osal.detach_kwargs())
            log.close()
        except OSError as exc:
            last_error = f"I could not start the brain: {exc}"
            return False
        with open(_pid_path(), "w", encoding="utf-8") as fh:
            fh.write(str(proc.pid))
        time.sleep(settle)          # an instant crash (bad CLI, no login) shows up here
        if proc.poll() is not None:
            last_error = "the brain exited at start" + (f": {_log_tail()}" if _log_tail() else f" (see {_log_path()})")
            return False
        last_error = ""
        return True


REPLY_PREFIX = "ALEX_REPLY "      # body "ALEX_REPLY <reply id> <epoch t0>\n<text>": lets the reply events carry the id


def pack(text, reply_id=None, t0=None):
    if not reply_id:
        return str(text)
    return f"{REPLY_PREFIX}{reply_id} {t0 or time.time():.3f}\n{text}"


def unpack(body):
    """(text, reply_id, t0) from a bus body; plain text gives (body, None, None)."""
    if body.startswith(REPLY_PREFIX) and "\n" in body:
        head, text = body.split("\n", 1)
        parts = head[len(REPLY_PREFIX):].split()
        try:
            return text, parts[0], float(parts[1])
        except (IndexError, ValueError):
            return text, None, None
    return body, None, None


def _sock_path():
    return os.path.join(paths.alex_dir(), "brain.sock")


def nudge():
    """Wake the brain loop at once (unix datagram); a lost nudge only costs the 1 s fallback poll."""
    if not hasattr(socket, "AF_UNIX"):      # Windows: the poll is all there is
        return False
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        s.sendto(b"x", _sock_path())
        s.close()
        return True
    except OSError:
        return False


def forward(text, sender="face", reply_id=None, t0=None):
    """Called by the server for brain-bound text. False means not delivered; `last_error` says why."""
    global last_error
    if not ensure_running():
        return False
    if not bus.send(sender, AGENT, pack(text, reply_id, t0)):
        last_error = "I could not hand that to the brain"
        return False
    nudge()
    return True


def tell(text, post=None):
    """Put one line in ALEX's mouth: the Face shows it on Home and speaks it (transcript from who=alex)."""
    (post or tools_mcp.post_event)("transcript", str(text)[:200], text=str(text), final=True, who="alex")


BIG_WORK_WORDS = re.compile(r"\b(swarm|deep research|research|multi[- ]?worker|workers?|army|task force)\b", re.I)
TYPICAL_WORKER_TOKENS = 30000
APPROVE_PREFIX = "ALEX_APPROVE "      # bus body sent by sender "tap" only (typed/voice text can never approve): "ALEX_APPROVE <id>" / "ALEX_DENY <id>"
DENY_PREFIX = "ALEX_DENY "


def estimate_tokens(text, max_workers=3):
    """Prompt size plus planned workers x typical tokens. A rough guess, only used to ask first."""
    text = str(text)
    est = len(text) // 4
    if BIG_WORK_WORDS.search(text):
        found = re.search(r"\b(\d{1,3})\s+(?:\w+\s+)?workers?\b", text, re.I)
        workers = int(found.group(1)) if found else int(max_workers or 1)
        est += workers * TYPICAL_WORKER_TOKENS
    return est


def tokens_from_usage(usage):
    c = spending._counts(usage)
    return c["input_tokens"] + c["output_tokens"] + c["cache_creation_tokens"]


class TokenMeter:
    """Tokens used today (local date), persisted in ~/.troupe/alex/tokens.json."""

    def __init__(self, cap=0, path=None, today=None):
        self.cap = int(cap or 0)
        self.path = path or os.path.join(paths.troupe_home(), "alex", "tokens.json")
        self.today = today or (lambda: time.strftime("%Y-%m-%d"))
        self.used = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return int(data.get("used", 0)) if data.get("date") == self.today() else 0
        except (OSError, ValueError, AttributeError):
            return 0

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"date": self.today(), "used": self.used}, fh)

    def add(self, usage):
        self.used = self._load() + tokens_from_usage(usage)
        self._save()
        return self.used

    def reached(self):
        """True once today's use meets the cap (never true without a cap)."""
        return self.cap > 0 and self._load() >= self.cap


class Hub:
    """The hub ClaudeChat emits to: shows ALEX on the Home widget, streams `reply` events and meters tokens."""
    STREAM_GAP = 0.12            # seconds between streamed text posts (first one goes out at once)

    def __init__(self, meter, on_cap, post=None, provider="claude"):
        self.meter, self.on_cap = meter, on_cap
        self.post = post or tools_mcp.post_event
        self.provider = provider
        self._last_usage = None
        self.on_turn = None          # called with (session id, turn data) when a turn ends
        self.rid, self.turn, self.stream, self.errored, self._last_post = "", [], "", False, 0.0

    def begin(self, rid=None, text="", announce=False):
        """Start tracking one reply. The Face already posted heard/thinking when it supplied the id."""
        self.rid, self.turn, self.stream, self.errored, self._last_post = rid or uuid.uuid4().hex[:8], [], "", False, 0.0
        if announce:
            self.reply("heard", text)
            self.reply("thinking")

    def reply(self, stage, text="", **extra):
        self.post("reply", stage, id=self.rid, stage=stage, text=text, **extra)

    def _so_far(self):
        return "\n".join(self.turn + ([self.stream] if self.stream else []))

    def emit(self, event):
        kind, data = event.get("kind"), event.get("data") or {}
        if kind == "chat_delta" and data.get("part") == "text" and data.get("text"):
            self.stream += data["text"]
            now = time.time()
            if now - self._last_post >= self.STREAM_GAP or not self._last_post:
                self._last_post = now
                self.reply("text", self._so_far(), delta=data["text"])
        elif kind == "chat_message" and data.get("role") == "assistant" and data.get("part") != "thinking":
            text = data.get("text", "")
            self.turn.append(text)
            self.stream = ""
            self.reply("text", self._so_far())
            self.post("transcript", event.get("summary", ""), text=text, final=True, who="alex")
        elif kind == "tool":
            self.post("alex_state", event.get("summary", ""), state="thinking", text=event.get("summary", ""))
        elif kind == "error":
            self.errored = True
            self.reply("error", str(event.get("summary") or "unknown error")[:200])
            self.post("transcript", event.get("summary", ""), final=True, who="alex",
                      text="I hit a problem: " + str(event.get("summary") or "unknown error")[:160])
            self.post("alex_state", event.get("summary", ""), state="idle", text=event.get("summary", ""))
        elif kind == "session_update" and isinstance(data.get("token_usage"), dict):
            self._last_usage = data["token_usage"]
        elif kind == "turn_end":
            usage = data.get("usage") or self._last_usage
            self._last_usage = None
            spending.record(self.provider, usage or {}, data.get("cost_usd"), session=event.get("session", ""))
            if usage:
                self.meter.add(usage)
            if self.on_turn:
                self.on_turn(event.get("session", ""), data)
            if not self.errored:
                self.reply("done", self._so_far() or str(data.get("result") or ""))
            self.post("alex_state", "", state="idle", text="", tokens_today=self.meter.used, cap=self.meter.cap)
            if self.meter.reached():
                self.on_cap()
        return event


WEB_TOOLS = ("WebSearch", "WebFetch")
HANDS_ON_TOOLS = ("Read", "Grep", "Glob", "Edit", "Write", "Bash") + (("PowerShell",) if osal.OS == "windows" else ())


def brain_tools(cfg=None):
    from . import settings as alex_settings
    return (HANDS_ON_TOOLS if alex_settings.consented(cfg, "hands_on") else ()) + WEB_TOOLS


class AlexChat(claude_chat.ClaudeChat):
    """ClaudeChat plus ALEX.md and the alex MCP server (the base class only knows the approval server)."""

    def __init__(self, hub, settings=None, system_prompt=""):
        super().__init__(hub, settings)
        self.system_prompt = system_prompt

    def send(self, chat_id, text, *a, **k):
        # Give the front desk local facts up front so it answers instead of looking them up.
        try:
            from . import settings as alex_settings
            cfg = alex_settings.load()
        except Exception:
            cfg = {}
        return super().send(chat_id, context_line(cfg) + str(text), *a, **k)

    def _args(self, chat):
        args = super()._args(chat)
        # Run as a module (relative imports) with the package root on PYTHONPATH.
        root = os.path.dirname(paths.PACKAGE_DIR)
        cfg = {"mcpServers": {"alex": {"command": sys.executable,
                                       "args": ["-m", "troupe.alex.tools_mcp"],
                                       "env": {"PYTHONPATH": root}}}}
        args += ["--mcp-config", json.dumps(cfg)]
        # Only what setup allowed, and all of it pre-approved, so voice never stalls on a prompt nobody sees. With
        # consent_hands_on ALEX reads, edits and runs commands itself for quick work, and rails.py (chat opt "guard")
        # refuses the rest; without it ALEX only talks, searches the web and uses its own tools.
        tools = brain_tools()
        args += ["--tools", ",".join(tools), "--allowedTools", "mcp__alex", *tools]
        if self.system_prompt:
            args += ["--append-system-prompt", self.system_prompt]
        return args


def context_line(settings):
    """Local facts the front desk would otherwise try to look up with tools (and stall)."""
    tz = time.strftime("%Z")
    try:
        tz = os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1] + " (" + tz + ")"
    except (IndexError, OSError):
        pass
    city = (settings or {}).get("city") or "unknown"
    return f"[context: local time {time.strftime('%A %d %B %Y %H:%M')}, time zone {tz}, city {city}]\n"


def read_standing_orders(path=ALEX_MD, cfg=None):
    """ALEX.md with the user's configured address templated in ({user}, {address_rule}); neutral when unset."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    try:
        from . import settings as alex_settings
        cfg = alex_settings.load() if cfg is None else cfg
        name = alex_settings.address(cfg)
    except Exception:
        name = ""
    rule = (f'Address the user as "{name}".' if name else
            "Address the user directly as \"you\"; no title or name has been set (they can say \"call me ...\").")
    return text.replace("{user}", name or "the user").replace("{address_rule}", rule) \
        .replace("{repo}", os.path.dirname(paths.PACKAGE_DIR))


class Brain:
    def __init__(self, settings, chat_factory=None, meter=None, post=None, memory=None):
        self.settings = settings
        # What survives a restart. Injected chats (tests) stay memoryless unless a memory is given.
        self.memory = memory or (None if chat_factory else continuity)
        self.resumed, self.last_text = False, ""
        self.provider = providers.choose(settings)
        self.meter = meter or TokenMeter(settings.get("daily_token_cap"))
        self.post = post or tools_mcp.post_event
        self.hub = Hub(self.meter, self.stop_for_cap, self.post, self.provider)
        self.chat = (chat_factory(self.hub, {"approval_route": settings.get("approval_route") or "mcp_tool"},
                                  read_standing_orders()) if chat_factory else
                     providers.make_chat(self.provider, self.hub, settings, read_standing_orders()))
        self.chat_id = None
        self.capped = False
        self.pending = {}        # approval id -> text held until the user taps Start

    def start(self):
        """Open the one session (cwd = home). Spawns the claude child; it sits idle until text arrives."""
        mode = self.settings.get("permission_mode") or "manual"
        # Claude CLI: the fast front-desk model; other providers keep the explicit `model`.
        model = (self.settings.get("front_model") if self.provider == "claude" else None) or self.settings.get("model") or None
        extra = {}
        if isinstance(self.chat, claude_chat.ClaudeChat):
            extra["guard"] = True
            sid = self.memory.load_session() if self.memory else None
            if sid:
                extra["resume"] = sid
        self.resumed = "resume" in extra
        self.hub.on_turn = self.turn_ended
        self.chat_id = self.chat.start(os.path.expanduser("~"), model=model, mode=mode, **extra)
        return self.chat_id

    def turn_ended(self, session, data):
        """Remember the conversation; if the old one would not reopen, start a fresh one and resend."""
        if not self.memory:
            return
        if not data.get("error") and not data.get("is_error") and "exit_code" not in data:
            self.resumed = False
            self.memory.save_session(session)
        elif self.resumed and "exit_code" in data:
            self.memory.forget_session()
            old, self.chat_id = self.chat_id, None
            self.chat.close(old)
            self.start()
            if self.last_text:
                self.chat.send(self.chat_id, self.last_text)

    def stop_for_cap(self):
        if self.capped:
            return
        self.capped = True
        if self.chat_id:
            self.chat.close(self.chat_id)
        tools_mcp.notify(f"ALEX stopped: daily token cap reached ({self.meter.used}/{self.meter.cap}). "
                         "Raise daily_token_cap to continue.", level="warn")

    def say(self, text, rid=None, t0=None):
        """Hand one line of text to ALEX. Returns False (after telling the user) when capped."""
        if self.capped or self.meter.reached():
            self.stop_for_cap()
            self.post("transcript", "cap", final=True, who="alex",
                      text="I have reached today's token cap, so I can't take that. Raise daily_token_cap to continue.")
            return False
        threshold = self.settings.get("big_work_tokens")
        threshold = 100000 if threshold is None else int(threshold)
        est = estimate_tokens(text, self.settings.get("max_ai_workers") or 3)
        if threshold and est > threshold:
            self.hub.begin(rid, text, announce=not rid)
            self.hub.reply("done", "That is big work. Tap Start on screen to approve it.")
            return self.hold(text, est)
        return self.run(text, rid, t0)

    def hold(self, text, est):
        """Big work: ask the user on screen (requires_tap) and wait; nothing is sent until approved."""
        nid = uuid.uuid4().hex[:8]
        self.pending[nid] = str(text)
        note = {"id": nid, "source": "alex", "level": "warn", "requires_tap": True,
                "text": f"Start this? ~{round(est / 1000)}k tokens via {self.provider}",
                "actions": [{"label": "Start", "say": APPROVE_PREFIX + nid},
                            {"label": "Cancel", "say": DENY_PREFIX + nid}]}
        self.post("notification", note["text"], **note)
        self.post("transcript", "needs tap", final=True, who="alex",
                  text="That is big work. Tap Start on screen to approve it.")
        return False

    def approve(self, nid):
        text = self.pending.pop(nid, None)
        return self.run(text) if text is not None else False

    def deny(self, nid):
        return self.pending.pop(nid, None) is not None

    def run(self, text, rid=None, t0=None):
        self.hub.begin(rid, text, announce=not rid)
        if self.memory is continuity:
            try:
                reboot.checkpoint()          # so any self-edit in this turn can be undone
            except OSError:
                pass
        self.last_text = str(text)
        self.post("alex_state", "thinking", state="thinking", text=str(text)[:120])
        self.chat.send(self.chat_id, str(text))
        if t0:
            self.hub.reply("thinking", ms_to_claude=round((time.time() - t0) * 1000))
        return True

    def poll(self):
        """Pull forwarded text from the bus; returns how many lines were handed to ALEX."""
        n = 0
        for msg in bus.inbox(AGENT, unread_only=True):
            body = msg.get("body") or ""
            if body.startswith(APPROVE_PREFIX) and msg.get("sender") == "tap":
                n += 1 if self.approve(body[len(APPROVE_PREFIX):].strip()) else 0
            elif body.startswith(DENY_PREFIX) and msg.get("sender") == "tap":
                self.deny(body[len(DENY_PREFIX):].strip())
            elif body.startswith((APPROVE_PREFIX, DENY_PREFIX)):
                continue        # control words from anyone but the tap are ignored, never sent to the model
            elif body:
                text, rid, t0 = unpack(body)
                if self.say(text, rid, t0):
                    n += 1
        return n

    def close(self):
        if self.chat_id:
            self.chat.close(self.chat_id)
        if hasattr(self.chat, "shutdown"):
            self.chat.shutdown()


def run(argv=None):
    settings = tools_mcp.load_settings()
    if not settings.get("brain_enabled"):
        print("alex brain: off (brain_enabled is false in ~/.troupe/alex/settings.json); nothing started.")
        return 0
    os.environ["TROUPE_ALEX_BRAIN"] = "1"      # its hooks mark this session as ALEX itself
    brain = Brain(settings)
    bus.register(AGENT, brain.provider)
    try:
        brain.start()
    except BaseException as exc:
        try:
            os.unlink(_pid_path())
        except OSError:
            pass
        try:
            tell(f"My brain failed to start: {str(exc)[:140]}")
        except Exception:
            pass
        raise
    with open(_pid_path(), "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    print("alex brain: running (cwd = home)", flush=True)
    note = continuity.take_restart_note()
    if note:
        brain.run(continuity.restart_prompt(note))
    wake = None
    try:
        try:
            os.unlink(_sock_path())
        except OSError:
            pass
        if hasattr(socket, "AF_UNIX"):
            wake = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            wake.bind(_sock_path())
            wake.settimeout(POLL_SECONDS)
    except OSError:
        wake = None                     # no socket: plain polling still works
    warm_at = 0.0
    try:
        while not brain.capped:
            brain.poll()
            if time.time() - warm_at > 120:      # keep the chat child warm: it is never reaped as idle
                warm_at = time.time()
                for chat in list(getattr(brain.chat, "chats", {}).values()):
                    chat["last"] = time.time()
            if wake:
                try:
                    wake.recv(64)
                except socket.timeout:
                    pass
                except OSError:
                    time.sleep(POLL_SECONDS)
            else:
                time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        pass
    finally:
        brain.close()
        try:
            os.unlink(_sock_path())
        except OSError:
            pass
        try:
            os.unlink(_pid_path())
        except OSError:
            pass
    return 0
