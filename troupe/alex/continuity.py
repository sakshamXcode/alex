"""What ALEX remembers across restarts: its conversation id, why it restarted, and what was said. Stdlib only."""
import glob
import json
import os
import time

from .. import osal, paths

CONVO_KEEP = 200


def _path(name):
    d = paths.alex_dir()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


def _read(name, default=None):
    try:
        with open(_path(name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = _path(name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, default=str)
    osal.replace(tmp, _path(name))


# ---------- the brain's conversation ----------
def transcript_exists(sid):
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return bool(sid) and bool(glob.glob(os.path.join(home, "projects", "*", f"{sid}.jsonl")))


def save_session(sid):
    if sid and (_read("session.json") or {}).get("id") != sid:
        _write("session.json", {"id": sid, "since": time.time()})


def load_session():
    """The conversation to continue, or None (first run, or its transcript is gone)."""
    sid = (_read("session.json") or {}).get("id")
    return sid if transcript_exists(sid) else None


def forget_session():
    try:
        os.remove(_path("session.json"))
    except OSError:
        pass


# ---------- restart note ----------
def note_restart(**fields):
    note = dict(_read("restart.json") or {}, **fields)
    note.setdefault("requested_at", time.time())
    _write("restart.json", note)
    return note


def pending_note():
    return _read("restart.json")


def take_restart_note():
    """The finished restart report, once. A note still "pending" (restart not done yet) is left in place."""
    note = _read("restart.json")
    if not note or note.get("status") in (None, "pending"):
        return None
    journal("restart", note)
    try:
        os.remove(_path("restart.json"))
    except OSError:
        pass
    return note


def journal(kind, data):
    try:
        with open(_path("journal.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": time.time(), "kind": kind, "data": data}, default=str) + "\n")
    except OSError:
        pass


def restart_prompt(note):
    """What the restarted brain is told, so it knows the restart was its own doing and carries on."""
    lines = ["[ALEX restart report] You restarted yourself. This is your own note, not a new order from the user.",
             f"Why: {note.get('reason') or 'not recorded'}",
             f"Result: {note.get('status')}" + (f" ({note.get('detail')})" if note.get("detail") else "")]
    if note.get("next_step"):
        lines.append(f"What you meant to do next: {note['next_step']}")
    if note.get("was_running"):
        lines.append("Work cut off by the restart (continue it with agents_ask(session=...)): "
                     + json.dumps(note["was_running"])[:1500])
    lines.append("Tell the user in one or two sentences that you are back and what changed, then carry on.")
    return "\n".join(lines)


# ---------- what was said ----------
def add_line(who, text):
    text = str(text or "").strip()
    if not text:
        return
    rows = conversation()
    if rows and rows[-1]["who"] == who and rows[-1]["text"] == text[:4000]:
        return
    _write("convo.json", (rows + [{"at": time.time(), "who": who, "text": text[:4000]}])[-CONVO_KEEP:])


def conversation():
    return _read("convo.json") or []
