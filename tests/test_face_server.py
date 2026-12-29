import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FIX = os.path.join(ROOT, "tests", "fixtures", "face")
S1 = "11111111-aaaa-4aaa-8aaa-111111111111"
S2 = "22222222-bbbb-4bbb-8bbb-222222222222"

from tests import on_linux, symlink
from troupe import scrub  # noqa: E402
from troupe.face import server, sessions  # noqa: E402
from troupe.face.hub import Hub  # noqa: E402
from troupe.face.watchers import SeenIds, Watchers  # noqa: E402


class FaceCase(unittest.TestCase):
    """Temp HOME + TROUPE_HOME, synthetic Claude files copied in from tests/fixtures/face."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        self.th = os.path.join(tmp.name, "troupe")
        os.makedirs(self.home)
        env = mock.patch.dict(os.environ, {"HOME": self.home, "TROUPE_HOME": self.th,
                                           "CODEX_HOME": os.path.join(self.home, ".codex")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self.claude = os.path.join(self.home, ".claude")
        shutil.copytree(os.path.join(FIX, "claude", "projects"), os.path.join(self.claude, "projects"))
        self.touch(self.claude)

    @staticmethod
    def touch(root):
        """copytree keeps the fixtures' old mtimes; the tests want freshly written files."""
        for base, _dirs, files in os.walk(root):
            for f in files:
                os.utime(os.path.join(base, f))

    def add_court(self):
        shutil.copytree(os.path.join(FIX, "kingdom"), os.path.join(self.claude, "kingdom"))
        self.touch(os.path.join(self.claude, "kingdom"))

    def events(self, hub, kind):
        return [e for e in hub.history(time.strftime("%Y-%m-%d", time.gmtime())) if e["kind"] == kind] or \
               [e for e in hub._ring if e["kind"] == kind]


class WatcherFlowTests(FaceCase):
    def test_fixture_becomes_flow_with_parallel_scouts_builder_judge_end(self):
        self.add_court()
        hub = Hub()
        w = Watchers(hub, backfill=False)
        w.tick()
        flows = hub.flows.list(session=S1)
        self.assertEqual(len(flows), 1)
        flow = flows[0]
        self.assertEqual(flow["title"], "Build the widget parser (R1 R2)")
        nodes = {n["id"]: n for n in flow["nodes"]}
        workers = [n for n in flow["nodes"] if n["kind"] == "worker"]
        self.assertEqual(len(workers), 4)
        by_type = {n["worker"]["type"]: n for n in workers}
        scouts = [by_type["Khoji_Scout_5"], by_type["Khoji_Scout_6"]]
        self.assertEqual(scouts[0]["level"], scouts[1]["level"])           # parallel
        self.assertNotEqual(scouts[0]["lane"], scouts[1]["lane"])
        builder, judge = by_type["Mistri_Test_Ram_6"], by_type["Nyayadhish_Test_Rao_4"]
        self.assertGreater(builder["level"], scouts[0]["level"])
        self.assertGreater(judge["level"], builder["level"])
        self.assertTrue(all(n["state"] == "done" for n in workers))
        self.assertTrue(all(n["tools"] >= 1 for n in workers))              # agent transcripts tail -> tool counts
        self.assertEqual(builder["model"], "claude-haiku-x")
        self.assertEqual(sorted(builder["ledger_ids"]), ["R1", "R2"])
        decisions = [n for n in flow["nodes"] if n["kind"] == "decision"]
        self.assertEqual([d["label"] for d in decisions], ["PASS"])
        self.assertEqual(nodes["end"]["state"], "done")
        self.assertIn("All done", nodes["end"]["sub"])
        self.assertEqual(nodes["ledger"]["sub"], "1/2 done")
        self.assertIn(judge["id"], [e["from"] for e in flow["edges"]])
        self.assertTrue(any(e["to"] == "end" for e in flow["edges"]))
        sess1 = hub.session_state(S1)
        self.assertTrue(sess1["rc"])
        self.assertEqual(sess1["title"], "Widget parser build")
        self.assertEqual(sess1["cwd"], "/work/demo/app")

    def test_court_events_from_fixture(self):
        self.add_court()
        hub = Hub()
        Watchers(hub, backfill=False).tick()
        court = hub.court.snapshot()
        self.assertEqual(court["ratings"][-1]["worker"], "Mistri_Test_Ram_6")
        self.assertEqual(court["ratings"][-1]["score"], 8)
        self.assertEqual(court["morale"]["Mistri_Test_Ram_6"]["gold"], 120)
        self.assertEqual(court["ratings"][-1]["lesson"], "add the missing test")

    def test_ledger_change_emits_ledger_update(self):
        self.add_court()
        hub = Hub()
        w = Watchers(hub, backfill=False)
        w.tick()
        path = os.path.join(self.claude, "kingdom", "runs", S1 + ".md")
        with open(path, "a") as fh:
            fh.write("- [~] R3 Ship it - awaiting the user\n")
        os.utime(path, (time.time() + 5, time.time() + 5))
        w.tick()
        updates = [e for e in hub._ring if e["kind"] == "ledger_update" and e["session"] == S1]
        self.assertEqual(len(updates[-1]["data"]["items"]), 3)
        self.assertEqual(updates[-1]["data"]["items"][-1]["state"], "waiting")
        self.assertEqual(hub.flows.list(session=S1)[0]["nodes"][1]["state"], "waiting")

    def test_backfill_indexes_history_without_flood_then_reads_appended_bytes(self):
        hub = Hub()
        w = Watchers(hub, backfill=True)
        w.tick()
        self.assertEqual([e for e in hub._ring if e["kind"] in ("order", "worker_start", "tool")], [])
        path = os.path.join(self.claude, "projects", "-work-demo-app", S2 + ".jsonl")
        line = {"type": "user", "sessionId": S2, "cwd": "/work/demo/app", "timestamp": "2026-11-13T10:00:00.000Z",
                "uuid": "n1", "message": {"role": "user", "content": "A brand new order"}}
        with open(path, "a") as fh:
            fh.write(json.dumps(line)[:40])            # half a line is carried over, not lost or crashed on
        w.tick()
        self.assertEqual([e for e in hub._ring if e["kind"] == "order"], [])
        with open(path, "a") as fh:
            fh.write(json.dumps(line)[40:] + "\n")
        w.tick()
        orders = [e for e in hub._ring if e["kind"] == "order"]
        self.assertEqual([o["data"]["prompt"] for o in orders], ["A brand new order"])

    def test_loop_and_heavy_alerts(self):
        hub = Hub()
        w = Watchers(hub, backfill=False)
        path = os.path.join(self.claude, "projects", "-work-demo-app", "33333333-cccc-4ccc-8ccc-333333333333.jsonl")
        rows = []
        for i in range(3):
            rows.append({"type": "assistant", "sessionId": "s3", "timestamp": "2026-11-13T11:00:0%d.000Z" % i,
                         "message": {"id": "m%d" % i, "model": "x", "content": [
                             {"type": "tool_use", "id": "t%d" % i, "name": "Read", "input": {"file_path": "/a/b.py"}}],
                             "usage": {"input_tokens": 10, "output_tokens": 5}}})
        rows.append({"type": "assistant", "sessionId": "s3", "timestamp": "2026-11-13T11:00:09.000Z",
                     "message": {"id": "big", "model": "x", "content": [{"type": "text", "text": "big step"}],
                                 "usage": {"input_tokens": 15000, "output_tokens": 9000}}})
        with open(path, "w") as fh:
            fh.write("\n".join(json.dumps(r) for r in rows) + "\n")
        w.tick()
        reasons = sorted(e["data"]["reason"] for e in hub._ring if e["kind"] == "alert")
        self.assertEqual(reasons, ["heavy", "loop"])
        self.assertEqual(len(hub.court.alerts), 2)

    def test_garbage_never_crashes(self):
        hub = Hub()
        w = Watchers(hub, backfill=False)
        bad = os.path.join(self.claude, "projects", "-work-demo-app", "44444444-dddd-4ddd-8ddd-444444444444.jsonl")
        with open(bad, "wb") as fh:
            fh.write(b'\xff\xfe{"type": "assistant", "message": 5}\n[1,2]\n{"type":"user","message":{"content":[1,null]}}\n')
        w.tick()
        w.tick()


class HookTests(FaceCase):
    def test_hook_json_becomes_events_and_dedupes_tools(self):
        hub = Hub()
        mapper = server.HookMapper(SeenIds())
        sid = "sess-h1"
        feed = [
            {"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": "Fix the thing", "cwd": "/work/demo/app"},
            {"hook_event_name": "SubagentStart", "session_id": sid, "agent_id": "ag1", "agent_type": "Khoji_Scout_5"},
            {"hook_event_name": "PreToolUse", "session_id": sid, "agent_id": "ag1", "agent_type": "Khoji_Scout_5",
             "tool_name": "Read", "tool_input": {"file_path": "/x/y.py"}, "tool_use_id": "tu9"},
            {"hook_event_name": "PreToolUse", "session_id": sid, "agent_id": "ag1", "agent_type": "Khoji_Scout_5",
             "tool_name": "Read", "tool_input": {"file_path": "/x/y.py"}, "tool_use_id": "tu9"},
            {"hook_event_name": "Notification", "session_id": sid, "message": "Needs your permission"},
            {"hook_event_name": "SubagentStop", "session_id": sid, "agent_id": "ag1", "agent_type": "Khoji_Scout_5",
             "last_assistant_message": "found it"},
            {"hook_event_name": "Stop", "session_id": sid, "last_assistant_message": "all good"},
            {"hook_event_name": "SomethingNew", "session_id": sid},
            "not a dict",
        ]
        for raw in feed:
            for e in mapper.map(raw):
                hub.emit(e)
        kinds = [e["kind"] for e in hub._ring]
        self.assertEqual(kinds, ["order", "worker_start", "tool", "question", "worker_end", "answer", "turn_end"])
        flow = hub.flows.list(session=sid)[0]
        scout = [n for n in flow["nodes"] if n["kind"] == "worker"][0]
        self.assertEqual((scout["state"], scout["tools"], scout["now"]), ("done", 1, ""))
        self.assertEqual(scout["worker"]["type"], "Khoji_Scout_5")
        self.assertEqual(flow["nodes"][-1]["state"], "done")
        self.assertEqual(hub.session_state(sid)["state"], "idle")


class SessionTests(FaceCase):
    def index(self):
        return sessions.SessionIndex(lambda: {})

    def test_index_titles_cwd_rc_and_live(self):
        rows = {r["id"]: r for r in self.index().list()}
        a, b = rows[S1], rows[S2]
        self.assertEqual((a["title"], a["cwd"], a["repo"], a["branch"], a["rc"]),
                         ("Widget parser build", "/work/demo/app", "app", "main", True))
        self.assertEqual(b["title"], "Explain the zebra caching layer")   # no ai-title -> first prompt
        self.assertFalse(b["rc"])
        self.assertTrue(a["live"] and b["live"])                           # files were just written
        self.assertGreater(a["spend"], 0)
        old = os.path.join(self.claude, "projects", "-work-demo-app", S2 + ".jsonl")
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        self.assertFalse({r["id"]: r for r in self.index().list()}[S2]["live"])

    def test_search_title_repo_and_content(self):
        idx = self.index()
        self.assertEqual([r["id"] for r in idx.list(q="widget")], [S1])
        self.assertEqual({r["id"] for r in idx.list(q="app")}, {S1, S2})        # repo name
        hits = idx.list(q="stripes")                                           # only inside a message
        self.assertEqual([(r["id"], r["match"]) for r in hits], [(S2, "content")])
        self.assertIn("stripes", hits[0]["snippet"])
        self.assertEqual(len(idx.list(limit=1)), 1)
        self.assertEqual(idx.list(q="nothing-like-this"), [])

    def test_transcript_normaliser_and_subagent(self):
        data = sessions.transcript(self.index(), "claude", S2)
        kinds = [m["kind"] for m in data["messages"]]
        self.assertEqual(kinds, ["text", "thinking", "text", "tool"])
        tool = data["messages"][-1]
        self.assertEqual((tool["tool"], tool["input"]["file_path"], tool["output"]), ("Read", "/work/demo/app/cache.py", "print('cache')"))
        self.assertEqual(data["messages"][0]["role"], "user")
        self.assertEqual(data["meta"]["title"], "Explain the zebra caching layer")
        full = sessions.transcript(self.index(), "claude", S1)
        self.assertEqual([s["agent_type"] for s in full["meta"]["subagents"]],
                         ["Khoji_Scout_5", "Khoji_Scout_6", "Mistri_Test_Ram_6", "Nyayadhish_Test_Rao_4"])
        sub = sessions.transcript(self.index(), "claude", "a3")
        self.assertTrue(sub["meta"]["subagent"])
        self.assertEqual(sub["meta"]["agent_type"], "Mistri_Test_Ram_6")
        self.assertEqual(sub["messages"][1]["tool"], "Write")
        self.assertIsNone(sessions.transcript(self.index(), "claude", "../etc/passwd"))
        self.assertIsNone(sessions.transcript(self.index(), "claude", "missing-id"))

    def test_codex_index_fallback(self):
        os.makedirs(os.path.join(self.home, ".codex"))
        with open(os.path.join(self.home, ".codex", "session_index.jsonl"), "w") as fh:
            fh.write(json.dumps({"id": "cx-1", "thread_name": "Refactor the zebra", "updated_at": "2026-11-12T10:00:00Z"}) + "\n")
        rows = self.index().list(source="codex")
        self.assertEqual([(r["source"], r["id"], r["title"]) for r in rows], [("codex", "cx-1", "Refactor the zebra")])


class ServerTests(FaceCase):
    def setUp(self):
        super().setUp()
        self.face = server.FaceServer(port=0, watch=False, background=False).start()
        self.addCleanup(self.face.stop)
        self.base = f"http://127.0.0.1:{self.face.port}"

    def call(self, method, path, body=None, token=True):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-Troupe-Token": self.face.token} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_token_file_and_401(self):
        tp = os.path.join(self.th, "face.token")
        if os.name == "posix":          # Windows keeps files in the user's profile private by itself
            self.assertEqual(oct(os.stat(tp).st_mode & 0o777), "0o600")
        with open(tp) as fh:
            self.assertEqual(fh.read().strip(), self.face.token)
        self.assertEqual(self.call("GET", "/api/state", token=False)[0], 401)

    def test_guide_source_questions_persist_and_ai_is_explicit(self):
        from troupe.face import guide
        status, page = self.call("GET", "/guide", token=False)
        self.assertEqual(status, 200)
        self.assertIn(b"System Guide", page)
        self.assertEqual(self.call("GET", "/api/guide", token=False)[0], 401)
        status, content = self.call("GET", "/api/guide")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(content["sections"]), 8)
        self.assertTrue(any(f["path"] == "troupe/bus.py" for f in content["files"]))
        self.assertEqual(self.call("GET", "/api/guide/source?path=troupe%2Fbus.py")[1]["path"], "troupe/bus.py")
        self.assertEqual(self.call("GET", "/api/guide/source?path=..%2Fprivate.json")[0], 400)
        with mock.patch.object(guide, "_claude_answer", side_effect=AssertionError("unexpected model call")):
            status, row = self.call("POST", "/api/guide/ask", {
                "question": "How does SQLite claim a task?", "selection": "claim(task_id, name)",
                "source_path": "troupe/bus.py"})
        self.assertEqual(status, 200)
        self.assertIn("guarded UPDATE", row["answer"])
        self.assertIn("troupe/bus.py", row["files"])
        self.assertEqual(row["source_path"], "troupe/bus.py")
        self.assertEqual(self.call("POST", "/api/guide/ask", {"question": "Why?", "source_path": "../secret"})[0], 400)
        self.assertEqual(self.call("GET", "/api/guide/knowledge")[1][0]["id"], row["id"])
        with mock.patch.object(guide, "_claude_answer", return_value=("One mocked model answer", {"usage": {}, "reported_cost_usd": None})) as ai:
            status, enriched = self.call("POST", f"/api/guide/knowledge/{row['id']}/ai", {})
            self.assertEqual((status, enriched["ai_answer"]), (200, "One mocked model answer"))
            ai.assert_called_once()
        self.assertEqual(self.call("GET", "/api/guide/knowledge")[1][0]["ai_answer"], "One mocked model answer")
        self.assertEqual(self.call("POST", f"/api/guide/knowledge/{row['id']}/delete", {})[0], 200)
        self.assertEqual(self.call("GET", "/api/guide/knowledge")[1], [])

    def test_guide_speech_uses_local_voice_only_on_click(self):
        from troupe.alex import voice
        with mock.patch.object(voice, "speak", return_value=True) as speak, mock.patch.object(voice, "stop") as stop:
            self.assertEqual(self.call("POST", "/api/guide/speak", {"text": "Hello Mr. Smith"})[0], 200)
            speak.assert_called_once_with("Hello Mr. Smith")
            self.assertEqual(self.call("POST", "/api/guide/speak/stop", {})[0], 200)
            stop.assert_called_once()
        self.assertEqual(self.call("POST", "/api/guide/speak", {"text": ""})[0], 400)
        self.assertEqual(self.call("GET", "/api/sessions", token=False)[0], 401)
        self.assertEqual(self.call("POST", "/api/hook", {}, token=False)[0], 401)
        self.assertEqual(self.call("GET", "/api/state?t=wrong", token=False)[0], 401)
        self.assertEqual(self.call("GET", "/api/state?t=" + self.face.token, token=False)[0], 200)
        status, state = self.call("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(sorted(state), ["chats", "court", "flows", "repos", "sessions"])

    def test_static_without_token_and_no_traversal(self):
        status, body = self.call("GET", "/", token=False)
        self.assertEqual(status, 200)
        self.assertIn(b"<html", body.lower() if isinstance(body, bytes) else b"")
        self.assertEqual(self.call("GET", "/static/styles.css", token=False)[0], 200)
        self.assertEqual(self.call("GET", "/static/../server.py", token=False)[0], 404)
        self.assertEqual(self.call("GET", "/static/%2e%2e/server.py", token=False)[0], 404)
        conn = http.client.HTTPConnection("127.0.0.1", self.face.port, timeout=5)
        conn.request("GET", "/api/state", headers={"Host": "evil.example", "X-Troupe-Token": self.face.token})
        self.assertEqual(conn.getresponse().status, 403)

    def test_pages_only_run_their_own_scripts_and_cannot_be_framed(self):
        for name in ("/", "/home", "/control", "/guide", "/cosmos", "/live", "/alex"):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.face.port}{name}", timeout=10) as resp:
                html, head = resp.read().replace(b"\r\n", b"\n"), resp.headers
            policy = dict((part.split(" ", 1) for part in head["Content-Security-Policy"].split("; ")))
            own = html.count(b"<script>")
            self.assertEqual(policy["script-src"].count("sha256-"), own, name)
            self.assertNotIn("unsafe-inline", policy["script-src"])
            self.assertNotRegex(html, rb"<[^>]+\son[a-z]+=", f"{name}: an inline handler would not run")
            self.assertEqual((policy["frame-ancestors"], head["X-Frame-Options"], head["Referrer-Policy"]), ("'self'", "SAMEORIGIN", "no-referrer"))

    def test_links_from_outside_are_web_addresses_only(self):
        web = os.path.join(os.path.dirname(server.__file__), "web")
        for name, guard in (("home.js", "safeUrl(x.url) ?"), ("widgets/news.js", "ctx.safeUrl(it.url) ?"), ("widgets/mail.js", "ctx.safeUrl(m.link || m.web_link) ?")):
            with open(os.path.join(web, name), encoding="utf-8") as fh:
                self.assertIn(guard, fh.read(), name)

    def test_sse_delivers_emitted_event_and_replays_since(self):
        first = self.face.hub.emit({"kind": "order", "session": "sse1", "summary": "before", "data": {"prompt": "before"}})
        conn = http.client.HTTPConnection("127.0.0.1", self.face.port, timeout=10)
        conn.request("GET", f"/api/stream?t={self.face.token}&since={first['id'] - 1}")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream")
        threading.Timer(0.3, lambda: self.face.hub.emit(
            {"kind": "worker_start", "session": "sse1", "summary": "live one", "data": {"agent_id": "z"}})).start()
        seen = []
        deadline = time.time() + 8
        while time.time() < deadline and len([s for s in seen if s.startswith("data:")]) < 2:
            line = resp.fp.readline().decode().strip()
            if line:
                seen.append(line)
        conn.close()
        self.assertIn("event: order", seen)           # replayed from the ring (?since=)
        self.assertIn("event: worker_start", seen)    # delivered live
        data = [json.loads(s[6:]) for s in seen if s.startswith("data:")]
        self.assertEqual(data[-1]["summary"], "live one")

    def test_bus_post_and_validation(self):
        status, res = self.call("POST", "/api/bus", {"to": "claude-1", "body": "hello from the court", "sender": "face"})
        self.assertEqual(status, 200)
        self.assertEqual(res["to"], "claude-1")
        from troupe import bus
        inbox = bus.inbox("claude-1")
        self.assertEqual([m["body"] for m in inbox], ["hello from the court"])
        self.assertEqual(self.call("POST", "/api/bus", {"to": "x"})[0], 400)

    def test_hook_routes_emit_events(self):
        status, res = self.call("POST", "/api/hook", {"hook_event_name": "UserPromptSubmit", "session_id": "hk1",
                                                      "prompt": "do it", "cwd": "/work/demo/app"})
        self.assertEqual((status, res["events"]), (200, 1))
        self.call("POST", "/api/hook", {"hook_event_name": "SubagentStart", "session_id": "hk1", "agent_id": "q",
                                        "agent_type": "Khoji_Scout_5"})
        _, flows = self.call("GET", "/api/flows?session=hk1")
        self.assertEqual([n["kind"] for n in flows[0]["nodes"]], ["start", "worker", "end"])
        _, one = self.call("GET", "/api/flows/" + flows[0]["id"])
        self.assertEqual(one["id"], flows[0]["id"])
        self.assertEqual(self.call("GET", "/api/flows/nope")[0], 404)

    def test_approval_long_poll_roundtrip_and_question(self):
        out = {}

        def post(path, body, key):
            out[key] = self.call("POST", path, body)
        t1 = threading.Thread(target=post, args=("/api/hook/approval", {"tool": "Bash", "session": "ap1"}, "a"))
        t2 = threading.Thread(target=post, args=("/api/hook/question", {"questions": [{"question": "Which?"}], "session": "ap1"}, "q"))
        t1.start()
        t2.start()
        deadline = time.time() + 5
        while time.time() < deadline and len(self.face.approvals.pending()) < 2:
            time.sleep(0.05)
        pending = {p["req_kind"]: p["id"] for p in self.face.approvals.pending()}
        self.assertEqual(self.call("POST", f"/api/approvals/{pending['approval']}", {"decision": "maybe"})[0], 400)
        self.assertEqual(self.call("POST", f"/api/approvals/{pending['approval']}", {"decision": "allow_session"})[0], 200)
        self.assertEqual(self.call("POST", f"/api/questions/{pending['question']}", {"answers": {"Which?": "A"}})[0], 200)
        t1.join(5)
        t2.join(5)
        self.assertEqual(out["a"][1]["decision"], "allow_session")
        self.assertEqual(out["q"][1]["answers"], {"Which?": "A"})
        self.assertEqual(self.call("POST", "/api/approvals/none", {"decision": "deny"})[0], 404)

    def test_hook_approval_timeout_denies_and_closes_card(self):
        with mock.patch.object(server, "HOOK_WAIT", 0.2):
            status, res = self.call("POST", "/api/hook/approval", {"tool": "Bash", "session": "ap2"})
        self.assertEqual((status, res["decision"]), (200, "deny"))
        self.assertEqual([e["kind"] for e in self.face.hub._ring if e["session"] == "ap2"], ["approval_request", "approval_result"])

    def test_sessions_routes_and_actions(self):
        status, rows = self.call("GET", "/api/sessions?limit=5")
        self.assertEqual((status, len(rows)), (200, 2))
        self.assertEqual(self.call("GET", "/api/sessions?source=bad")[0], 400)
        self.assertEqual([r["id"] for r in self.call("GET", "/api/sessions?q=zebra&source=claude")[1]], [S2])
        status, data = self.call("GET", f"/api/sessions/claude/{S2}")
        self.assertEqual((status, len(data["messages"])), (200, 4))
        self.assertEqual(self.call("GET", "/api/sessions/claude/missing")[0], 404)
        status, res = self.call("POST", f"/api/sessions/claude/{S2}/action", {"action": "rename", "value": "Zebra talk"})
        self.assertEqual((status, res["title"]), (200, "Zebra talk"))
        self.assertEqual(self.call("GET", "/api/sessions?q=zebra%20talk")[1][0]["title"], "Zebra talk")
        status, res = self.call("POST", f"/api/sessions/claude/{S2}/action", {"action": "export"})
        self.assertEqual(status, 200)
        self.assertIn("zebra cache keeps stripes", res["markdown"])
        self.assertEqual(self.call("POST", f"/api/sessions/claude/{S2}/action", {"action": "bogus"})[0], 400)

    def test_settings_and_files_and_missing_connector(self):
        status, s = self.call("POST", "/api/settings", {"theme": "light", "repos": ["/work/demo/app"], "bogus": 1})
        self.assertEqual((status, s["theme"], s["repos"]), (200, "light", ["/work/demo/app"]))
        self.assertNotIn("bogus", self.call("GET", "/api/settings")[1])
        self.assertEqual(self.call("POST", "/api/settings", {"repos": "nope"})[0], 400)
        with open(os.path.join(self.th, "face", "settings.json")) as fh:
            self.assertEqual(json.load(fh)["theme"], "light")
        proj = os.path.join(self.claude, "projects", "-work-demo-app")
        status, files = self.call("GET", "/api/files?cwd=" + proj + "&q=" + S2[:8])
        self.assertEqual(status, 200)
        self.assertEqual(files, [S2 + ".jsonl"])
        self.assertIn(S2 + ".jsonl", self.call("GET", "/api/files?cwd=" + proj)[1])   # no git here: walks the folder
        self.assertEqual(self.call("GET", "/api/files?cwd=/no/such/dir")[0], 400)
        self.face.managers.pop("codex", None)
        self.assertEqual(self.call("POST", "/api/chat", {"ai": "codex", "cwd": proj})[0], 503)   # no connector, no longer a 403
        self.assertEqual(self.call("POST", "/api/chat/none/send", {"text": "x"})[0], 404)

    def test_new_chat_accepts_home_folder_and_sends_message(self):
        project = os.path.join(self.home, "Desktop", "demo")
        os.makedirs(project)

        class FakeChat:
            def __init__(self):
                self.cwd = None
                self.sent = []

            def start(self, cwd, **_kwargs):
                self.cwd = cwd
                return "fake-chat"

            def send(self, chat_id, text, attachments=None):
                self.sent.append((chat_id, text, attachments))

        fake = FakeChat()
        self.face.managers["claude"] = fake
        status, row = self.call("POST", "/api/chat", {"ai": "claude", "cwd": "~/Desktop/demo"})
        self.assertEqual((status, row["cwd"], fake.cwd), (200, project, project))
        self.assertEqual(self.call("POST", "/api/chat/fake-chat/send", {"text": "hi"}), (200, {"ok": True}))
        self.assertEqual(fake.sent, [("fake-chat", "hi", None)])

        self.face.settings["repos"] = [project]
        status, row = self.call("POST", "/api/chat", {"ai": "claude", "cwd": ""})
        self.assertEqual((status, row["cwd"]), (200, project))
        status, row = self.call("POST", "/api/chat", {"ai": "claude", "cwd": "~/gone"})
        self.assertEqual(status, 400)
        self.assertIn("~/gone", row["error"])


    def test_codex_new_chats_allowed_history_and_existing_chat_remain(self):
        fake = mock.Mock()
        self.face.managers["codex"] = fake
        self.face.index.codex = fake
        fake.start.return_value = "cx-new"
        status, row = self.call("POST", "/api/chat", {"ai": "codex", "cwd": self.home})
        self.assertEqual((status, row["chat_id"]), (200, "cx-new"))
        self.assertEqual(self.call("POST", "/api/chat", {"ai": "codex", "cwd": self.home, "resume": "old"})[0], 200)
        self.assertEqual(self.call("POST", "/api/sessions/codex/old/action", {"action": "fork"})[0], 200)
        self.assertEqual(fake.start.call_count, 3)
        self.assertEqual(self.call("GET", "/api/sessions?source=codex")[0], 200)
        fake.list_history.assert_not_called()
        self.face.chat_owner["existing"] = "codex"
        self.assertEqual(self.call("POST", "/api/chat/existing/send", {"text": "continue"})[0], 200)
        fake.send.assert_called_once_with("existing", "continue", None)
        self.assertEqual(self.call("POST", "/api/bus", {"to": "Codex_Engineer", "body": "new task"})[0], 403)
        self.assertEqual(self.call("POST", "/api/bus", {"to": "*", "body": "new task"})[0], 403)
        from troupe import bus
        bus.register("OGAT-3", kind="codex")
        self.assertEqual(self.call("POST", "/api/bus", {"to": "OGAT-3", "body": "new task"})[0], 403)



class FixtureScrubTests(unittest.TestCase):
    def test_fixtures_have_no_company_terms(self):
        # Private words live only in the developer's gitignored terms file (never in the public repo).
        terms_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".troupe", "scrub_terms.txt")
        terms = scrub.load_terms(terms_file) if os.path.exists(terms_file) else []
        terms = terms or ["example-private-term"]
        hits = scrub.scan([FIX], terms)
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()


class RunningOwnerTests(unittest.TestCase):
    def proc(self, root, pid, ppid, cmd, fds=()):
        d = os.path.join(root, str(pid))
        os.makedirs(os.path.join(d, "fd"))
        with open(os.path.join(d, "stat"), "w") as fh:
            fh.write(f"{pid} (claude) S {ppid} 0 0\n")
        with open(os.path.join(d, "cmdline"), "wb") as fh:
            fh.write(cmd.replace(" ", "\0").encode())
        for i, target in enumerate(fds):
            symlink(target, os.path.join(d, "fd", str(i)))

    def test_recent_file_alone_is_not_running_and_owners_are_told_apart(self):
        on_linux(self)
        import tempfile
        from troupe.face import sessions
        sid = "11111111-2222-3333-4444-555555555555"
        with tempfile.TemporaryDirectory() as root:
            self.proc(root, 10, 1, "claude -p --model sonnet")                      # unrelated claude
            self.assertIsNone(sessions.running_owner(sid, root, me=999))
            self.proc(root, 20, 5, "/x/claude --resume " + sid)                     # a VS Code / terminal chat
            self.assertEqual(sessions.running_owner(sid, root, me=999), "external")
        with tempfile.TemporaryDirectory() as root:
            self.proc(root, 30, 999, "/x/claude -p --resume " + sid)                # Face's own child
            self.assertEqual(sessions.running_owner(sid, root, me=999), "face")
        with tempfile.TemporaryDirectory() as root:
            self.proc(root, 40, 7, "/x/claude --verbose", fds=["/tmp/claude-1/proj/" + sid + "/tasks"])   # id only via open file
            self.assertEqual(sessions.running_owner(sid, root, me=999), "external")
