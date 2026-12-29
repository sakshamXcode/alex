"""Minimal MCP server (JSON-RPC 2.0, newline-delimited JSON over stdio) exposing the team bus.

`serve(api)` takes the `troupe.bus` module so this file never imports it (no import cycle).
Only protocol messages go to stdout; diagnostics go to stderr.
"""
import json
import sys

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "troupe", "version": "0.1.0"}


def _schema(props, required):
    return {"type": "object", "properties": props, "required": required}


_S = {"type": "string"}

TOOLS = [
    {"name": "troupe_register", "description": "Announce yourself on the team bus.",
     "inputSchema": _schema({"name": _S, "kind": {"type": "string", "description": "claude, codex, gemini, ..."}},
                            ["name", "kind"])},
    {"name": "troupe_send", "description": "Send a message to an agent, or to '*' for everyone.",
     "inputSchema": _schema({"sender": _S, "to": _S, "body": _S, "thread": _S}, ["sender", "to", "body"])},
    {"name": "troupe_inbox", "description": "Read messages addressed to you (and broadcasts).",
     "inputSchema": _schema({"name": _S, "unread_only": {"type": "boolean", "default": True}}, ["name"])},
    {"name": "troupe_post_task", "description": "Post a task to the shared board.",
     "inputSchema": _schema({"poster": _S, "title": _S, "body": _S, "assignee": _S}, ["poster", "title", "body"])},
    {"name": "troupe_claim", "description": "Atomically claim an open task.",
     "inputSchema": _schema({"task_id": {"type": "integer"}, "name": _S}, ["task_id", "name"])},
    {"name": "troupe_done", "description": "Mark your claimed task done with a result.",
     "inputSchema": _schema({"task_id": {"type": "integer"}, "name": _S, "result": _S},
                            ["task_id", "name", "result"])},
    {"name": "troupe_tasks", "description": "List tasks, optionally by status (open, claimed, done).",
     "inputSchema": _schema({"status": _S}, [])},
    {"name": "troupe_who", "description": "List agents seen on the bus.",
     "inputSchema": _schema({}, [])},
]


def _call_tool(api, name, args):
    if name == "troupe_register":
        return api.register(args["name"], args["kind"])
    if name == "troupe_send":
        return api.send(args["sender"], args["to"], args["body"], args.get("thread"))
    if name == "troupe_inbox":
        return api.inbox(args["name"], bool(args.get("unread_only", True)))
    if name == "troupe_post_task":
        return api.post_task(args["poster"], args["title"], args["body"], args.get("assignee"))
    if name == "troupe_claim":
        return api.claim(args["task_id"], args["name"])
    if name == "troupe_done":
        return api.done(args["task_id"], args["name"], args["result"])
    if name == "troupe_tasks":
        return api.tasks(args.get("status"))
    if name == "troupe_who":
        return api.who()
    raise KeyError(name)


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(api, msg):
    """Return the response dict for one request, or None for notifications."""
    if not isinstance(msg, dict) or "method" not in msg:
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    method = msg["method"]
    msg_id = msg.get("id")
    is_notification = "id" not in msg
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                  "serverInfo": SERVER_INFO}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        try:
            data = _call_tool(api, name, params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": json.dumps(data, indent=2)}]}
            if isinstance(data, dict) and data.get("ok") is False:
                result["isError"] = True
        except KeyError as exc:
            if exc.args and exc.args[0] == name:
                return _error(msg_id, -32602, f"unknown tool: {name}")
            result = {"content": [{"type": "text", "text": f"missing argument: {exc}"}], "isError": True}
        except Exception as exc:  # tool failures are reported in-band, never crash the server
            result = {"content": [{"type": "text", "text": f"error: {exc}"}], "isError": True}
    elif is_notification:
        return None  # includes notifications/initialized and any other notification
    else:
        return _error(msg_id, -32601, f"method not found: {method}")
    if is_notification:
        return None
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def serve(api, stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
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
                reply = handle(api, msg)
            except Exception as exc:
                print(f"troupe: internal error: {exc}", file=sys.stderr)
                reply = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, "internal error")
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0
