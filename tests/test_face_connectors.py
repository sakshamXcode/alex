import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FIX = os.path.join(ROOT, "tests", "fixtures", "face")
FAKE_CLAUDE = os.path.join(FIX, "fake_claude.py")
FAKE_CODEX = os.path.join(FIX, "fake_codex.py")

from tests import on_linux
from troupe import guard  # noqa: E402
from troupe.face import approve_mcp, background, hookcmd  # noqa: E402
from troupe.face.approvals import Approvals  # noqa: E402
from troupe.face.claude_chat import MODES, ClaudeChat  # noqa: E402
from troupe.face.codex_chat import CodexChat, find_codex  # noqa: E402


class StubHub:
    def __init__(self):
        self.events = []
        self.cv = threading.Condition()

    def emit(self, event):
        with self.cv:
            self.events.append(event)
            self.cv.notify_all()
        return event

    def wait_for(self, pred, timeout=10):
        end = time.time() + timeout
        with self.cv:
            while not any(pred(e) for e in self.events):
                left = end - time.time()
                if left <= 0:
                    raise AssertionError(f"timeout; got {[e['kind'] for e in self.events]}")
                self.cv.wait(left)
        return [e for e in self.events if pred(e)]

    def kinds(self):
        return [e["kind"] for e in self.events]


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self._old = {k: os.environ.get(k) for k in ("TROUPE_HOME", "TROUPE_FACE_URL", "FAKE_ARGV_OUT", "FAKE_AGENTS")}
        os.environ["TROUPE_HOME"] = self.home
        os.environ.pop("TROUPE_FACE_URL", None)
        self.argv_out = os.path.join(self.home, "argv.jsonl")
        os.environ["FAKE_ARGV_OUT"] = self.argv_out

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.home, ignore_errors=True)

    def spawns(self):
        with open(self.argv_out) as fh:
            return [json.loads(l) for l in fh]


class StubFace:
    """Tiny HTTP server standing in for the Face; records requests, replies with `reply`."""

    def __init__(self, reply):
        self.reply, self.requests = reply, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append((self.path, self.headers.get("X-Troupe-Token"), body))
                data = json.dumps(outer.reply).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def capture(fn, *args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args)
    return buf.getvalue().strip()


class TestClaudeChat(HomeCase):
    def make(self, **settings):
        self.hub = StubHub()
        return ClaudeChat(self.hub, dict({"claude_bin": FAKE_CLAUDE}, **settings))

    def test_turn_events_and_default_route(self):
        mgr = self.make()
        cid = mgr.start(self.home, model="sonnet", mode="plan")
        mgr.send(cid, "hi")
        self.hub.wait_for(lambda e: e["kind"] == "turn_end")
        kinds = self.hub.kinds()
        for k in ("session_update", "chat_delta", "chat_message", "tool", "turn_end"):
            self.assertIn(k, kinds)
        deltas = "".join(e["data"]["text"] for e in self.hub.events if e["kind"] == "chat_delta")
        self.assertEqual(deltas, "Hello")
        tools = [e["data"]["state"] for e in self.hub.events if e["kind"] == "tool"]
        self.assertEqual(tools, ["running", "done"])
        sub = [e for e in self.hub.events if e["kind"] == "chat_message" and e["data"].get("parent") == "tu9"]
        self.assertEqual(len(sub), 1)
        self.assertEqual(mgr.commands(cid)["slash_commands"], ["compact"])
        args = self.spawns()[0]
        self.assertIn("--permission-prompt-tool", args)
        self.assertEqual(args[args.index("--permission-prompt-tool") + 1], "mcp__troupe_face__approve")
        self.assertIn("troupe_face", args[args.index("--mcp-config") + 1])
        self.assertNotIn("--rc", args)
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertNotIn("PermissionRequest", settings["hooks"])
        ask = settings["hooks"]["PreToolUse"][0]
        self.assertEqual(ask["matcher"], "AskUserQuestion")
        self.assertEqual(ask["hooks"][0]["timeout"], 600)
        self.assertIn("--session-id", args)
        self.assertEqual(args[args.index("--permission-mode") + 1], "plan")
        mgr.close(cid)

    def test_hook_route(self):
        mgr = self.make(approval_route="hook")
        cid = mgr.start(self.home)
        mgr.send(cid, "hi")
        self.hub.wait_for(lambda e: e["kind"] == "turn_end")
        args = self.spawns()[0]
        self.assertNotIn("--permission-prompt-tool", args)
        settings = json.loads(args[args.index("--settings") + 1])
        hook = settings["hooks"]["PermissionRequest"][0]["hooks"][0]
        self.assertEqual(hook["timeout"], 600)
        self.assertTrue(hook["command"].endswith("hook approve"))
        mgr.close(cid)

    def test_option_change_resumes_and_fork(self):
        mgr = self.make()
        cid = mgr.start(self.home, resume="abc", fork=True)
        mgr.send(cid, "one")
        self.hub.wait_for(lambda e: e["kind"] == "turn_end")
        first = self.spawns()[0]
        self.assertIn("--fork-session", first)
        self.assertEqual(first[first.index("--resume") + 1], "abc")
        mgr.set_option(cid, "model", "opus")
        time.sleep(0.3)
        n = len(self.hub.events)
        mgr.send(cid, "two")
        self.hub.wait_for(lambda e: e["kind"] == "turn_end" and self.hub.events.index(e) >= n)
        second = self.spawns()[1]
        self.assertEqual(second[second.index("--model") + 1], "opus")
        self.assertEqual(second[second.index("--resume") + 1], "forked-abc")   # resumes the fork's own id
        self.assertNotIn("--fork-session", second)
        mgr.close(cid)

    def test_modes_match_cli_choices(self):
        self.assertEqual(MODES, ["acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"])
        mgr = self.make()
        cid = mgr.start(self.home)
        mgr.set_option(cid, "mode", "dontAsk")
        with self.assertRaises(ValueError):
            mgr.set_option(cid, "mode", "default")
        mgr.close(cid)

    def test_missing_binary_reports_error_not_crash(self):
        hub = StubHub()
        mgr = ClaudeChat(hub, {"claude_bin": "/nonexistent/claude"})
        with self.assertRaises(Exception):
            mgr.start(self.home)

    def test_interrupt_is_sigint(self):
        mgr = self.make()
        cid = mgr.start(self.home)
        mgr.interrupt(cid)   # must not raise
        mgr.close(cid)


class TestApprovals(unittest.TestCase):
    def test_round_trip_and_singleton(self):
        hub = StubHub()
        a = Approvals(hub)
        self.assertIs(a, Approvals.for_hub(hub))
        rid = a.create("approval", {"tool": "Bash", "input": {"command": "ls"}})
        self.assertEqual(hub.kinds(), ["approval_request"])
        threading.Timer(0.1, a.resolve, args=(rid, {"decision": "allow"})).start()
        self.assertEqual(a.wait(rid, 5), {"decision": "allow"})
        self.assertEqual(hub.kinds(), ["approval_request", "approval_result"])
        self.assertFalse(a.resolve(rid, {"decision": "deny"}))
        q = a.create("question", {"questions": [{"question": "Pick?"}]})
        self.assertEqual(hub.kinds()[-1], "question")
        self.assertIsNone(a.wait(q, 0.05))
        a.resolve(q, {"answers": {"Pick?": "A"}})
        self.assertEqual(hub.kinds()[-1], "answer")


class TestHooks(HomeCase):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.home, "face.token"), "w") as fh:
            fh.write("tok123\n")

    def face(self, reply):
        stub = StubFace(reply)
        self.addCleanup(stub.close)
        os.environ["TROUPE_FACE_URL"] = stub.url
        return stub

    def test_approve_allow_deny_session(self):
        data = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "s1"}
        stub = self.face({"decision": "allow"})
        out = json.loads(capture(hookcmd.on_approve, data))
        self.assertEqual(out["hookSpecificOutput"], {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}})
        self.assertEqual(stub.requests[0][0], "/api/hook/approval")
        self.assertEqual(stub.requests[0][1], "tok123")
        stub.reply = {"decision": "deny", "reason": "nope"}
        out = json.loads(capture(hookcmd.on_approve, data))
        self.assertEqual(out["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "nope"})
        stub.reply = {"decision": "allow_session"}
        out = json.loads(capture(hookcmd.on_approve, data))
        self.assertEqual(out["hookSpecificOutput"]["decision"]["updatedPermissions"][0]["destination"], "session")

    def test_ask_answers_denied_with_reason(self):
        stub = self.face({"answers": {"Which?": "Blue"}})
        data = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which?"}]}}
        out = json.loads(capture(hookcmd.on_ask, data))["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertEqual(out["permissionDecisionReason"], "User answered: Which? -> Blue")
        self.assertEqual(stub.requests[0][0], "/api/hook/question")
        self.assertEqual(capture(hookcmd.on_ask, {"tool_name": "Bash"}), "")

    def test_face_down_prints_nothing(self):
        os.environ["TROUPE_FACE_URL"] = "http://127.0.0.1:9"
        self.assertEqual(capture(hookcmd.on_approve, {"tool_name": "Bash"}), "")
        self.assertEqual(capture(hookcmd.on_ask, {"tool_name": "AskUserQuestion", "tool_input": {}}), "")

    def test_event_posts_or_falls_back_to_inbox(self):
        stub = self.face({})
        hookcmd.on_event({"hook_event_name": "Stop"})
        self.assertEqual(stub.requests[0][0], "/api/hook")
        self.assertFalse(os.path.exists(os.path.join(self.home, "events", "inbox.jsonl")))
        os.environ["TROUPE_FACE_URL"] = "http://127.0.0.1:9"
        t0 = time.time()
        hookcmd.on_event({"hook_event_name": "Stop", "n": 2})
        self.assertLess(time.time() - t0, 3)
        with open(os.path.join(self.home, "events", "inbox.jsonl")) as fh:
            rows = [json.loads(l) for l in fh]
        self.assertEqual(rows[0]["hook"]["n"], 2)

    def test_guard_delegation(self):
        for mode in ("event", "approve", "ask", "prompt", "stop"):
            self.assertIn(mode, guard.HANDLERS)
        self.face({"decision": "allow"})
        out = capture(guard.HANDLERS["approve"], {"tool_name": "Bash"})
        self.assertIn('"behavior": "allow"', out)


class TestApproveMcp(HomeCase):
    def test_tool_call_allow_and_deny(self):
        stub = StubFace({"decision": "allow"})
        self.addCleanup(stub.close)
        os.environ["TROUPE_FACE_URL"] = stub.url
        listed = approve_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(listed["result"]["tools"][0]["name"], "approve")
        msg = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
               "params": {"name": "approve", "arguments": {"tool_name": "Bash", "input": {"command": "ls"}}}}
        text = approve_mcp.handle(msg)["result"]["content"][0]["text"]
        self.assertEqual(json.loads(text), {"behavior": "allow", "updatedInput": {"command": "ls"}})
        stub.reply = {"decision": "deny", "reason": "no"}
        text = approve_mcp.handle(msg)["result"]["content"][0]["text"]
        self.assertEqual(json.loads(text), {"behavior": "deny", "message": "no"})
        os.environ["TROUPE_FACE_URL"] = "http://127.0.0.1:9"
        text = approve_mcp.handle(msg)["result"]["content"][0]["text"]
        self.assertEqual(json.loads(text)["behavior"], "deny")

    def test_stdio_serve(self):
        lines = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n"
                            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        out = io.StringIO()
        approve_mcp.serve(lines, out)
        replies = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "troupe_face")


class TestCodexChat(HomeCase):
    def test_finds_nvm_codex_without_shell_path(self):
        on_linux(self)
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            binary = os.path.join(home, ".nvm", "versions", "node", "v22.19.0", "bin", "codex")
            os.makedirs(os.path.dirname(binary))
            with open(binary, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(binary, 0o755)
            with mock.patch("troupe.face.codex_chat.shutil.which", return_value=None):
                self.assertEqual(os.path.normpath(find_codex()), binary)

    def test_turn_with_approval_round_trip(self):
        hub = StubHub()
        # the fake is a python script with a shebang, so it can be the codex binary directly
        mgr = CodexChat(hub, {"codex_bin": FAKE_CODEX})
        self.addCleanup(mgr.shutdown)
        tid = mgr.start(self.home, mode="auto")
        self.assertEqual(tid, "thr1")
        mgr.send(tid, "list files")
        req = hub.wait_for(lambda e: e["kind"] == "approval_request")[0]
        self.assertEqual(req["source"], "codex")
        self.assertEqual(req["data"]["tool"], "Bash")
        Approvals(hub).resolve(req["data"]["id"], {"decision": "allow_session"})
        hub.wait_for(lambda e: e["kind"] == "turn_end")
        msgs = [e["data"]["text"] for e in hub.events if e["kind"] == "chat_message" and e["data"]["role"] == "assistant"]
        self.assertEqual(msgs, ["decision=acceptForSession"])
        for k in ("chat_delta", "tool", "approval_result", "session_update"):
            self.assertIn(k, hub.kinds())
        self.assertEqual([e["data"]["state"] for e in hub.events if e["kind"] == "tool"], ["running", "done"])
        self.assertEqual(mgr.list_history()[0]["title"], "Old chat")

    def test_index_history_fallback(self):
        idx = os.path.join(self.home, "session_index.jsonl")
        with open(idx, "w") as fh:
            fh.write(json.dumps({"id": "a", "thread_name": "Alpha", "updated_at": "2026-01-01"}) + "\n")
            fh.write(json.dumps({"id": "b", "thread_name": "Beta", "updated_at": "2026-02-01"}) + "\n")
        mgr = CodexChat(StubHub(), {"codex_bin": "/nonexistent/codex", "codex_index": idx})
        self.assertEqual([r["id"] for r in mgr.list_history()], ["b", "a"])
        self.assertEqual([r["id"] for r in mgr.list_history("alp")], ["a"])


class TestBackground(HomeCase):
    def test_poll_emits_changes_only(self):
        hub = StubHub()
        bg = background.Background(hub, {"claude_bin": FAKE_CLAUDE})
        os.environ["FAKE_AGENTS"] = json.dumps([{"id": "a1", "sessionId": "s1", "name": "job", "state": "working",
                                                 "cwd": "/x", "kind": "background"}])
        self.assertEqual(bg.poll_once(), ["a1"])
        self.assertEqual(bg.poll_once(), [])
        os.environ["FAKE_AGENTS"] = json.dumps([{"id": "a1", "sessionId": "s1", "name": "job", "state": "waiting",
                                                 "waitingFor": "approval"}])
        self.assertEqual(bg.poll_once(), ["a1"])
        os.environ["FAKE_AGENTS"] = "[]"
        bg.poll_once()
        states = [e["data"]["state"] for e in hub.events]
        self.assertEqual(states, ["working", "waiting", "done"])
        self.assertEqual(hub.events[1]["data"]["waiting_for"], "approval")

    def test_actions_and_terminal_commands(self):
        bg = background.Background(StubHub(), {"claude_bin": FAKE_CLAUDE})
        res = bg.action("a1", "stop")
        self.assertTrue(res["ok"])
        self.assertIn("stop ok a1", res["output"])
        self.assertFalse(bg.action("a1", "explode")["ok"])
        which = lambda name: "/usr/bin/gnome-terminal" if name == "gnome-terminal" else None
        self.assertEqual(background.terminal_command(["claude", "--resume", "x"], which, os_name="linux"),
                         ["/usr/bin/gnome-terminal", "--", "claude", "--resume", "x"])
        self.assertIsNone(background.terminal_command(["x"], lambda n: None, os_name="linux"))

    def test_poll_failure_is_an_event(self):
        hub = StubHub()
        bg = background.Background(hub, {"claude_bin": "/nonexistent/claude"})
        self.assertEqual(bg.poll_once(), [])
        self.assertEqual(hub.kinds(), ["error"])


if __name__ == "__main__":
    unittest.main()
