import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from troupe import bus  # noqa: E402


class BusTestBase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self._old = os.environ.get("TROUPE_HOME")
        os.environ["TROUPE_HOME"] = self.home

    def tearDown(self):
        if self._old is None:
            os.environ.pop("TROUPE_HOME", None)
        else:
            os.environ["TROUPE_HOME"] = self._old
        shutil.rmtree(self.home, ignore_errors=True)


class TestMessages(BusTestBase):
    def test_send_inbox_and_read_marking(self):
        bus.send("alice", "bob", "hello", thread="t1")
        msgs = bus.inbox("bob")
        self.assertEqual([m["body"] for m in msgs], ["hello"])
        self.assertEqual(msgs[0]["thread"], "t1")
        self.assertEqual(bus.inbox("bob"), [])  # now read
        again = bus.inbox("bob", unread_only=False)
        self.assertEqual(len(again), 1)
        self.assertTrue(again[0]["read"])
        self.assertEqual(bus.inbox("carol"), [])

    def test_broadcast(self):
        bus.send("alice", "*", "all hands")
        self.assertEqual(len(bus.inbox("bob")), 1)
        self.assertEqual(bus.inbox("bob"), [])  # bob read it
        self.assertEqual(len(bus.inbox("carol")), 1)  # carol still sees it
        self.assertEqual(bus.inbox("alice"), [])  # not echoed to the sender

    def test_register_and_who(self):
        bus.register("alice", "claude")
        bus.send("bob", "alice", "hi")
        names = {a["name"]: a["kind"] for a in bus.who()}
        self.assertEqual(names["alice"], "claude")
        self.assertIn("bob", names)


class TestTasks(BusTestBase):
    def test_claim_is_atomic(self):
        t = bus.post_task("alice", "do it", "details")
        self.assertTrue(bus.claim(t["id"], "bob")["ok"])
        second = bus.claim(t["id"], "carol")
        self.assertFalse(second["ok"])
        self.assertEqual(bus.tasks("claimed")[0]["assignee"], "bob")
        self.assertEqual(bus.tasks("open"), [])

    def test_done_only_by_claimer(self):
        t = bus.post_task("alice", "do it", "details")
        bus.claim(t["id"], "bob")
        self.assertFalse(bus.done(t["id"], "carol", "nope")["ok"])
        self.assertTrue(bus.done(t["id"], "bob", "finished")["ok"])
        row = bus.tasks("done")[0]
        self.assertEqual(row["result"], "finished")

    def test_assigned_task_only_claimable_by_assignee(self):
        t = bus.post_task("alice", "for bob", "x", assignee="bob")
        self.assertFalse(bus.claim(t["id"], "carol")["ok"])
        self.assertTrue(bus.claim(t["id"], "bob")["ok"])

    def test_cli_json(self):
        bus.post_task("alice", "t", "b")
        proc = subprocess.run(
            [sys.executable, "-m", "troupe", "bus", "tasks", "--json"], cwd=ROOT,
            env=dict(os.environ), capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)[0]["title"], "t")


class TestMcpServer(BusTestBase):
    def test_stdio_end_to_end(self):
        proc = subprocess.Popen(
            [sys.executable, "-m", "troupe", "bus", "serve"], cwd=ROOT, env=dict(os.environ),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def rpc(msg):
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())

        try:
            init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"}}})
            self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
            self.assertEqual(init["result"]["serverInfo"]["name"], "troupe")

            # notification: no reply expected; the next reply must belong to the next request
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")

            tl = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {t["name"] for t in tl["result"]["tools"]}
            self.assertEqual(tl["id"], 2)
            self.assertEqual(names, {
                "troupe_register", "troupe_send", "troupe_inbox", "troupe_post_task",
                "troupe_claim", "troupe_done", "troupe_tasks", "troupe_who"})
            for t in tl["result"]["tools"]:
                self.assertEqual(t["inputSchema"]["type"], "object")

            sent = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "troupe_send", "arguments": {"sender": "a", "to": "b", "body": "ping body"}}})
            self.assertNotIn("isError", sent["result"])
            self.assertEqual(sent["result"]["content"][0]["type"], "text")

            box = rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "troupe_inbox", "arguments": {"name": "b"}}})
            msgs = json.loads(box["result"]["content"][0]["text"])
            self.assertEqual(msgs[0]["body"], "ping body")

            self.assertEqual(rpc({"jsonrpc": "2.0", "id": 5, "method": "ping"})["result"], {})
            bad = rpc({"jsonrpc": "2.0", "id": 6, "method": "nope/nothing"})
            self.assertEqual(bad["error"]["code"], -32601)
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
