"""What the Live screen shows: the conversation, edits, sessions and restarts. Stdlib only."""
from . import continuity, peers


def view():
    return {"conversation": continuity.conversation()[-40:], "edits": peers.edits(25), "sessions": peers.roster()[:20],
            "restart": continuity.pending_note()}
