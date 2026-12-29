"""Approval broker: approval and question requests that wait for a click in the Face.

One broker per hub (shared by the HTTP routes, the Codex connector and the hook long-polls).
Answers: approvals {"decision": "allow|allow_session|deny", "reason"?}; questions {"answers": {"<question>": "<label>"}}.
Stdlib only.
"""
import threading
import time
import uuid

EVENT_KIND = {"approval": "approval_request", "question": "question"}
RESULT_KIND = {"approval": "approval_result", "question": "answer"}
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def _clip(text, n=200):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


class Approvals:
    _lock = threading.Lock()

    def __new__(cls, hub=None):
        # One broker per hub, so the server and the connectors never hold different pending tables.
        with cls._lock:
            existing = getattr(hub, "_troupe_approvals", None) if hub is not None else None
            if existing is not None:
                return existing
            self = super().__new__(cls)
            self._ready = False
            if hub is not None:
                try:
                    hub._troupe_approvals = self
                except Exception:
                    pass
            return self

    def __init__(self, hub=None):
        if self._ready:
            return
        self.hub = hub
        self._pending = {}   # req_id -> {"kind", "payload", "event", "answer", "created"}
        self._session_rules = set()   # (chat or session, tool key) the user chose "Allow for session" on
        self._mu = threading.Lock()
        self._ready = True

    @classmethod
    def for_hub(cls, hub):
        return cls(hub)

    def _emit(self, **event):
        if self.hub is None:
            return None
        try:
            return self.hub.emit(event)
        except Exception:
            return None

    def create(self, kind, payload):
        """kind: "approval" | "question". Returns the request id; emits approval_request / question."""
        kind = "question" if kind == "question" else "approval"
        req_id = uuid.uuid4().hex[:12]
        payload = dict(payload or {})
        with self._mu:
            self._pending[req_id] = {"kind": kind, "payload": payload, "event": threading.Event(),
                                     "answer": None, "created": time.time()}
        if kind == "approval":
            summary = f"Approval wanted: {payload.get('tool') or payload.get('tool_name') or 'tool'}"
        else:
            qs = payload.get("questions") or []
            first = qs[0].get("question") if qs and isinstance(qs[0], dict) else ""
            summary = f"Question: {first}"
        self._emit(source=payload.get("source", "face"), session=payload.get("session", ""),
                   kind=EVENT_KIND[kind], node=f"req-{req_id}", summary=_clip(summary),
                   data=dict(payload, id=req_id, req_kind=kind))
        return req_id

    def wait(self, req_id, timeout):
        """Block until resolved; None on timeout or unknown id."""
        with self._mu:
            item = self._pending.get(req_id)
        if not item:
            return None
        item["event"].wait(timeout)
        return item["answer"]

    @staticmethod
    def rule_key(payload):
        """What "Allow for session" covers: this chat + this tool. A shell is kept to the exact command, so allowing
        `git status` never lets a later `rm -rf` through."""
        payload = payload or {}
        owner = payload.get("chat_id") or payload.get("session") or ""
        tool = payload.get("tool") or payload.get("tool_name") or ""
        if not owner or not tool:
            return None
        inp = payload.get("input") if isinstance(payload.get("input"), dict) else {}
        if tool in ("Bash", "PowerShell"):
            tool += ":" + " ".join(str(inp.get("command") or "").split())
        return (owner, tool)

    def session_allows(self, payload):
        key = self.rule_key(payload)
        with self._mu:
            return key is not None and key in self._session_rules

    def resolve(self, req_id, answer):
        with self._mu:
            item = self._pending.get(req_id)
            if not item or item["event"].is_set():
                return False
            item["answer"] = dict(answer or {})
            item["event"].set()
            if item["kind"] == "approval" and item["answer"].get("decision") == "allow_session":
                key = self.rule_key(item["payload"])
                if key:
                    self._session_rules.add(key)
            if item["kind"] == "approval" and item["answer"].get("accept_edits"):
                # plan approved with "auto-accept edits" (the terminal's option 1): edits in this chat stop asking
                for tool in EDIT_TOOLS:
                    key = self.rule_key(dict(item["payload"], tool=tool, tool_name=tool))
                    if key:
                        self._session_rules.add(key)
        payload = item["payload"]
        if item["kind"] == "approval":
            summary = f"{item['answer'].get('decision', '?')}: {payload.get('tool') or payload.get('tool_name') or 'tool'}"
        else:
            summary = "answered"
        self._emit(source=payload.get("source", "face"), session=payload.get("session", ""),
                   kind=RESULT_KIND[item["kind"]], node=f"req-{req_id}", summary=_clip(summary),
                   data=dict(item["answer"], id=req_id))
        return True

    def pending(self):
        with self._mu:
            return [dict(v["payload"], id=k, req_kind=v["kind"]) for k, v in self._pending.items()
                    if not v["event"].is_set()]

    def discard(self, req_id):
        """Forget a finished request (callers do this after reading the answer)."""
        with self._mu:
            self._pending.pop(req_id, None)
