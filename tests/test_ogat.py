import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest

from troupe import cli, paths, themes


class OgatTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._tmp.name)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self._old_cwd = os.getcwd()
        self._old_home = os.environ.get("TROUPE_HOME")
        os.environ["TROUPE_HOME"] = os.path.join(self.root, "_home")
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self._old_cwd)
        if self._old_home is None:
            os.environ.pop("TROUPE_HOME", None)
        else:
            os.environ["TROUPE_HOME"] = self._old_home
        self._tmp.cleanup()

    def troupe(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.main(list(argv))

    def rpath(self):
        return os.path.join(self.root, ".troupe", "roster.json")

    def roster(self):
        with open(self.rpath()) as fh:
            return json.load(fh)

    def cfg(self, builders):
        p = os.path.join(self.root, "cfg.json")
        with open(p, "w") as fh:
            json.dump({"roles": {"builder": builders}}, fh)
        return p

    def suits(self, r):
        return sorted(w["name"] for w in r["workers"] if w["role"] != "orchestrator")

    def test_init_alex_then_suits_in_creation_order(self):
        self.assertEqual(self.troupe("init", "--theme", "ogat", "--config", self.cfg(2)), 0)
        r = self.roster()
        alex = [w for w in r["workers"] if w["role"] == "orchestrator"][0]
        self.assertEqual((alex["name"], alex["base"], alex["title"]), ("ALEX", "ALEX", "A.L.E.X"))
        byspec = {w["spec"]: w["name"] for w in r["workers"]}
        self.assertEqual([byspec[k] for k in ("judge#1", "builder#1", "builder#2", "scout#1")],
                         ["OGAT-1", "OGAT-2", "OGAT-3", "OGAT-4"])
        self.assertEqual(r["next_suit"], 5)
        self.assertEqual(r["morale_words"], {"reward": "points", "penalty": "strikes"})
        self.assertTrue(os.path.exists(os.path.join(self.root, ".claude", "agents", "OGAT-2.md")))
        self.assertIn("Builder suit · medium tier", open(os.path.join(self.root, ".claude", "agents", "OGAT-2.md"), encoding="utf-8").read())
        self.assertIn("Builder suit · medium tier", open(os.path.join(self.root, ".troupe", "ROSTER.md"), encoding="utf-8").read())

    def test_added_worker_gets_next_number(self):
        self.troupe("init", "--theme", "ogat", "--config", self.cfg(1))
        k = len(self.roster()["workers"]) - 1
        self.troupe("init", "--theme", "ogat", "--config", self.cfg(2))
        r = self.roster()
        self.assertEqual(len(self.suits(r)), k + 1)
        self.assertIn(f"OGAT-{k + 1}", self.suits(r))
        self.assertEqual(r["next_suit"], k + 2)
        old = {w["spec"]: w["name"] for w in r["workers"]}
        self.assertEqual(old["builder#1"], "OGAT-2")   # unchanged

    def test_removed_suit_retired_and_numbers_stable(self):
        self.troupe("init", "--theme", "ogat", "--config", self.cfg(3))   # builders: OGAT-2,3,4
        r = self.roster()
        names = {w["spec"]: w["name"] for w in r["workers"]}
        self.assertEqual(names["builder#1"], "OGAT-2")
        r["workers"] = [w for w in r["workers"] if w["name"] != "OGAT-2"]
        with open(self.rpath(), "w") as fh:
            json.dump(r, fh)
        self.assertEqual(self.troupe("render"), 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".claude", "agents", "OGAT-2.md")))
        r2 = self.roster()
        self.assertEqual({w["spec"]: w["name"] for w in r2["workers"]}["builder#2"], "OGAT-3")
        # re-running init after dropping a builder from config retires the top number; adding later never reuses it
        self.troupe("init", "--theme", "ogat", "--config", self.cfg(2))
        r3 = self.roster()
        self.assertNotIn("OGAT-4", self.suits(r3))
        self.troupe("init", "--theme", "ogat", "--config", self.cfg(3))
        r4 = self.roster()
        self.assertNotIn("OGAT-4", self.suits(r4))
        self.assertEqual(r4["next_suit"], r3["next_suit"] + 1)
        self.assertIn("OGAT-3", self.suits(r4))

    def test_ratings_and_lessons_keyed_by_suit(self):
        self.troupe("init", "--theme", "ogat", "--config", self.cfg(1))
        self.assertEqual(paths.base_name("OGAT-3"), "OGAT-3")
        self.assertEqual(self.troupe("rate", "OGAT-2", "8", "--claimed", "c", "--actual", "a", "--lesson", "keep it small"), 0)
        self.assertTrue(os.path.exists(os.path.join(self.root, ".troupe", "lessons", "OGAT-2.md")))
        self.assertIn("OGAT-2", open(os.path.join(self.root, ".troupe", "RATINGS.md")).read())

    def test_other_themes_unchanged_and_explain(self):
        self.troupe("init", "--theme", "kingdom", "--defaults")
        r = self.roster()
        self.assertNotIn("next_suit", r)
        self.assertTrue(all(w["name"].endswith(f"_{w['rank']}") for w in r["workers"]))
        self.assertIn("A.L.E.X and the OGAT suits", themes.explain())
        self.assertIn("build-order numbering like Iron Man's Mark suits.", themes.explain())
