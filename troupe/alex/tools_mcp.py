"""ALEX tools: a stdio MCP server (JSON-RPC 2.0, newline-delimited JSON), `troupe alex-tools`. Stdlib only.

Shared helpers live here too (face_post, load_settings, notify) so workers and the brain reuse them.
Tool names use underscores (`ui_zoom`) because Claude rejects dots in tool names; dotted names (`ui.zoom`) are
accepted on call as aliases. ALEX can only SUGGEST stops/starts (requires_tap) and never sends mail.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

from .. import bus, paths, stdio
from . import memory
from .workers import mail as mail_worker
from .workers import weather as weather_worker

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "alex", "version": "0.1.0"}
DEFAULT_FACE_URL = "http://127.0.0.1:7377"
DEFAULTS = {"brain_enabled": False, "weather_enabled": False, "news_enabled": False, "mail_route": "off",
            "daily_token_cap": 0, "max_ai_workers": 3, "lat": None, "lon": None, "city": "", "news_feeds": ["hn"]}


# ---------- shared helpers ----------
def load_settings():
    """ALEX settings (settings.py, W5); every switch OFF when the module or file is absent."""
    try:
        from . import settings
        data = settings.load()
        return dict(DEFAULTS, **(data if isinstance(data, dict) else {}))
    except Exception:
        return dict(DEFAULTS)


def face_url():
    return (os.environ.get("TROUPE_FACE_URL") or DEFAULT_FACE_URL).rstrip("/")


def _token():
    if os.environ.get("TROUPE_FACE_TOKEN"):
        return os.environ["TROUPE_FACE_TOKEN"]
    try:
        with open(os.path.join(paths.troupe_home(), "face.token"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def face_request(method, path, payload=None, timeout=5):
    """Call the local Face server with the machine token. Returns parsed JSON, or {"ok": False, "error"}."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(face_url() + path, data=data, method=method,
                                 headers={"X-Troupe-Token": _token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
        return json.loads(body) if body.strip() else {"ok": True}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"face returned {exc.code}"}
    except Exception as exc:
        return {"ok": False, "error": f"face not reachable: {exc}"}


def face_post(path, payload, timeout=5):
    return face_request("POST", path, payload, timeout)


def post_event(kind, summary="", **data):
    return face_post("/api/alex/event", {"source": "alex", "kind": kind, "summary": summary, "data": data})


def notify(text, level="info", actions=None):
    note = {"id": uuid.uuid4().hex[:8], "source": "alex", "level": level, "text": str(text), "actions": actions or []}
    res = post_event("notification", str(text)[:200], **note)
    return {"ok": res.get("ok", True) is not False, "id": note["id"]}


def requires_tap(action, what, **extra):
    """A suggestion only: the on-screen tap is the approval (voice and brain can never approve)."""
    return dict({"ok": True, "requires_tap": True, "suggested": action, "text": what}, **extra)


# ---------- tool implementations ----------
def _ui(action):
    def call(args):
        target = args.get("widget_id") or args.get("target") or args.get("kind") or ""
        rest = {k: v for k, v in args.items() if k not in ("widget_id", "target")}
        if action == "show":
            rest = {"kind": args.get("kind"), "data": args.get("data")}
            target = args.get("kind") or ""
        return face_post("/api/alex/ui", {"action": action, "target": target, "args": rest})
    return call


def _widget_items(name):
    widgets = face_request("GET", "/api/alex/widgets") or {}
    w = widgets.get(name) or {}
    return w.get("items") or (w.get("data") or {}).get("items") or [], w


def _news_headlines(args):
    """The dev-news headlines already on Home (no network call, no tokens beyond the reply)."""
    items, _ = _widget_items("news")
    n = max(1, min(int(args.get("limit") or 8), 20))
    return {"items": [{"id": it.get("id"), "title": it.get("title"), "source": it.get("source"),
                       "score": it.get("score"), "url": it.get("url")} for it in items[:n]],
            "note": "" if items else "No headlines cached yet; say 'refresh the news' or call ui_open news."}


def _widget_data(args):
    """Read what any Home widget currently shows (weather, news, agents, briefing, spending...)."""
    name = str(args.get("widget_id") or "").strip().lower()
    widgets = face_request("GET", "/api/alex/widgets") or {}
    return {"widget": name, "data": widgets.get(name) or {}} if name else {"widgets": sorted(widgets)}


def _news_deepen(args):
    if _off("launch_agents"):
        return _off("launch_agents")
    settings = load_settings()
    if not settings.get("brain_enabled"):
        return {"off": "ALEX brain is off; turn on brain_enabled to research news"}
    item_id = str(args.get("item_id") or "").strip()
    if not item_id:
        return {"ok": False, "error": "item_id required"}
    item = {}
    widgets = face_request("GET", "/api/alex/widgets")
    for it in ((widgets.get("news") or {}).get("items") or (widgets.get("news") or {}).get("data", {}).get("items") or []):
        if str(it.get("id")) == item_id:
            item = it
    title = item.get("title") or f"news item {item_id}"
    body = f"Research this dev-news story and find more on the same topic.\nTitle: {title}\nURL: {item.get('url', '')}"
    task = bus.post_task("alex", f"Research: {title}"[:120], body)
    notify(f"Research started: {title}", actions=[{"label": "Open in Desk", "target": "desk"}])
    return {"ok": True, "task_id": task["id"], "title": title}


def _gate(what):
    """None when the user consented to `what` in `alex setup`; else the standard off answer."""
    try:
        from . import settings as alex_settings
        return alex_settings.off_reason(what, load_settings())
    except Exception:
        return f"{what} is off \u2014 enable with `alex setup`"


def _off(what):
    reason = _gate(what)
    return {"off": reason} if reason else None


def _mail(args):
    if _off("mail"):
        return _off("mail")
    try:
        return mail_worker.run_once(load_settings())
    except mail_worker.NotConfigured as exc:
        return {"ok": False, "error": str(exc)}


def _mail_draft(args):
    if _off("mail"):
        return _off("mail")
    settings = load_settings()
    if settings.get("mail_route", "off") in ("off", "", None):
        return {"off": "Mail route not chosen"}
    return {"ok": False, "draft_only": True, "error": "mail drafting is not configured yet; drafts never send"}


def _weather(args):
    settings = dict(load_settings())
    city = str(args.get("city") or "").strip()
    if city:
        settings.update(city=city, lat=None, lon=None)
    return weather_worker.run_once(settings)


def _agents_list(args):
    """Live Desk chats (with last reply), recent sessions, jobs, and what is waiting on the user."""
    return face_request("GET", "/api/alex/agents", timeout=10)


def _ask(args, **fixed):
    body = {k: args.get(k) for k in ("text", "chat_id", "session", "repo", "model", "title") if args.get(k)}
    body.update(fixed)
    body["wait_s"] = 40
    return face_post("/api/alex/ask", body, timeout=110)


def _agents_ask(args):
    if _off("launch_agents"):
        return _off("launch_agents")
    if not (args.get("chat_id") or args.get("session")):
        return {"ok": False, "error": "chat_id or session required (see agents_list)"}
    return _ask(args)


def _ask_claude_code(args):
    if _off("launch_agents"):
        return _off("launch_agents")
    if not args.get("text"):
        return {"ok": False, "error": "text required"}
    return _ask(args)


def _repo_info(args):
    import urllib.parse
    q = str(args.get("query") or args.get("repo") or "").strip()
    return face_request("GET", "/api/alex/repos" + (f"?q={urllib.parse.quote(q)}" if q else ""), timeout=20)


def _trackers(action, **fixed):
    def call(args):
        if action in ("create", "check") and _off("launch_agents"):
            return _off("launch_agents")       # each tracker check runs a web-search agent session
        body = dict({k: v for k, v in args.items() if v not in (None, "")}, action=action, **fixed)
        return face_post("/api/alex/trackers", body, timeout=30)
    return call


def _tracker_list(args):
    return face_request("GET", "/api/alex/trackers", timeout=10)


def _build_feature(args):
    if _off("self_edit"):
        return _off("self_edit")
    if not str(args.get("request") or "").strip():
        return {"ok": False, "error": "request required"}
    return face_post("/api/alex/build", {"request": args["request"], "model": args.get("model")}, timeout=30)


def _set_model(args):
    return face_post("/api/alex/model", {"target": args.get("target"), "model": args.get("model")}, timeout=15)


# ALEX may change only these itself; every other setting (limits, mail route, API address/provider, mic, brain,
# news feed URLs, voice binaries, every consent_*...) needs the user's tap on screen or `alex setup`. An allow-list, so new settings start guarded.
ALEX_MAY_SET = {"name", "user_title", "currency", "city", "lat", "lon", "weather_country_code", "speech_rate", "speech_pitch", "speech_voice_type",
                "voice_engine", "kitten_voice", "kitten_speed", "greet_on", "news_enabled", "weather_enabled", "muted",
                "front_model", "heavy_model", "agent_model", "tracker_model", "build_model"}
GUARDED = {"permission_mode", "daily_token_cap", "max_ai_workers", "big_work_tokens", "large_run_threshold_tokens",
           "troupe_ram_cap_mb", "mail_route", "api_base_url", "provider", "ears_enabled", "brain_enabled", "news_feeds",
           "consent_log", "setup_done_at", "agent_bash_without_tap"}


def _settings_get(args):
    cfg = dict(load_settings())
    return {"settings": {k: v for k, v in cfg.items() if "key" not in k.lower() and "secret" not in k.lower()},
            "alex_may_set": sorted(ALEX_MAY_SET), "others_need_tap": True}


def _settings_set(args):
    key = str(args.get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "key required"}
    if key.startswith("consent_"):
        return {"ok": False, "off": "permissions change only with `alex setup`", "error": "permissions change only with `alex setup`"}
    if key not in ALEX_MAY_SET or key in GUARDED:
        return requires_tap("settings.set", f"Change {key} to {args.get('value')!r} - only you can change this on screen")
    from troupe.alex import settings as alex_settings
    cfg = alex_settings.load()
    if key not in cfg and key not in alex_settings.DEFAULTS:
        return {"ok": False, "error": f"unknown setting {key}", "known": sorted(alex_settings.DEFAULTS)}
    value = args.get("value")
    if hasattr(alex_settings, "coerce"):
        try:
            value = alex_settings.coerce(key, value)
        except Exception as exc:
            return {"ok": False, "error": f"bad value for {key}: {exc}"}
    cfg[key] = value
    alex_settings.save(cfg)
    if alex_settings.load().get(key) != value:
        return {"ok": False, "error": f"{key} did not accept {value!r}"}
    return {"ok": True, "set": {key: value}}


def _widgets_status(args):
    return face_request("GET", "/api/alex/widgets_status", timeout=10)


def _agents_start(args):
    if 'codex' in str(args.get('task') or args.get('prompt') or '').lower():
        return {'ok': False, 'error': 'ALEX cannot start Codex work; existing sessions stay visible'}
    if _off("launch_agents"):
        return _off("launch_agents")
    return requires_tap("agents.start", f"Start an agent session: {args.get('task') or args.get('prompt') or '(no task)'}"
                        " - tap to confirm", task=args.get("task") or args.get("prompt"))


def _agents_stop(args):
    if _off("control_stop"):
        return _off("control_stop")
    return requires_tap("agents.stop", f"Stop agent {args.get('id') or args.get('session') or '?'} - tap to confirm",
                        target=args.get("id") or args.get("session"))


def _agents_message(args):
    to, body = args.get("to") or args.get("id"), args.get("text") or args.get("body")
    if not to or not body:
        return {"ok": False, "error": "to and text required"}
    if bus.is_codex_recipient(to):
        return {"ok": False, "error": "ALEX cannot dispatch work to Codex"}
    return bus.send("alex", str(to), str(body), args.get("thread"))


def _bus_send(args):
    if not args.get("to") or not args.get("body"):
        return {"ok": False, "error": "to and body required"}
    if bus.is_codex_recipient(args['to']):
        return {"ok": False, "error": "ALEX cannot dispatch work to Codex or broadcast to it"}
    return bus.send("alex", args["to"], args["body"], args.get("thread"))


def _start_job(args):
    """Big work goes to a background heavy worker; the Face announces it, tracks it and speaks when it is done."""
    if _off("launch_agents"):
        return _off("launch_agents")
    brief = str(args.get("brief") or "").strip()
    if not brief:
        return {"ok": False, "error": "brief required"}
    return face_post("/api/alex/job", {"title": args.get("title") or "that job", "brief": brief,
                                       "cwd": args.get("cwd") or ""}, timeout=15)


def _self_restart(args):
    if _off("self_edit"):
        return _off("self_edit")
    if not str(args.get("reason") or "").strip():
        return {"ok": False, "error": "reason required: it is how you will know why you restarted"}
    return face_post("/api/alex/restart", {"reason": args["reason"], "next_step": args.get("next_step")}, timeout=30)


def _self_undo(args):
    if _off("self_edit"):
        return _off("self_edit")
    return face_post("/api/alex/restart", {"reason": args.get("reason") or "undo the last self-edit", "undo": True},
                     timeout=30)


def _sessions_list(args):
    return face_request("GET", "/api/alex/sessions", timeout=10)


def _session_send(args):
    if _off("sessions"):
        return _off("sessions")
    return face_post("/api/alex/session_send", {k: args.get(k) for k in ("session", "text", "copy")}, timeout=110)


def _session_read(args):
    import urllib.parse
    query = urllib.parse.urlencode({"session": args.get("session") or "", "last": args.get("last") or 8})
    return face_request("GET", "/api/alex/session_read?" + query, timeout=20)


def _show_live(args):
    return face_post("/api/alex/show_live", {}, timeout=15)


def _goto_screen(args):
    return face_post("/api/alex/goto", {"screen": args.get("screen")}, timeout=10)


def _desktop(call):
    def run_tool(args):
        from . import desktop
        try:
            out = call(desktop, args)
        except desktop.Refused as exc:
            return {"ok": False, "error": str(exc)}
        if isinstance(out, dict):
            return out
        return {"ok": True, "result": out} if out is not None else {"ok": True}
    return run_tool


def _remember(args):
    return memory.remember(args.get("text"), args.get("key"))


def _recall(args):
    return memory.recall(args.get("query", ""), args.get("limit", 10))


_S = {"type": "string"}
_W = {"widget_id": dict(_S, description="home/desk widget id: news, mail, weather, agents, desk, control, ...")}


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


TOOL_LIST = [
    ("ui_move", "Move a widget (args: direction left|right|up|down, or screen 'other').",
     _schema(dict(_W, args={"type": "object"}), ["widget_id"]), _ui("move")),
    ("ui_zoom", "Zoom a widget (args: step +1/-1, or mode 'full'|'toggle').",
     _schema(dict(_W, args={"type": "object"}), ["widget_id"]), _ui("zoom")),
    ("ui_resize", "Resize a widget (args: cols, rows).", _schema(dict(_W, args={"type": "object"}), ["widget_id"]),
     _ui("resize")),
    ("ui_close", "Close a widget.", _schema(_W, ["widget_id"]), _ui("close")),
    ("ui_open", "Open a widget or screen (desk, control room).", _schema(_W, ["widget_id"]), _ui("open")),
    ("ui_focus", "Give a widget the focus glow.", _schema(_W, ["widget_id"]), _ui("focus")),
    ("ui_layout", "Arrange widgets (args: name, or list of widget ids).", _schema({"args": {"type": "object"}}), _ui("layout")),
    ("ui_show", "Put any result on screen as a card.", _schema({"kind": _S, "data": {"type": "object"}}, ["kind"]), _ui("show")),
    ("ui_back", "Undo the last screen change.", _schema({}), _ui("back")),
    ("news_headlines", "Read the dev-news headlines already shown on Home (title, source, score, url). Use this to "
     "answer any news question before saying you cannot see the news.", _schema({"limit": {"type": "integer"}}),
     _news_headlines),
    ("widget_data", "Read what a Home widget shows now (weather, news, agents, briefing, spending, notifications).",
     _schema(_W), _widget_data),
    ("news_deepen", "Start a research task on a news story (off unless the brain is enabled).",
     _schema({"item_id": _S}, ["item_id"]), _news_deepen),
    ("mail_summary", "Read-only mail summary.", _schema({}), _mail),
    ("mail_thread", "Read-only mail thread.", _schema({"id": _S}, ["id"]), _mail),
    ("mail_draft", "Draft a reply. Drafts are never sent.", _schema({"id": _S, "intent": _S}, ["id"]), _mail_draft),
    ("weather_now", "Current weather for a city (Open-Meteo).", _schema({"city": _S}), _weather),
    ("agents_list", "List agents: live Claude Code chats on the Desk (chat_id, repo, busy, last_reply), recent sessions, "
     "heavy jobs, and Allow requests waiting on {user}. Use it for any 'what are my agents doing' question.",
     _schema({}), _agents_list),
    ("agents_ask", "Send a message to an existing agent (live chat_id or past session id) and get its reply. Use it to "
     "make an agent report its status. Waits up to ~40 s; if still working returns pending and the reply is spoken "
     "when it lands.", _schema({"text": _S, "chat_id": _S, "session": _S}, ["text"]), _agents_ask),
    ("ask_claude_code", "Full Claude Code power: start a Claude Code chat in a repo (loose name or slightly wrong path "
     "is fine, e.g. 'the web app' or '~/code/api') to read code, explain, investigate, run checks. Visible on the Desk; its "
     "Allow prompts reach {user} there. Returns the reply (or pending). If the result says ambiguous, ask which "
     "candidate they meant. Off unless agent launching was allowed in `alex setup`.", _schema({"text": dict(_S, description="complete self-contained ask"), "repo": _S,
                                     "model": dict(_S, description="optional: haiku|sonnet|opus (default sonnet)")},
                                    ["text"]), _ask_claude_code),
    ("repo_info", "Find a git repo from a loose name/path and read its branch, changed files, ahead/behind and last "
     "commits (read-only, no network). No query = list all known repos.", _schema({"query": _S}), _repo_info),
    ("tracker_create", "Start tracking something {user} wants to buy or follow (one tracker per thing, e.g. 'a "
     "road bike', 'a new laptop'). Re-checked every interval_h hours (default 3) while ALEX is awake "
     "and on wake when overdue: a web-search worker finds news, prices, offers and financing options and advises "
     "buying now (or financing) vs waiting. Shown on the Home Trackers widget. The first check starts at once.",
     _schema({"name": _S, "goal": dict(_S, description="what to decide, e.g. 'buy now or wait for a price drop'"),
              "context": dict(_S, description="anything they said: budget, timing, variant, city"),
              "interval_h": {"type": "number"}, "model": _S}, ["name"]), _trackers("create")),
    ("tracker_list", "All trackers with latest findings, advice, and when the next check is due.", _schema({}), _tracker_list),
    ("tracker_check", "Check one tracker now (ref = name or id), or all with all=true.",
     _schema({"ref": _S, "all": {"type": "boolean"}}), _trackers("check")),
    ("tracker_update", "Change a tracker (ref = name/id): goal, context, interval_h, model, paused.",
     _schema({"ref": _S, "goal": _S, "context": _S, "interval_h": {"type": "number"}, "model": _S,
              "paused": {"type": "boolean"}}, ["ref"]), _trackers("update")),
    ("tracker_delete", "Stop and remove a tracker.", _schema({"ref": _S}, ["ref"]), _trackers("delete")),
    ("build_feature", "Change ALEX's OWN code (the troupe repo) with Claude Code: add a widget/component/tool that does "
     "not exist yet, or change one that does. Use when {user} asks for something the screen or tools cannot do "
     "today. Runs on the Desk with edit rights; returns pending; you are told when it is done. Off unless "
     "self-editing was allowed in `alex setup`.",
     _schema({"request": dict(_S, description="complete, self-contained description of what to build or change"),
              "model": _S}, ["request"]), _build_feature),
    ("set_model", "Model control. target: front_desk (you), heavy, agent, tracker, build, tracker:<name>, or "
     "chat:<chat_id>; model: haiku|sonnet|opus or a full id.", _schema({"target": _S, "model": _S}, ["target", "model"]),
     _set_model),
    ("settings_get", "Read ALEX settings (no secrets).", _schema({}), _settings_get),
    ("settings_set", "Change one ALEX setting (city, news_feeds, voice, etc.). Limits such as token caps and "
     "permission mode only {user} can change on screen; permissions only with `alex setup`.", _schema({"key": _S, "value": {}}, ["key"]), _settings_set),
    ("widgets_status", "Every Home widget's data with how long ago it was updated. Use it to say whether widgets are "
     "fresh or stale and whether their data makes sense.", _schema({}), _widgets_status),
    ("agents_start", "Suggest starting an agent (needs an on-screen tap).", _schema({"task": _S}), _agents_start),
    ("agents_stop", "Suggest stopping an agent (needs an on-screen tap).", _schema({"id": _S}, ["id"]), _agents_stop),
    ("agents_message", "Message another agent over the bus.", _schema({"to": _S, "text": _S}, ["to", "text"]), _agents_message),
    ("bus_send", "Send a direct bus message to a non-Codex worker.", _schema({"to": _S, "body": _S, "thread": _S}, ["to", "body"]), _bus_send),
    ("notify", "Show a toast/notification to {user}.", _schema({"text": _S, "level": _S}, ["text"]),
     lambda a: notify(a.get("text", ""), a.get("level", "info"))),
    ("start_job", "Hand BIG work (multi-step code, research or report work, anything over about a minute) to a "
     "background heavy worker. Returns at once; {user} is told it started and again when it is done. "
     "Never use it for commit, push, production or paid actions.",
     _schema({"title": _S, "brief": dict(_S, description="complete self-contained task for the worker"),
              "cwd": dict(_S, description="optional repo directory; default is the user's home folder")}, ["title", "brief"]),
     _start_job),
    ("self_restart", "Restart ALEX so changes to your own code take effect. The code is tested first and put back if "
     "it will not start. Your conversation continues afterwards and you are told why you restarted.",
     _schema({"reason": dict(_S, description="what you changed and why a restart is needed"),
              "next_step": dict(_S, description="what to do once back")}, ["reason"]), _self_restart),
    ("self_undo", "Undo your last change to your own code and restart.", _schema({"reason": _S}), _self_undo),
    ("sessions_list", "Every Claude Code session on this machine (VS Code, terminal, ALEX): repo, state "
     "(working/idle/waiting), title.", _schema({}), _sessions_list),
    ("session_send", "Send a message to a session, by id or repo name. An open VS Code or terminal session reads it "
     "when its step ends; copy=true runs a copy of it now instead.",
     _schema({"session": _S, "text": _S, "copy": {"type": "boolean"}}, ["session", "text"]), _session_send),
    ("session_read", "The last messages of a session, to say what it is doing or did.",
     _schema({"session": _S, "last": {"type": "integer"}}, ["session"]), _session_read),
    ("show_live", "Open the Live screen: conversation, file changes as they happen, and sessions.", _schema({}), _show_live),
    ("goto_screen", "Show one of your own screens in your window, from anywhere: home, desk, control, cosmos, "
     "guide or live. \"Come back\" means home.", _schema({"screen": _S}, ["screen"]), _goto_screen),
    ("windows_list", "Open windows on the desktop: title, app, which is in front.", _schema({}),
     _desktop(lambda d, a: {"ok": True, "windows": d.windows()})),
    ("window_focus", "Bring a window to the front (part of its title or app name).", _schema({"title": _S}, ["title"]),
     _desktop(lambda d, a: d.focus(a.get("title")))),
    ("app_open", "Open an app by name, a web address, or a file path.", _schema({"target": _S}, ["target"]),
     _desktop(lambda d, a: d.open_app(a.get("target")))),
    ("screen_look", "A picture of the window in front. Do this before clicking or typing, and again to check the "
     "result. Terminals, mail, chat, browsers and sign-in pages are refused.", _schema({}),
     _desktop(lambda d, a: d.look())),
    ("mouse_click", "Click at x,y measured in the last screen_look picture.",
     _schema({"x": {"type": "integer"}, "y": {"type": "integer"}, "button": _S, "double": {"type": "boolean"}}, ["x", "y"]),
     _desktop(lambda d, a: d.click(a.get("x"), a.get("y"), a.get("button") or "left", bool(a.get("double"))))),
    ("type_text", "Type into the window you last looked at.", _schema({"text": _S}, ["text"]),
     _desktop(lambda d, a: d.type_text(a.get("text")))),
    ("press_keys", "Press a key or shortcut such as enter, ctrl+s, alt+left.", _schema({"keys": _S}, ["keys"]),
     _desktop(lambda d, a: d.press(a.get("keys")))),
    ("scroll", "Scroll the window you last looked at; positive steps go down.",
     _schema({"steps": {"type": "integer"}}, ["steps"]), _desktop(lambda d, a: d.scroll(a.get("steps") or 3))),
    ("memory_remember", "Remember a note about {user}'s preferences.", _schema({"text": _S, "key": _S}, ["text"]), _remember),
    ("memory_recall", "Recall saved notes (optional query).", _schema({"query": _S}), _recall),
]
TOOLS = [{"name": n, "description": d.replace("{user}", "the user"), "inputSchema": s} for n, d, s, _ in TOOL_LIST]


def tools_for(cfg=None):
    """TOOLS with the configured address templated in ('the user' when no name is set)."""
    try:
        from . import settings as alex_settings
        who = alex_settings.who(cfg if cfg is not None else load_settings())
    except Exception:
        who = "the user"
    return [{"name": n, "description": d.replace("{user}", who), "inputSchema": s} for n, d, s, _ in TOOL_LIST]
_IMPL = {n: f for n, _, _, f in TOOL_LIST}


def call_tool(name, args):
    key = str(name or "").replace(".", "_")
    if key not in _IMPL:
        raise KeyError(name)
    return _IMPL[key](args or {})


# ---------- JSON-RPC ----------
def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(msg):
    """Response dict for one request, or None for notifications."""
    if not isinstance(msg, dict) or "method" not in msg:
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    method, msg_id = msg["method"], msg.get("id")
    is_notification = "id" not in msg
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tools_for()}
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        try:
            data = call_tool(name, params.get("arguments") or {})
            picture = data.pop("_image", None) if isinstance(data, dict) else None
            result = {"content": [{"type": "text", "text": json.dumps(data, indent=2)}]}
            if picture:
                result["content"].insert(0, {"type": "image", "data": picture, "mimeType": "image/png"})
            if isinstance(data, dict) and data.get("ok") is False:
                result["isError"] = True
        except KeyError as exc:
            if exc.args and exc.args[0] == name:
                return _error(msg_id, -32602, f"unknown tool: {name}")
            result = {"content": [{"type": "text", "text": f"missing argument: {exc}"}], "isError": True}
        except Exception as exc:   # tool failures are reported in-band, never crash the server
            result = {"content": [{"type": "text", "text": f"error: {exc}"}], "isError": True}
    elif is_notification:
        return None
    else:
        return _error(msg_id, -32601, f"method not found: {method}")
    return None if is_notification else {"jsonrpc": "2.0", "id": msg_id, "result": result}


def serve(stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "parse error")
        else:
            try:
                reply = handle(msg)
            except Exception as exc:
                print(f"alex-tools: internal error: {exc}", file=sys.stderr)
                reply = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, "internal error")
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0


def run(argv=None):
    return serve()


if __name__ == "__main__":
    stdio.utf8()
    sys.exit(run())
