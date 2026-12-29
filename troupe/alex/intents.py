"""Fast-path grammar for screen commands: no AI, no network. Stdlib only.

route(text, focus) -> {"kind": "ui", "command": {action, target, args}}
                    | {"kind": "skill", "skill": news|news_detail|weather|date|agents|doing|stop|sleep, ...}
                    | {"kind": "brain", "text": text} | {"kind": "unknown", "text": text}
"this"/"it"/"that" mean the widget in `focus` (or the literal target "focus" when none is known, so the
browser resolves it). Anything the grammar does not cover goes to ALEX, or is "unknown" when the brain is off.
"""
import difflib
import re
import time

from . import tools_mcp

WIDGETS = {
    "news": ("news", "dev news", "developer news", "hacker news", "headlines"),
    "mail": ("mail", "inbox", "outlook", "email", "emails"),
    "weather": ("weather", "forecast"),
    "agents": ("agents", "agent", "workers", "worker", "sessions"),
    "notifications": ("notifications", "notification", "alerts"),
    "control": ("control room", "system", "system monitor", "task manager"),
    "briefing": ("briefing", "morning briefing", "summary"),
    "desk": ("my desk", "desk", "face"),
    "flow_board": ("flow board", "flow", "board"),
    "alex": ("alex",),
    "clock": ("clock", "timer", "focus timer"),
    "spending": ("spending", "token usage", "tokens", "cost"),
}
THIS = ("this", "it", "that", "this one", "this widget", "that one")
_FLAT = sorted(((syn, wid) for wid, syns in WIDGETS.items() for syn in syns), key=lambda p: -len(p[0]))

_DIRS = {"left": "left", "right": "right", "up": "up", "down": "down", "top": "up", "bottom": "down"}
_FILLER = re.compile(r"^(?:(?:hey|ok|okay|hi)\s+)?(?:alex\b\s*)?(?:(?:please|can you|could you|would you)\s+)*")
_TRAIL = re.compile(r"\s+(?:please|now|for me)$")


def _norm(text):
    t = re.sub(r"[^a-z0-9' ]+", " ", str(text or "").lower())
    t = " ".join(t.split())
    t = _FILLER.sub("", t).strip()
    return _TRAIL.sub("", t).strip()


def _widget(phrase, focus):
    """Widget id for a phrase ("the news widget", "this"), or None."""
    p = re.sub(r"\b(?:the|my|widget|screen|window|card|panel)\b", " ", phrase)
    p = " ".join(p.split()) or phrase.strip()
    if p in THIS or p == "":
        return focus or "focus"
    for syn, wid in _FLAT:
        syn_p = " ".join(re.sub(r"\b(?:my)\b", " ", syn).split())
        if re.fullmatch(r"(?:" + re.escape(syn) + "|" + re.escape(syn_p) + ")", p):
            return wid
    for syn, wid in _FLAT:   # looser: the phrase contains a known name ("dev news widget")
        if re.search(r"\b" + re.escape(syn) + r"\b", p):
            return wid
    return None


def _ui(action, target=None, **args):
    return {"kind": "ui", "command": {"action": action, "target": target, "args": args}}


def _try(t, focus):
    if t in ("go back", "back", "undo that", "undo"):
        return _ui("back")
    if t in ("mute", "mute alex", "be quiet", "stop listening", "shut up"):
        return _ui("mute", "alex")
    if re.fullmatch(r"what(?:'s| is)? the time|what time is it|what time is it now|tell me the time|time", t):
        return _ui("show", "clock", text=time.strftime("%H:%M"), kind="time")
    # move <w>? <direction | to the other screen>
    m = re.fullmatch(r"(?:move|shift|push|put|send)\s+(.+?)(?:\s+(?:to the|to|on the|on))\s+(.+)", t) or \
        re.fullmatch(r"(?:move|shift|push)\s+(.+?)\s+(left|right|up|down)", t) or \
        re.fullmatch(r"(?:move|shift|push)\s+(left|right|up|down)", t)
    if m:
        groups = m.groups()
        who, where = (groups if len(groups) == 2 else ("this", groups[0]))
        where = where.strip()
        if re.fullmatch(r"(?:the )?(?:other|next|second) (?:screen|monitor|display)", where) or where == "other screen":
            tgt = _widget(who, focus)
            if tgt:
                return _ui("move", tgt, screen="other")
        else:
            first = where.split()[0] if where else ""
            tgt = _widget(who, focus)
            if tgt and first in _DIRS and len(where.split()) <= 2:
                return _ui("move", tgt, direction=_DIRS[first])
    m = re.fullmatch(r"(?:full ?screen|maximi[sz]e|make full ?screen)\s+(.+)", t) or \
        re.fullmatch(r"(.+?)\s+full ?screen", t)
    if m:
        tgt = _widget(m.group(1), focus)
        if tgt:
            return _ui("zoom", tgt, mode="full")
    if re.fullmatch(r"(?:full ?screen|maximi[sz]e)", t):
        return _ui("zoom", focus or "focus", mode="full")
    m = re.fullmatch(r"(?:make\s+)?(.+?)\s+(bigger|larger|smaller)", t) or re.fullmatch(r"(bigger|larger|smaller)", t) or \
        re.fullmatch(r"(?:make it|make this)\s+(bigger|larger|smaller)", t)
    if m:
        groups = m.groups()
        word = groups[-1]
        who = groups[0] if len(groups) == 2 else "this"
        tgt = _widget(who, focus)
        if tgt:
            return _ui("zoom", tgt, step=-1 if word == "smaller" else 1)
    m = re.fullmatch(r"zoom\s+(in|out)(?:\s+(?:on\s+)?(.+))?", t)
    if m:
        tgt = _widget(m.group(2) or "this", focus)
        if tgt:
            return _ui("zoom", tgt, step=1 if m.group(1) == "in" else -1)
    m = re.fullmatch(r"zoom(?:\s+(?:in on|on))?\s+(.+)", t)
    if m:
        tgt = _widget(m.group(1), focus)
        if tgt:
            return _ui("zoom", tgt, mode="toggle")
    m = re.fullmatch(r"(?:close|remove|hide|dismiss|get rid of)\s+(.+)", t)
    if m:
        tgt = _widget(m.group(1), focus)
        if tgt:
            return _ui("close", tgt)
    m = re.fullmatch(r"(?:open|show|bring up|go to|switch to|take me to)\s+(.+?)(?:\s+up)?", t)
    if m:
        tgt = _widget(m.group(1), focus)
        if tgt and tgt != "focus":
            return _ui("open", tgt)
    m = re.fullmatch(r"(?:focus|select|look at)\s+(.+)", t)
    if m:
        tgt = _widget(m.group(1), focus)
        if tgt:
            return _ui("focus", tgt)
    return None


_ORD = {"top": 0, "first": 0, "1st": 0, "one": 0, "1": 0, "second": 1, "2nd": 1, "two": 1, "2": 1,
        "third": 2, "3rd": 2, "three": 2, "3": 2, "fourth": 3, "4th": 3, "four": 3, "4": 3,
        "fifth": 4, "5th": 4, "five": 4, "5": 4}
_ORD_RE = "|".join(sorted(map(re.escape, _ORD), key=len, reverse=True))
_DETAIL = re.compile(
    r"\b(?:(?:the\s+)?(" + _ORD_RE + r")\s+(?:one|story|item|headline|news)\s+in\s+detail|"
    r"more\s+(?:about|on)\s+(?:the\s+)?(" + _ORD_RE + r")(?:\s+(?:one|story|item|headline))?|"
    r"(?:read|narrate|open)\s+(?:me\s+)?(?:the\s+)?(" + _ORD_RE + r")\s+(?:one|story|item|headline)|"
    r"(?:story|number)\s+(" + _ORD_RE + r")\s+in\s+detail|"
    r"(?:the\s+)?(" + _ORD_RE + r")\s+(?:one\s+)?in\s+detail)\b")
_REFRESH_NEWS = re.compile(r"\b(?:refresh|update|reload)\s+(?:the\s+|my\s+)?(?:dev\s+|developer\s+)?(?:news|headlines)\b")
_NEWS = re.compile(
    r"(?:(?:give|tell|read|narrate|show)\s+(?:me\s+)?)?(?:the\s+|some\s+|any\s+)?"
    r"(?:new\s+|latest\s+|top\s+|fresh\s+|today'?s\s+)?(?:dev\s+|developer\s+|tech\s+|hacker\s+)?"
    r"(?:news|headlines)(?:\s+(?:headlines|today|now))?|what'?s (?:the )?news|what is the news|"
    r"what'?s new|what is new|anything new")
_WEATHER = re.compile(
    r"(?:(?:how'?s|what'?s|how is|what is|tell me|give me|read me)\s+)?(?:the\s+)?(?:weather|forecast)"
    r"(?:\s+(?:like|today|now|outside))?|is it (?:going to )?rain(?:ing)?(?: today)?")
_WEATHER_WIDE = re.compile(      # temperature / weather in any phrasing: "read the temperature", "how hot is it"
    r"(?:(?:what'?s|what is|how'?s|how is|tell me|give me|read(?: me| out)?|show me|check|get|say)\s+)?"
    r"(?:the\s+|my\s+|current\s+|today'?s\s+|outside\s+|outdoor\s+)*(?:temperature|temp|weather|forecast)"
    r"(?:\s+(?:like|today|now|outside|right now|here|please))*|"
    r"how (?:hot|cold|warm|cool|humid) is it(?:\s+(?:outside|today|now|right now|here))*|"
    r"(?:what'?s|what is|how'?s|how is) it (?:like )?(?:outside|out there|out)(?:\s+(?:today|now|right now))?|"
    r"is it (?:hot|cold|warm|cool|sunny|cloudy|raining|going to rain)(?:\s+(?:outside|today|now|right now))*")
_DATE = re.compile(r"(?:what'?s|what is|tell me|read|say)\s+(?:the\s+|today'?s\s+)*(?:date|day)(?:\s+(?:today|is it))?|"
                   r"what day is it(?: today)?|what'?s today'?s date|today'?s date|the date")
_DOING = re.compile(r"what are you (?:doing|up to)(?: now| right now)?|what'?s (?:going on|happening)|"
                    r"are you (?:there|listening|awake|working)|what'?s up|status|how are you|what'?s your status")
_AGENTS = re.compile(
    r"(?:(?:what'?s|what is|how'?s|how is|tell me|give me|read|show me|check)\s+)?(?:the\s+|my\s+)*"
    r"(?:agents?|workers?|sessions?)\s+(?:status|report|update|summary)|"
    r"(?:how are|what are|status of)\s+(?:the\s+|my\s+)*(?:agents|workers|sessions)(?:\s+doing)?|"
    r"(?:any|are there any)\s+(?:agents?|sessions?)\s+waiting(?:\s+on me)?|who(?:'s| is) waiting(?: on me)?|what'?s waiting(?: on me)?")
_LEAD = re.compile(r"^(?:no|nope|actually|okay|ok|now|then|and|so)\b[\s,]*")


def skill(text):
    """Local voice skills that need no AI or brain: news, weather, stop, sleep. -> dict or None."""
    t = _norm(text)
    for _ in range(3):
        t = _FILLER.sub("", _LEAD.sub("", t).strip()).strip()
    if not t:
        return None
    if re.fullmatch(r"(?:alex\s+)?(?:wait|stop|hold on|quiet|stop talking|stop it|enough|pause)", t):
        return {"kind": "skill", "skill": "stop"}
    if re.fullmatch(r"(?:go (?:back )?to )?sleep|good ?night(?: alex)?|sleep now|you can sleep", t):
        return {"kind": "skill", "skill": "sleep"}
    refresh = bool(_REFRESH_NEWS.search(t))
    m = _DETAIL.search(t)
    if m:
        word = next(g for g in m.groups() if g)
        return {"kind": "skill", "skill": "news_detail", "index": _ORD[word], "refresh": refresh}
    if refresh:
        return {"kind": "skill", "skill": "news", "refresh": True}
    if _NEWS.fullmatch(t):
        return {"kind": "skill", "skill": "news", "refresh": False}
    if _WEATHER.fullmatch(t) or _WEATHER_WIDE.fullmatch(t):
        return {"kind": "skill", "skill": "weather"}
    if _DATE.fullmatch(t):
        return {"kind": "skill", "skill": "date"}
    if _AGENTS.fullmatch(t):
        return {"kind": "skill", "skill": "agents"}
    if _DOING.fullmatch(t):
        return {"kind": "skill", "skill": "doing"}
    return None


# ---------- confidence: verb + target catalog, fuzzy against mis-heard speech ----------
ACT_NOW = 0.8          # at or above: act
ASK_FIRST = 0.5        # from here to ACT_NOW: "I think you want me to ..." and wait for yes
_STOP = {"the", "a", "an", "me", "my", "to", "please", "alex", "for", "of", "and", "it", "up", "now", "some", "that", "this"}


def _entry(label, result, verbs, targets, examples=()):
    return {"label": label, "result": result, "verbs": verbs, "targets": targets, "examples": examples}


def _catalog():
    cat = [
        _entry("refresh the news and read it to you", {"kind": "skill", "skill": "news", "refresh": True},
               ("refresh", "update", "reload", "renew"), ("news", "headlines", "headline"),
               ("refresh the news", "update the headlines")),
        _entry("read you the news", {"kind": "skill", "skill": "news", "refresh": False},
               ("read", "tell", "give", "narrate", "play", "show"), ("news", "headlines", "headline"),
               ("read the news", "tell me the headlines")),
        _entry("read you the weather", {"kind": "skill", "skill": "weather"},
               ("read", "tell", "check", "give", "what", "how", "show"),
               ("temperature", "weather", "forecast", "temp", "outside", "hot", "cold"),
               ("read the temperature", "how hot is it", "what's the weather")),
        _entry("tell you the time", _ui("show", "clock", text="", kind="time"),
               ("what", "tell", "read", "say"), ("time", "clock"), ("what time is it",)),
        _entry("tell you the date", {"kind": "skill", "skill": "date"},
               ("what", "tell", "read", "say"), ("date", "day", "today"), ("what's the date",)),
        _entry("check your agents and tell you", {"kind": "skill", "skill": "agents"},
               ("check", "status", "tell", "show", "read", "how"), ("agents", "workers", "sessions"),
               ("agents status",)),
        _entry("tell you what I'm doing", {"kind": "skill", "skill": "doing"},
               ("what", "how", "tell"), ("doing", "status", "going on", "up to"), ("what are you doing",)),
    ]
    for wid, syns in WIDGETS.items():
        if wid == "alex":
            continue
        name = wid.replace("_", " ")
        cat.append(_entry(f"open the {name} widget", _ui("open", wid), ("open", "show", "launch", "bring"),
                          syns, (f"open {name}",)))
        cat.append(_entry(f"close the {name} widget", _ui("close", wid), ("close", "hide", "dismiss", "remove"),
                          syns, (f"close {name}",)))
    return cat


CATALOG = _catalog()


def _words(text):
    return [w for w in re.findall(r"[a-z0-9']+", str(text or "").lower()) if w not in _STOP]


def _skeleton(word):
    """Rough sound shape: first letter + consonants, so 'noose' and 'news' both become 'ns'."""
    w = word.replace("z", "s").replace("ph", "f")
    return w[:1] + re.sub(r"[aeiouwyh']", "", w[1:])


def _best(words, options):
    """Best 0-1 match of any option (one or two words) against single words and joined neighbours."""
    cands = list(words) + [a + b for a, b in zip(words, words[1:])]
    best = 0.0
    for opt in options:
        flat = opt.replace(" ", "")
        for c in cands:
            if c == opt or c == flat:
                return 1.0
            r = difflib.SequenceMatcher(None, c, flat).ratio()
            if len(c) >= 3 and len(flat) >= 3 and _skeleton(c) == _skeleton(flat):
                r = max(r, 0.62)
            if len(c) >= 3 and (c[0] == flat[0]):
                best = max(best, r)
            else:
                best = max(best, r * 0.85)
    return best


def _unmatched(words, options):
    """Words that are neither a verb/target nor half of a split one ("temper ture")."""
    n = 0
    for i, w in enumerate(words):
        if _best([w], options) >= 0.6:
            continue
        joined = [words[i - 1] + w] if i else []
        joined += [w + words[i + 1]] if i + 1 < len(words) else []
        if any(_best([j], options) >= 0.8 for j in joined):
            continue
        n += 1
    return n


def score(text):
    """Fuzzy confidence for mis-heard speech -> (confidence 0-1, catalog entry or None). Never acts by itself."""
    words = _words(text)
    if not words:
        return 0.0, None
    top, pick = 0.0, None
    for ent in CATALOG:
        v, t = _best(words, ent["verbs"]), _best(words, ent["targets"])
        if t < 0.6:
            continue
        if v < 0.6:
            if len(words) > 1:
                continue                    # another verb ("summarise my mail") is a real request for the brain
            conf = t * 0.55                 # a bare target ("noose") is only a guess
        else:
            conf = 0.4 * v + 0.6 * t
        conf -= 0.2 * _unmatched(words, ent["verbs"] + ent["targets"])   # extra words: more likely a different request
        if conf > top:
            top, pick = conf, ent
    return round(max(top, 0.0), 2), pick


def _label_for(res):
    """Human description of an exact grammar hit."""
    if res.get("kind") == "skill":
        for ent in CATALOG:
            r = ent["result"]
            if r.get("skill") == res.get("skill") and bool(r.get("refresh")) == bool(res.get("refresh")):
                return ent["label"]
        return {"stop": "stop talking", "sleep": "go to sleep", "news_detail": "read you that story"}.get(res.get("skill"), "do that")
    cmd = res.get("command") or {}
    tgt = str(cmd.get("target") or "that").replace("_", " ")
    return {"open": f"open the {tgt} widget", "close": f"close the {tgt} widget", "zoom": f"zoom the {tgt} widget",
            "move": f"move the {tgt} widget", "show": "show you the time", "mute": "mute the microphone"}.get(
        cmd.get("action"), f"{cmd.get('action', 'do')} {tgt}")


def _with(res, conf, label):
    return dict(res, confidence=conf, action_label=label)


def looks_like_request(text):
    """A real ask for the brain (not noise): a question, a request verb, or three or more words."""
    t = str(text or "").strip()
    words = re.findall(r"[a-z0-9']+", t.lower())
    if not words:
        return False
    if t.endswith("?") or len(words) >= 3:
        return True
    return bool(re.match(r"^(?:tell|explain|write|create|fix|find|search|check|run|start|read|open|show|summari[sz]e)\b", " ".join(words)))


def route(text, focus=None, brain_enabled=None):
    """Classify a spoken or typed line. brain_enabled=None reads the ALEX settings.
    Every result carries `confidence` (0-1) and `action_label`; exact grammar hits are 1.0, fuzzy catalog
    matches score lower (the server asks before acting under ACT_NOW and ignores under ASK_FIRST)."""
    t = _norm(text)
    hit = _try(t, focus) if t else None
    if hit:
        return _with(hit, 1.0, _label_for(hit))
    hit = skill(text)
    if hit:
        return _with(hit, 1.0, _label_for(hit))
    conf, ent = score(text)
    if ent and conf >= ASK_FIRST:
        res = dict(ent["result"])
        if res.get("kind") == "ui" and res["command"]["args"].get("kind") == "time":
            res = _ui("show", "clock", text=time.strftime("%H:%M"), kind="time")
        return _with(res, conf, ent["label"])
    if brain_enabled is None:
        try:
            brain_enabled = bool(tools_mcp.load_settings().get("brain_enabled"))
        except Exception:
            brain_enabled = False
    kind = "brain" if brain_enabled else "unknown"
    return {"kind": kind, "text": str(text or "").strip(), "confidence": conf, "action_label": "",
            "request": looks_like_request(text)}


YES = re.compile(r"(?:yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|yes please|please do|do that)")
NO = re.compile(r"(?:no|nope|cancel|never mind|nevermind|forget it|don'?t|stop that)")


def answer(text):
    """'yes' / 'no' / None for a short reply to an "I think you want me to..." question."""
    t = _norm(text)
    lead = _LEAD.sub("", t).strip()
    if YES.fullmatch(t) or YES.fullmatch(lead):
        return "yes"
    if NO.fullmatch(t):
        return "no"
    return None
