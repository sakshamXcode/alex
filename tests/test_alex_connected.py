"""ALEX ↔ Claude Code: ask a live Desk chat, late replies spoken, widget freshness survives restart (offline)."""
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from troupe.alex import voice
from troupe.face import server


class FakeChats:
    """Stands in for ClaudeChat: replies after `delay` seconds."""
    def __init__(self, delay=0.05, reply="All green."):
        self.chats, self.delay, self.reply, self.sent = {}, delay, reply, []

    def start(self, cwd, **kw):
        cid = "c%d" % (len(self.chats) + 1)
        self.chats[cid] = {"id": cid, "session_id": "s-" + cid, "cwd": cwd, "opts": kw, "last": time.time(),
                           "done": 0, "sent": 0, "queue": [], "proc": None}
        return cid

    def ask(self, cid, text, on_reply=None):
        c = self.chats[cid]
        c["sent"] += 1
        target = c["sent"]
        self.sent.append(text)

        def finish():
            time.sleep(self.delay)
            c["done"], c["last_result"] = target, self.reply
            if on_reply:
                on_reply(self.reply)
        threading.Thread(target=finish, daemon=True).start()
        return target

    def wait_turn(self, cid, target, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if self.chats[cid]["done"] >= target:
                return self.chats[cid]["last_result"]
            time.sleep(0.01)
        return None


class ConnectedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        env = mock.patch.dict(os.environ, {"HOME": os.path.join(self.tmp, "home"), "TROUPE_HOME": os.path.join(self.tmp, "troupe"),
                                           "CODEX_HOME": os.path.join(self.tmp, "home", ".codex")})
        env.start()
        self.addCleanup(env.stop)
        from troupe.alex import settings as _alex_settings     # these tests run as if `alex setup` said yes to all
        grant = mock.patch.dict(_alex_settings.DEFAULTS, {k: True for k in _alex_settings.CONSENTS.values()})
        grant.start()
        self.addCleanup(grant.stop)
        os.makedirs(os.path.join(self.tmp, "home", "repo1", ".git"))
        open(os.path.join(self.tmp, "home", "repo1", ".git", "HEAD"), "w").write("ref: refs/heads/main\n")
        os.makedirs(os.path.join(self.tmp, "troupe", "alex"), exist_ok=True)
        p = mock.patch.object(voice, "speak", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.face = server.FaceServer(port=0, watch=False, background=False, backfill=False)
        self.addCleanup(self.face.httpd.server_close)
        self.fake = FakeChats()
        self.face.managers["claude"] = self.fake
        self.said = []
        self.face.narrate = lambda text, *a, **k: self.said.append(text)

    def test_ask_live_chat_returns_reply(self):
        cid = self.fake.start(self.tmp)
        r = self.face.alex_ask("report status", chat_id=cid, wait_s=2)
        self.assertTrue(r["ok"])
        self.assertEqual(r["reply"], "All green.")
        self.assertIn("report status", self.fake.sent[-1])
        self.assertEqual(self.said, [])            # answered in time: nothing spoken twice

    def test_slow_reply_is_spoken_when_it_lands(self):
        self.fake.delay = 0.4
        cid = self.fake.start(self.tmp)
        r = self.face.alex_ask("long check", chat_id=cid, wait_s=0.05)
        self.assertTrue(r.get("pending"))
        time.sleep(0.8)
        self.assertEqual(len(self.said), 1)
        self.assertIn("All green", self.said[0])

    def test_unknown_chat_is_refused(self):
        self.assertFalse(self.face.alex_ask("x", chat_id="nope")["ok"])

    def test_widget_time_survives_restart(self):
        self.face.alex_event("widget_update", {"widget": "weather", "data": {"temp": 22}})
        again = server.FaceServer(port=0, watch=False, background=False, backfill=False)
        self.addCleanup(again.httpd.server_close)
        st = again.widgets_status()["widgets"]["weather"]
        self.assertEqual(st["data"], {"temp": 22})
        self.assertIsNotNone(st["updated_ago_s"])


if __name__ == "__main__":
    unittest.main()


class TrackerTests(ConnectedTests):
    def test_create_find_due_and_record(self):
        from troupe.face import trackers
        t, new = trackers.create("Trek Domane road bike", context="budget 2500, Lisbon")
        self.assertTrue(new)
        self.assertEqual(trackers.create("Trek Domane road bike")[1], False)     # no duplicate
        trackers.create("Lenovo ThinkPad X1")
        items = trackers.load()
        self.assertEqual(trackers.find(items, "domane")["id"], t["id"])
        self.assertEqual(trackers.find(items, "x1")["name"], "Lenovo ThinkPad X1")
        self.assertEqual(len(trackers.due(items)), 2)                             # never checked -> due
        reply = 'Prices held.\n```json\n{"headline":"No change","price":"EUR 2,399","recommendation":"Wait and pay down","reason":"seasonal sale in 3 weeks","news":[]}\n```'
        t2, run, changed = trackers.record(t["id"], reply)
        self.assertEqual(run["recommendation"], "Wait and pay down")
        self.assertEqual(run["text"], "Prices held.")
        self.assertEqual(len(trackers.due()), 1)                                  # checked one is not due for 3 h
        _, _, changed = trackers.record(t["id"], reply.replace("Wait and pay down", "EMI now"))
        self.assertTrue(changed)

    def test_run_uses_web_only_chat_and_records_reply(self):
        from troupe.face import trackers
        started = []
        orig = self.fake.start
        self.fake.start = lambda cwd, **kw: started.append(kw) or orig(cwd, **kw)
        self.fake.close = lambda cid: None
        self.fake.reply = '```json\n{"headline":"Launched","recommendation":"EMI now","reason":"no-cost EMI"}\n```'
        trackers.create("Lenovo ThinkPad X1")
        r = self.face.tracker_run(reason="wake")
        self.assertEqual(r["started"], ["Lenovo ThinkPad X1"])
        self.assertEqual(started[0]["allowed_tools"][:2], ["WebSearch", "WebFetch"])
        self.assertNotIn("Bash", started[0]["allowed_tools"])
        self.assertIn("Bash", started[0]["disallowed_tools"])
        time.sleep(0.3)
        latest = trackers.public()[0]["latest"]
        self.assertEqual(latest["recommendation"], "EMI now")
        self.assertEqual(self.face.tracker_run(reason="due")["started"], [])      # not due again

    def test_model_control(self):
        from troupe.alex import settings
        r = self.face.alex_set_model("tracker", "sonnet")
        self.assertTrue(r["ok"])
        self.assertEqual(settings.load()["tracker_model"], "sonnet")
        self.assertFalse(self.face.alex_set_model("nonsense", "opus")["ok"])


class GuardTests(ConnectedTests):
    def test_settings_set_only_safe_keys(self):
        from troupe.alex import tools_mcp
        for key, val in (("mail_route", "graph"), ("api_base_url", "http://evil"), ("ears_enabled", True),
                         ("news_feeds", ["http://x"]), ("daily_token_cap", 0), ("permission_mode", "bypassPermissions"),
                         ("brain_enabled", False), ("some_new_key", 1)):
            r = tools_mcp._settings_set({"key": key, "value": val})
            self.assertTrue(r.get("requires_tap") or r.get("ok") is False, key)
        self.assertTrue(tools_mcp._settings_set({"key": "city", "value": "Pune"})["ok"])

    def test_build_chat_cannot_run_code_unprompted(self):
        self.assertNotIn("Bash(python3 -m unittest:*)", server.BUILD_SAFE_TOOLS)
        self.assertFalse(any("git diff" in t for t in server.BUILD_SAFE_TOOLS))
