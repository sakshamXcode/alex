"""ALEX's own notes about the user's preferences: a small local JSON file, no network. Stdlib only."""
import json
import os
import threading
import time

from .. import osal, paths

CAP = 100          # notes kept; the oldest fall off first
MAX_TEXT = 500
_mu = threading.Lock()


def memory_path():
    folder = os.path.join(paths.troupe_home(), "alex")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "memory.json")


def _load():
    try:
        with open(memory_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return [n for n in data if isinstance(n, dict) and n.get("key")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(notes):
    tmp = memory_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(notes, fh, indent=2)
    osal.replace(tmp, memory_path())


def remember(text, key=None):
    """Store a note; the same key overwrites. Returns the stored note."""
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    if not text:
        return {"ok": False, "error": "nothing to remember"}
    key = str(key or text[:40]).strip()
    with _mu:
        notes = [n for n in _load() if n["key"] != key]
        note = {"key": key, "text": text, "ts": time.time()}
        notes.append(note)
        _save(notes[-CAP:])
    return {"ok": True, "note": note}


def recall(query="", limit=10):
    """Newest-first notes whose key or text contains the query (all notes when empty)."""
    q = str(query or "").lower().strip()
    notes = [n for n in _load() if not q or q in n["key"].lower() or q in str(n.get("text", "")).lower()]
    return {"notes": list(reversed(notes))[: max(1, int(limit))]}


def forget(key):
    with _mu:
        notes = _load()
        kept = [n for n in notes if n["key"] != key]
        if len(kept) != len(notes):
            _save(kept)
    return {"ok": len(kept) != len(notes)}
