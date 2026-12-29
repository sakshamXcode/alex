import json
import unittest

from troupe.face import claude_chat
from troupe.face.approvals import Approvals


class SessionAllowTests(unittest.TestCase):
    def test_allow_session_remembered_per_chat_and_tool(self):
        b = Approvals(None)
        p = {"tool": "Write", "input": {"file_path": "/x"}, "chat_id": "c1"}
        rid = b.create("approval", p)
        b.resolve(rid, {"decision": "allow_session"})
        self.assertTrue(b.session_allows(dict(p, input={"file_path": "/y"})))
        self.assertFalse(b.session_allows(dict(p, chat_id="c2")))        # other chat still asks
        self.assertFalse(b.session_allows(dict(p, tool="Edit")))          # other tool still asks

    def test_bash_kept_to_exact_command(self):
        b = Approvals(None)
        p = {"tool": "Bash", "input": {"command": "git status"}, "chat_id": "c1"}
        b.resolve(b.create("approval", p), {"decision": "allow_session"})
        self.assertTrue(b.session_allows(p))
        self.assertFalse(b.session_allows(dict(p, input={"command": "rm -rf /tmp/x"})))

    def test_allow_once_not_remembered(self):
        b = Approvals(None)
        p = {"tool": "Write", "input": {}, "chat_id": "c1"}
        b.resolve(b.create("approval", p), {"decision": "allow"})
        self.assertFalse(b.session_allows(p))

    def test_no_owner_never_remembered(self):
        b = Approvals(None)
        p = {"tool": "Write", "input": {}}
        b.resolve(b.create("approval", p), {"decision": "allow_session"})
        self.assertFalse(b.session_allows(p))


class ChatTagTests(unittest.TestCase):
    def test_mcp_config_carries_chat_ids(self):
        cfg = json.loads(claude_chat.mcp_config({"id": "abc123", "session_id": "s-1"}))
        env = cfg["mcpServers"]["troupe_face"]["env"]
        self.assertEqual(env, {"TROUPE_FACE_CHAT": "abc123", "TROUPE_FACE_SESSION": "s-1"})


if __name__ == "__main__":
    unittest.main()


class AcceptEditsTests(unittest.TestCase):
    def test_plan_auto_accept_allows_edit_tools_for_that_chat(self):
        b = Approvals(None)
        p = {"tool": "ExitPlanMode", "input": {"plan": "x"}, "chat_id": "c9"}
        b.resolve(b.create("approval", p), {"decision": "allow", "accept_edits": True})
        for tool in ("Edit", "Write", "MultiEdit"):
            self.assertTrue(b.session_allows({"tool": tool, "chat_id": "c9", "input": {}}))
        self.assertFalse(b.session_allows({"tool": "Bash", "chat_id": "c9", "input": {"command": "ls"}}))


class RepoResolveTests(unittest.TestCase):
    def test_loose_names_and_wrong_paths(self):
        from troupe.face import repos
        known = ["/h/Desktop/Work_Projects/Backend_For_acmeshop", "/h/Desktop/troupe",
                 "/h/Desktop/Work_Projects/acmeshop_admin_dashboard_v2"]
        self.assertEqual(repos.resolve("backend for acme shop", known)[0][1], known[0])
        self.assertEqual(repos.resolve("~/Desktop/Backend_acmeshop", known)[0][1], known[0])
        self.assertEqual(repos.resolve("troup", known)[0][1], known[1])
        self.assertEqual(repos.resolve("admin dashboard", known)[0][1], known[2])


class ReplyWatchTests(unittest.TestCase):
    def test_on_reply_fires_for_its_own_turn(self):
        cc = claude_chat.ClaudeChat(hub=None)
        chat = {"id": "x", "sent": 0, "done": 0, "queue": [], "watchers": [], "busy": False, "last": 0}
        cc.chats["x"] = chat
        cc.send = lambda cid, text: chat.__setitem__("sent", chat["sent"] + 1)
        got = []
        t = cc.ask("x", "status?", on_reply=got.append)
        self.assertEqual(t, 1)
        cc._turn_done(chat, "all green")
        self.assertEqual(got, ["all green"])
        self.assertEqual(cc.wait_turn("x", 1, 0.1), "all green")
        self.assertIsNone(cc.wait_turn("x", 2, 0.3))


class CloseFailsWatchersTests(unittest.TestCase):
    def test_closing_a_chat_reports_to_waiting_asks(self):
        cc = claude_chat.ClaudeChat(hub=None)
        chat = {"id": "y", "session_id": "s-y", "sent": 1, "done": 0, "queue": [("later", None)], "watchers": [], "busy": True, "last": 0}
        cc.chats["y"] = chat
        got = []
        chat["watchers"] = [(1, got.append), (2, got.append)]
        cc.close("y")
        self.assertEqual(len(got), 2)
        self.assertTrue(all(g.startswith("(the chat stopped") for g in got))
        self.assertEqual(chat["queue"], [])
