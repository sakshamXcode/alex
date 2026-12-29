"""Screen words: "come back", "open my desk". One place decides what they mean, for voice and tools."""
import re

SCREENS = ("home", "desk", "control", "cosmos", "guide", "live")

_NAME = r"(?:alex|alec|aleks|alix)"
_LEAD = re.compile(r"^(?:(?:hey|ok|okay|hello)\s+)?(?:" + _NAME + r"\s+)?(?:(?:please|now|can you|could you)\s+)*")
_TAIL = re.compile(r"(?:\s+(?:please|now|" + _NAME + r"))+$")
_HOME = re.compile(
    r"(?:come|get) back(?: home| here| to (?:the )?(?:main|home)(?: screen| page)?)?"
    r"|come home|go home|home screen|main screen"
    r"|(?:(?:go|come|take me|bring me|switch)(?: back)?(?: to)?|back to|show(?: me)?|open)(?: the| your)? "
    r"(?:home|main)(?: screen| page| tab)?"
    r"|back home|(?:go |take me )?back to (?:the )?(?:main|home)(?: screen| page)?")
_SOFT = re.compile(r"(?:go |take me )?back")     # on Home this still means "undo the last layout change"
_OTHER = re.compile(
    r"(?:open|show(?: me)?|go to|take me to|switch to)(?: the| my| your)? "
    r"(desk|control room|cosmos|guide|live)(?: screen| view| page| tab)?")
_WORDS = {"control room": "control"}


def screen_for(text):
    """-> (screen, always) or None. always=False: act only when Home is not the screen showing."""
    t = " ".join(re.findall(r"[a-z0-9']+", str(text or "").lower()))
    t = _TAIL.sub("", _LEAD.sub("", t)).strip()
    if not t:
        return None
    if _HOME.fullmatch(t):
        return "home", True
    if _SOFT.fullmatch(t):
        return "home", False
    m = _OTHER.fullmatch(t)
    return (_WORDS.get(m.group(1), m.group(1)), True) if m else None


def show_window(live):
    """Bring ALEX's window to the front, opening it when it is closed. `live`: a Face page is connected.
    -> "raised" | "opened" | "failed"."""
    from . import cli, window
    from ..face import launch
    display = launch.desktop_environment().get("DISPLAY")
    pids = window.home_browser_pids()
    if pids:
        window.raise_window(display, pids=pids)        # never start a second window beside a running one
        return "raised"
    if live and window.raise_window(display):
        return "raised"
    return "opened" if cli._open("alex", ["--start-fullscreen"], profile=True) == 0 else "failed"
