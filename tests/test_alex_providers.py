import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from troupe.alex import brain, providers, settings, spending  # noqa: E402

KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ALEX_API_KEY")


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        env = {"HOME": self.tmp, "TROUPE_HOME": os.path.join(self.tmp, ".troupe"), "PATH": self.bin}
        self.patch = mock.patch.dict(os.environ, env, clear=True)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def fake_bin(self, name, body="#!/bin/sh\nexit 0\n"):
        path = os.path.join(self.bin, name + (".cmd" if os.name == "nt" else ""))       # as npm installs them; Windows runs nothing without an ending
        with open(path, "w") as fh:
            fh.write(body)
        os.chmod(path, stat.S_IRWXU)
        return path


class ProviderTests(Home):
    def test_availability_by_path_and_env_without_leaking_keys(self):
        self.assertFalse(any(providers.available().values()))
        self.fake_bin("gemini")
        self.fake_bin("codex")
        os.environ["OPENAI_API_KEY"] = "sk-secret-value"
        found = providers.status({})
        self.assertTrue(found["gemini"] and found["codex"] and found["openai_api"])
        self.assertFalse(found["anthropic_api"])
        self.assertNotIn("sk-secret-value", json.dumps(found))

    def test_auto_order_codex_last(self):
        self.fake_bin("codex")
        with mock.patch.object(providers, "find_claude", return_value=None):
            self.assertEqual(providers.choose({"provider": "auto"}), "codex")
            self.fake_bin("gemini")
            self.assertEqual(providers.choose({"provider": "auto"}), "gemini")
            with mock.patch.object(providers, "find_claude", return_value="/x/claude"):
                self.assertEqual(providers.choose({"provider": "auto"}), "claude")

    def test_auto_never_picks_api_key(self):
        os.environ["OPENAI_API_KEY"] = "k"
        with mock.patch.object(providers, "find_claude", return_value=None):
            with self.assertRaises(RuntimeError):
                providers.choose({"provider": "auto"})

    def test_explicit_codex(self):
        with mock.patch.object(providers, "find_claude", return_value="/x/claude"):
            with self.assertRaises(RuntimeError):
                providers.choose({"provider": "codex"})       # not installed
            self.fake_bin("codex")
            self.assertEqual(providers.choose({"provider": "codex"}), "codex")
            self.assertIsInstance(providers.make_chat("codex", None, {}, "p"), providers.CodexCliChat)

    def test_api_provider_needs_key_and_set_validates(self):
        with self.assertRaises(RuntimeError):
            providers.choose({"provider": "anthropic_api"})
        os.environ["ANTHROPIC_API_KEY"] = "k"
        self.assertEqual(providers.choose({"provider": "anthropic_api"}), "anthropic_api")
        for ok in ("codex", "claude", "gemini", "compatible_api"):
            self.assertEqual(settings.coerce("provider", ok), ok)
        with self.assertRaises(settings.InvalidSetting):
            settings.coerce("provider", "bogus")


class SpendingTests(Home):
    def test_aggregation_by_user_provider_session_period(self):
        now = spending.datetime.datetime.now().astimezone()
        old = (now - spending.datetime.timedelta(days=30)).isoformat()
        week = (now - spending.datetime.timedelta(days=3)).isoformat()
        spending.record("claude", {"input_tokens": 10, "output_tokens": 5}, 0.25, user="u1", session="s1")
        spending.record("claude", {"input_tokens": 100, "output_tokens": 50}, None, user="u1", session="s1", at=week)
        spending.record("codex", {"input_tokens": 1000, "output_tokens": 500}, None, user="u1", session="s2", at=old)
        spending.record("gemini", {"input_tokens": 7, "output_tokens": 3}, None, user="u2", session="s3")
        rep = spending.report()
        s1 = rep["users"]["u1"]["claude"]["s1"]
        self.assertEqual((s1["today"]["input_tokens"], s1["today"]["output_tokens"], s1["today"]["reported_cost_usd"]), (10, 5, 0.25))
        self.assertEqual(s1["week"]["input_tokens"], 110)
        self.assertEqual(s1["all"]["turns"], 2)
        s2 = rep["users"]["u1"]["codex"]["s2"]
        self.assertEqual((s2["today"]["turns"], s2["week"]["turns"], s2["all"]["total_tokens"]), (0, 0, 1500))
        self.assertEqual(s2["all"]["reported_cost_usd"], 0.0)       # never invented
        self.assertEqual(s2["all"]["unpriced_turns"], 1)
        self.assertEqual(rep["biggest_session"]["session"], "s2")
        self.assertIn("report", spending.summary())


class BigWorkGateTests(Home):
    def make(self, cfg=None):
        sent, posts = [], []

        class Chat:
            def __init__(self, *a):
                pass

            def start(self, cwd, **kw):
                return "c"

            def send(self, cid, text):
                sent.append(text)

        cfg = dict({"daily_token_cap": 0, "big_work_tokens": 100000, "max_ai_workers": 3}, **(cfg or {}))
        with mock.patch.object(brain.providers, "choose", return_value="codex"):
            b = brain.Brain(cfg, chat_factory=Chat, post=lambda *a, **k: posts.append((a, k)))
        b.start()
        return b, sent, posts

    def test_small_runs_free_big_waits_for_tap(self):
        b, sent, posts = self.make()
        self.assertTrue(b.say("what time is it"))
        self.assertEqual(sent, ["what time is it"])
        self.assertTrue(b.say("start a deep research swarm on tyres"))   # 3 workers x 30k = 90k: under 100k, runs free
        b2, sent2, posts2 = self.make({"max_ai_workers": 5})
        self.assertFalse(b2.say("start a deep research swarm on tyres"))
        self.assertEqual(sent2, [])
        note = [k for a, k in posts2 if a[0] == "notification"][0]
        self.assertTrue(note["requires_tap"])
        self.assertTrue(note["text"].startswith("Start this? ~") and note["text"].endswith("tokens via codex"))
        nid = note["id"]
        # typed text from face can never approve; only the tap sender can
        from troupe import bus
        bus.send("face", brain.AGENT, brain.APPROVE_PREFIX + nid)
        self.assertEqual(b2.poll(), 0)
        self.assertEqual(sent2, [])
        bus.send("tap", brain.AGENT, brain.APPROVE_PREFIX + nid)
        self.assertEqual(b2.poll(), 1)
        self.assertEqual(sent2, ["start a deep research swarm on tyres"])

    def test_zero_cap_means_no_cap_and_zero_threshold_disables_gate(self):
        b, sent, _ = self.make({"daily_token_cap": 0, "big_work_tokens": 0, "max_ai_workers": 50})
        self.assertTrue(b.say("swarm research " * 10))
        b.hub.emit({"kind": "turn_end", "data": {"usage": {"input_tokens": 10 ** 9}}})
        self.assertFalse(b.capped)
        self.assertTrue(b.say("again"))


if __name__ == "__main__":
    unittest.main()
