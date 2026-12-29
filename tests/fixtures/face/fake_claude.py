#!/usr/bin/env python3
"""Synthetic stand-in for `claude`: mimics `claude -p` stream-json and `claude agents --json --all`. No network, no model."""
import json
import os
import sys

argv = sys.argv[1:]
out = os.environ.get("FAKE_ARGV_OUT")
if out:
    with open(out, "a") as fh:
        fh.write(json.dumps(argv) + "\n")


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


if argv[:1] == ["agents"]:
    emit_list = json.loads(os.environ.get("FAKE_AGENTS", "[]"))
    print(json.dumps(emit_list))
    sys.exit(0)
if argv[:1] in (["stop"], ["logs"], ["respawn"]):
    print(f"{argv[0]} ok {argv[1] if len(argv) > 1 else ''}")
    sys.exit(0)

sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else (
    ("forked-" if "--fork-session" in argv else "") + argv[argv.index("--resume") + 1] if "--resume" in argv else "sid0")
first = True
for line in sys.stdin:
    msg = json.loads(line)
    text = msg["message"]["content"][-1]["text"]
    if first:
        emit({"type": "system", "subtype": "init", "session_id": sid, "model": "fake-model",
              "tools": ["Bash"], "slash_commands": ["compact"], "agents": ["scout"], "skills": [], "mcp_servers": []})
        first = False
    emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "He"}}})
    emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "llo"}}})
    emit({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Hello " + text},
        {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "ls"}}]}})
    emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "a.txt"}]}})
    emit({"type": "assistant", "parent_tool_use_id": "tu9", "message": {"content": [{"type": "text", "text": "sub"}]}})
    emit({"type": "result", "subtype": "success", "session_id": sid, "result": "Hello " + text,
          "usage": {"input_tokens": 3, "output_tokens": 4}, "total_cost_usd": 0.0, "is_error": False})
