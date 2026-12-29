#!/usr/bin/env python3
"""Synthetic `codex app-server` JSON-RPC peer: one turn with a command-approval round-trip. No network, no model."""
import json
import sys


def send(obj):
    sys.stdout.write(json.dumps(dict(obj, jsonrpc="2.0")) + "\n")
    sys.stdout.flush()


def note(method, params):
    send({"method": method, "params": params})


if sys.argv[1:2] != ["app-server"]:
    sys.exit(2)
for line in sys.stdin:
    msg = json.loads(line)
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"id": rid, "result": {"userAgent": "fake"}})
    elif method == "thread/start":
        send({"id": rid, "result": {"thread": {"id": "thr1"}, "model": "gpt-fake"}})
    elif method == "thread/list":
        send({"id": rid, "result": {"data": [{"id": "thr1", "name": "Old chat", "cwd": "/tmp", "updatedAt": 5}]}})
    elif method == "turn/start":
        send({"id": rid, "result": {"turn": {"id": "t1"}}})
        note("turn/started", {"threadId": "thr1", "turn": {"id": "t1"}})
        note("item/agentMessage/delta", {"threadId": "thr1", "turnId": "t1", "itemId": "m1", "delta": "Run"})
        note("item/started", {"threadId": "thr1", "turnId": "t1", "item": {"type": "commandExecution", "id": "c1", "command": "ls"}})
        send({"id": "srv1", "method": "item/commandExecution/requestApproval",
              "params": {"threadId": "thr1", "turnId": "t1", "itemId": "c1", "command": "ls", "startedAtMs": 1}})
    elif rid == "srv1":   # the approval answer
        decision = (msg.get("result") or {}).get("decision")
        note("item/completed", {"threadId": "thr1", "turnId": "t1", "item": {"type": "commandExecution", "id": "c1",
                                "command": "ls", "status": "completed", "aggregatedOutput": "a.txt", "exitCode": 0}})
        note("item/completed", {"threadId": "thr1", "turnId": "t1", "item": {"type": "agentMessage", "id": "m1", "text": "decision=" + str(decision)}})
        note("turn/completed", {"threadId": "thr1", "turn": {"id": "t1", "status": "completed"}})
    elif rid is not None:
        send({"id": rid, "result": {}})
