"""Tiny stdio MCP server exposing the `approve` tool for `claude -p --permission-prompt-tool mcp__troupe_face__approve`.

The tool long-polls the Face (POST /api/hook/approval) and returns the decision as JSON text content.
UNCONFIRMED: the permission-prompt-tool response shape; coded to the most likely documented one,
{"behavior":"allow","updatedInput":{...}} / {"behavior":"deny","message":"..."} serialised as the text of one content item.
Face down -> deny (a prompt tool must answer; the tool is never silently allowed).
Run directly: python approve_mcp.py (newline-delimited JSON-RPC on stdio). Stdlib only.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from troupe import stdio  # noqa: E402
from troupe.face import hookcmd  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "troupe_face"
TOOL = {"name": "approve", "description": "Ask the user in the troupe Face whether a tool call may run.",
        "inputSchema": {"type": "object", "properties": {
            "tool_name": {"type": "string"}, "input": {"type": "object"}, "tool_use_id": {"type": "string"}},
            "required": ["tool_name", "input"]}}


def decide(args):
    """Return the permission-prompt-tool decision dict for one request."""
    tool_input = args.get("input") if isinstance(args.get("input"), dict) else {}
    reply = hookcmd.post("/api/hook/approval", {
        "tool": args.get("tool_name"), "tool_name": args.get("tool_name"), "input": tool_input,
        "tool_use_id": args.get("tool_use_id"), "session": os.environ.get("TROUPE_FACE_SESSION", ""),
        "chat_id": os.environ.get("TROUPE_FACE_CHAT", ""), "source": "claude"}, timeout=hookcmd.LONG_POLL)
    decision = (reply or {}).get("decision")
    if decision in ("allow", "allow_session", "allow_accept_edits"):
        return {"behavior": "allow", "updatedInput": tool_input}
    if decision == "deny":
        return {"behavior": "deny", "message": reply.get("reason") or "Denied in troupe Face"}
    return {"behavior": "deny", "message": "No answer from the troupe Face (unavailable or timed out)"}


def handle(msg):
    method, msg_id = msg.get("method"), msg.get("id")
    if "id" not in msg:
        return None
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                  "serverInfo": {"name": SERVER_NAME, "version": "0.1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        params = msg.get("params") or {}
        if params.get("name") != "approve":
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": "unknown tool"}}
        result = {"content": [{"type": "text", "text": json.dumps(decide(params.get("arguments") or {}))}]}
    else:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def serve(stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            reply = handle(msg) if isinstance(msg, dict) else None
        except Exception as exc:
            print(f"troupe_face mcp error: {exc}", file=sys.stderr)
            continue
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0


if __name__ == "__main__":
    stdio.utf8()
    sys.exit(serve())
