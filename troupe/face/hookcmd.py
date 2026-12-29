"""`troupe hook event|approve|ask` - Claude Code hook commands that talk to the Face.

event   async hook: POST the raw hook JSON to the Face (1 s), else append to ~/.troupe/events/inbox.jsonl.
approve PermissionRequest hook: long-poll the Face for the user's click, print the documented decision.
ask     PreToolUse hook on AskUserQuestion: ask in the Face, deny-with-answer ("User answered: ...").
Face down or silent -> print nothing and exit 0, so Claude Code falls back to its normal prompt.
Stdlib only; keep imports light, `event` runs on every hook.
"""
import json
import os
import sys
import time
import urllib.request

from .. import paths

HOST = "127.0.0.1"
PORT = 7377
LONG_POLL = 620   # a little over the Face's own 600 s answer timeout


def base_url():
    return os.environ.get("TROUPE_FACE_URL") or f"http://{HOST}:{os.environ.get('TROUPE_FACE_PORT') or PORT}"


def read_token():
    try:
        with open(os.path.join(paths.troupe_home(), "face.token"), encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:
        return ""


def post(route, body, timeout):
    """POST JSON to the Face; returns the decoded JSON reply or None on any failure."""
    try:
        req = urllib.request.Request(
            base_url() + route, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "X-Troupe-Token": read_token()})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return None


def inbox_path():
    events = paths.events_dir() if hasattr(paths, "events_dir") else os.path.join(paths.troupe_home(), "events")
    os.makedirs(events, exist_ok=True)
    return os.path.join(events, "inbox.jsonl")


def emit(obj):
    print(json.dumps(obj))


# ---------- event ----------
def on_event(data):
    if post("/api/hook", data, timeout=1) is not None:
        return
    try:
        with open(inbox_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), "hook": data}) + "\n")
    except Exception:
        pass


# ---------- approve ----------
def _session_rule(data):
    """Rule that allows this tool for the rest of the session. UNCONFIRMED: `updatedPermissions` shape is from memory
    of the hooks docs (https://code.claude.com/docs/en/hooks); prefer Claude's own permission_suggestions when sent."""
    sugg = data.get("permission_suggestions")
    if isinstance(sugg, list) and sugg:
        return [dict(s, destination="session") if isinstance(s, dict) else s for s in sugg]
    return [{"type": "addRules", "behavior": "allow", "destination": "session",
             "rules": [{"toolName": data.get("tool_name") or ""}]}]


def on_approve(data):
    reply = post("/api/hook/approval", {
        "tool": data.get("tool_name"), "tool_name": data.get("tool_name"), "input": data.get("tool_input"),
        "session": data.get("session_id"), "chat_id": os.environ.get("TROUPE_FACE_CHAT", ""), "cwd": data.get("cwd"), "source": "claude"}, timeout=LONG_POLL)
    decision = (reply or {}).get("decision")
    if decision in ("allow", "allow_session", "allow_accept_edits"):
        out = {"behavior": "allow"}
        if decision == "allow_session":
            out["updatedPermissions"] = _session_rule(data)
        emit({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": out}})
    elif decision == "deny":
        emit({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
            "behavior": "deny", "message": (reply.get("reason") or "Denied in troupe Face")}}})
    # anything else (Face down, no answer): print nothing, Claude Code asks as usual


# ---------- ask ----------
def format_answers(answers):
    return "; ".join(f"{q} -> {a if isinstance(a, str) else ', '.join(map(str, a))}" for q, a in answers.items())


def on_ask(data):
    if data.get("tool_name") != "AskUserQuestion":
        return
    tool_input = data.get("tool_input") or {}
    reply = post("/api/hook/question", {
        "questions": tool_input.get("questions") or [], "session": data.get("session_id"), "chat_id": os.environ.get("TROUPE_FACE_CHAT", ""),
        "cwd": data.get("cwd"), "source": "claude"}, timeout=LONG_POLL)
    answers = (reply or {}).get("answers")
    if not isinstance(answers, dict) or not answers:
        return
    emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"User answered: {format_answers(answers)}"}})


MODES = {"event": on_event, "approve": on_approve, "ask": on_ask}


def read_input():
    try:
        data = json.load(sys.stdin)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def run_mode(mode, data):
    """Entry used by troupe.guard (it already parsed stdin). Never raises."""
    handler = MODES.get(mode)
    if handler:
        try:
            handler(data)
        except Exception as exc:
            print(f"troupe hook {mode} error: {exc}", file=sys.stderr)


def run(argv):
    run_mode(argv[0] if argv else "", read_input())
    return 0
