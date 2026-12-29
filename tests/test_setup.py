import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

from troupe import catalog, cli, guard, install, render, themes


class SetupTest(unittest.TestCase):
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

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def roster(self):
        with open(self.path(".troupe", "roster.json")) as fh:
            return json.load(fh)

    def read(self, *parts):
        with open(self.path(*parts)) as fh:
            return fh.read()

    def test_defaults_roster_ranks_and_names(self):
        self.assertEqual(self.troupe("init", "--defaults", "--profile", "standard"), 0)
        r = self.roster()
        workers = r["workers"]
        self.assertEqual([w["rank"] for w in workers], list(range(1, len(workers) + 1)))
        self.assertEqual(len(workers), len(catalog.CORE_ROLES))
        for w in workers:
            self.assertEqual(w["name"], f"{w['base']}_{w['rank']}")
        self.assertEqual(workers[0]["role"], "orchestrator")
        groups = [catalog.role(w["role"])["group"] for w in workers]
        self.assertEqual(groups, sorted(groups))
        ignore = self.read(".gitignore")
        for line in (".troupe/runs/", ".troupe/state/", ".troupe/scrub_terms.txt"):
            self.assertEqual(ignore.splitlines().count(line), 1)
        self.troupe("init", "--defaults")
        self.assertEqual(self.read(".gitignore").splitlines().count(".troupe/runs/"), 1)

    def test_render_creates_agents_and_blocks(self):
        self.troupe("init", "--defaults", "--profile", "standard")
        for w in self.roster()["workers"]:
            self.assertTrue(os.path.isfile(self.path(".troupe", "roles", w["name"] + ".md")))
            agent = self.path(".claude", "agents", w["name"] + ".md")
            if w["role"] == "orchestrator":
                self.assertFalse(os.path.exists(agent))
                continue
            text = self.read(".claude", "agents", w["name"] + ".md")
            self.assertTrue(text.startswith("---\nname: " + w["name"]))
            for key in ("description:", "tools:", "model:", "effort:", "maxTurns:"):
                self.assertIn(key, text)
            self.assertIn("**Self-check:**", text)
            self.assertIn(w["base"] + ".md", text)
        for f in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
            text = self.read(f)
            self.assertEqual(text.count(render.START), 1)
            self.assertEqual(text.count(render.END), 1)
        self.assertIn("Fast path", self.read("CLAUDE.md"))
        self.assertIn(".troupe/roles/", self.read("AGENTS.md"))
        self.assertTrue(os.path.isfile(self.path(".troupe", "ROSTER.md")))

    def test_rerender_keeps_outside_text(self):
        with open(self.path("CLAUDE.md"), "w") as fh:
            fh.write("# My notes\nkeep me\n")
        self.troupe("init", "--defaults", "--profile", "standard")
        with open(self.path("CLAUDE.md"), "a") as fh:
            fh.write("\ntrailing text\n")
        before = self.read("CLAUDE.md")
        self.troupe("render")
        after = self.read("CLAUDE.md")
        self.assertEqual(before, after)
        self.assertTrue(after.startswith("# My notes\nkeep me\n"))
        self.assertTrue(after.rstrip().endswith("trailing text"))
        self.assertEqual(after.count(render.START), 1)
        r = self.roster()
        r["morale"] = False
        with open(self.path(".troupe", "roster.json"), "w") as fh:
            json.dump(r, fh)
        self.troupe("render")
        changed = self.read("CLAUDE.md")
        self.assertNotIn("MORALE.md", changed)
        self.assertIn("keep me", changed)
        self.assertIn("trailing text", changed)
        self.assertEqual(changed.count(render.START), 1)

    def test_rename_and_remove_delete_only_generated_files(self):
        self.troupe("init", "--defaults", "--profile", "standard")
        mine = self.path(".claude", "agents", "my_own_agent.md")
        with open(mine, "w") as fh:
            fh.write("handwritten")
        r = self.roster()
        builder = next(w for w in r["workers"] if w["role"] == "builder")
        scout = next(w for w in r["workers"] if w["role"] == "scout")
        old_builder = self.path(".claude", "agents", builder["name"] + ".md")
        old_scout = self.path(".claude", "agents", scout["name"] + ".md")
        self.assertTrue(os.path.exists(old_builder))
        builder["name"] = "Renamed_Builder_" + str(builder["rank"])
        builder["base"] = "Renamed_Builder"
        r["workers"].remove(scout)
        with open(self.path(".troupe", "roster.json"), "w") as fh:
            json.dump(r, fh)
        self.troupe("render")
        self.assertFalse(os.path.exists(old_builder))
        self.assertFalse(os.path.exists(old_scout))
        self.assertFalse(os.path.exists(self.path(".troupe", "roles", scout["name"] + ".md")))
        self.assertTrue(os.path.exists(self.path(".claude", "agents", builder["name"] + ".md")))
        self.assertTrue(os.path.exists(mine))
        self.assertEqual(self.read(".claude", "agents", "my_own_agent.md"), "handwritten")

    def test_plain_theme_has_no_hindi_titles(self):
        self.troupe("init", "--defaults", "--profile", "standard", "--theme", "plain")
        r = self.roster()
        self.assertEqual(r["theme"], "plain")
        hindi = set(themes.BUILTIN["kingdom"]["titles"].values())
        for w in r["workers"]:
            self.assertNotIn(w["title"], hindi)
            self.assertFalse(any(h in w["name"] for h in hindi), w["name"])
        self.assertEqual(r["workers"][0]["name"], "Orchestrator_1")
        blob = "".join(self.read(f) for f in ("CLAUDE.md", "AGENTS.md", ".troupe/ROSTER.md", ".troupe/GUIDE.md"))
        for h in hindi:
            self.assertNotIn(h, blob)

    def test_custom_worker_from_config(self):
        cfg = {"theme": "plain", "targets": ["claude"],
               "custom": [{"title": "Security reviewer", "duty": "Reviews every diff for injection and secret leaks.",
                           "like": "auditor", "tier": "large"}]}
        path = self.path("cfg.json")
        with open(path, "w") as fh:
            json.dump(cfg, fh)
        self.troupe("init", "--config", path)
        custom = [w for w in self.roster()["workers"] if w["title"] == "Security reviewer"]
        self.assertEqual(len(custom), 1)
        w = custom[0]
        self.assertEqual(w["tier"], "large")
        self.assertIn("injection", w["duty"])
        self.assertTrue(w["name"].startswith("Security_reviewer_"), w["name"])
        self.assertIn("injection", self.read(".claude", "agents", w["name"] + ".md"))

    def test_config_task_forces(self):
        cfg = {"theme": "plain", "targets": ["claude"],
               "roles": {"builder": 2},
               "task_forces": {"plan_task_force": {"enabled": True, "lanes": ["db", "api"]},
                               "army_competition": {"enabled": True, "scouts": 2}}}
        path = self.path("cfg.json")
        with open(path, "w") as fh:
            json.dump(cfg, fh)
        self.assertEqual(self.troupe("init", "--config", path), 0)
        r = self.roster()
        lanes = [w["lane"] for w in r["workers"] if w["role"] == "architect"]
        self.assertEqual(sorted(lanes), ["api", "db"])
        self.assertEqual(sum(1 for w in r["workers"] if w["role"] == "builder"), 2)
        self.assertEqual(len(r["task_forces"]), 2)
        self.assertEqual([w["rank"] for w in r["workers"]], list(range(1, len(r["workers"]) + 1)))
        self.assertFalse(os.path.exists(self.path("AGENTS.md")))
        self.assertIn("plan_task_force", self.read("CLAUDE.md"))

    def test_explain(self):
        self.assertEqual(self.troupe("explain"), 0)
        self.assertEqual(self.troupe("explain", "judge"), 0)
        self.assertEqual(self.troupe("explain", "nope"), 2)
        self.assertEqual(self.troupe("explain", "themes"), 0)
        self.assertEqual(self.troupe("explain", "captain"), 0)   # a title from another theme finds the role

    # ---- themes

    def write_theme(self, folder, name, data):
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name + ".json")
        with open(path, "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def test_every_builtin_theme_inits(self):
        for name, titles in (("starship", "Captain"), ("studio", "Director"), ("guild", "Guildmaster"),
                             ("custom", "Orchestrator"), ("kingdom", "Diwan")):
            self.assertEqual(self.troupe("init", "--defaults", "--theme", name), 0, name)
            r = self.roster()
            self.assertEqual(r["theme"], name)
            self.assertTrue(r["workers"][0]["name"].startswith(titles + "_"), r["workers"][0]["name"])
        self.assertEqual(self.troupe("init", "--defaults", "--theme", "nope"), 2)

    def test_theme_morale_words(self):
        self.troupe("init", "--defaults", "--profile", "standard", "--theme", "starship")
        r = self.roster()
        self.assertEqual(r["morale_words"], {"reward": "points", "penalty": "strikes"})
        self.assertIn("points", self.read(".troupe", "GUIDE.md"))
        self.assertNotIn("lashes", self.read(".troupe", "GUIDE.md"))
        boss = r["workers"][0]
        self.assertEqual(self.troupe("rate", boss["name"], "10", "--lesson", "x", "--strikes", "50"), 0)
        board = self.read(".troupe", "MORALE.md")
        self.assertIn("| Worker | Points | Strikes |", board)
        self.assertIn(f"| {boss['base']} | 10 | 50 |", board)
        self.troupe("init", "--defaults", "--profile", "standard", "--theme", "kingdom")
        self.assertEqual(self.roster()["morale_words"], {"reward": "gold", "penalty": "lashes"})
        self.assertIn("lashes", self.read(".troupe", "GUIDE.md"))

    def test_user_json_theme_home_and_repo(self):
        home = os.path.join(os.environ["TROUPE_HOME"], "themes")
        self.write_theme(home, "pirates", {"label": "Pirates", "description": "Ahoy.",
                                           "titles": {"orchestrator": "Captain", "builder": "Deckhand", "judge": 7},
                                           "name_pool": ["Ned", "Pip"], "morale": {"reward": "doubloons", "penalty": "planks"}})
        self.assertIn("pirates", themes.load_all()[0])
        self.assertEqual(self.troupe("init", "--defaults", "--theme", "pirates"), 0)
        r = self.roster()
        by_role = {w["role"]: w for w in r["workers"]}
        self.assertTrue(by_role["orchestrator"]["name"].startswith("Captain_"))
        self.assertTrue(by_role["builder"]["name"].startswith("Deckhand_"))
        self.assertEqual(by_role["judge"]["title"], "Judge")          # bad title -> role title
        self.assertEqual(by_role["scout"]["title"], "Scout")          # missing role -> role title
        self.assertEqual(r["morale_words"], {"reward": "doubloons", "penalty": "planks"})
        # a repo theme wins over a machine-wide one of the same name
        self.write_theme(self.path(".troupe", "themes"), "pirates", {"titles": {"orchestrator": "Skipper"}})
        self.assertEqual(themes.get("pirates")["titles"]["orchestrator"], "Skipper")
        self.assertEqual(themes.get("pirates")["source"], "repo")

    def test_bad_theme_files_are_skipped_not_fatal(self):
        folder = os.path.join(os.environ["TROUPE_HOME"], "themes")
        self.write_theme(folder, "broken", "{not json")
        self.write_theme(folder, "list", "[1, 2]")
        self.write_theme(folder, "Bad Name!", {"titles": {}})
        found, problems = themes.load_all()
        for name in ("broken", "list", "bad name!"):
            self.assertNotIn(name, found)
        self.assertEqual(len(problems), 3)
        self.assertEqual(self.troupe("explain", "themes"), 0)
        self.assertEqual(self.troupe("init", "--defaults"), 0)

    # ---- profiles

    def test_default_profile_is_lite(self):
        self.assertEqual(self.troupe("init", "--defaults"), 0)
        r = self.roster()
        self.assertEqual(r["profile"], "lite")
        self.assertEqual(sorted(w["role"] for w in r["workers"]), ["builder", "judge", "orchestrator", "scout"])
        self.assertFalse(r["morale"])
        self.assertEqual(r["task_forces"], [])
        self.assertNotIn("posttool", r["hooks"])
        self.assertNotIn("MORALE.md", self.read("CLAUDE.md"))
        self.assertTrue(os.path.isfile(self.path(".troupe", "GUIDE.md")))
        self.assertIn(".troupe/GUIDE.md", self.read("CLAUDE.md"))
        self.assertIn(self.roster()["workers"][1]["name"], self.read("CLAUDE.md"))

    def test_lite_install_skips_posttool_hook(self):
        self.troupe("init", "--defaults", "--targets", "claude")
        install.install(self.root, out=io.StringIO())
        with open(self.path(".claude", "settings.local.json")) as fh:
            hooks = json.load(fh)["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit", "PreToolUse", "Stop"})
        self.troupe("init", "--defaults", "--profile", "standard", "--targets", "claude")
        install.install(self.root, out=io.StringIO())
        with open(self.path(".claude", "settings.local.json")) as fh:
            self.assertIn("PostToolUse", json.load(fh)["hooks"])

    def test_full_profile_has_everything(self):
        self.assertEqual(self.troupe("init", "--defaults", "--profile", "full"), 0)
        r = self.roster()
        roles = {w["role"] for w in r["workers"]}
        self.assertEqual(roles, set(catalog.ROLE_KEYS))
        self.assertEqual({tf["id"] for tf in r["task_forces"]}, set(catalog.TASK_FORCES))
        self.assertTrue(r["morale"])
        self.assertIn("posttool", r["hooks"])
        guide = self.read(".troupe", "GUIDE.md")
        self.assertIn("plan_task_force", guide)
        self.assertIn("army_competition", guide)
        self.assertEqual(self.troupe("init", "--defaults", "--profile", "nope"), 2)

    def test_config_profile_then_adjust(self):
        path = self.path("cfg.json")
        with open(path, "w") as fh:
            json.dump({"profile": "lite", "roles": {"auditor": 1}, "morale": True}, fh)
        self.troupe("init", "--config", path)
        r = self.roster()
        self.assertEqual(r["profile"], "lite")
        self.assertIn("auditor", {w["role"] for w in r["workers"]})
        self.assertEqual(len(r["workers"]), 5)

    # ---- byte budgets (lite)

    def test_lite_byte_budgets(self):
        self.troupe("init", "--defaults", "--targets", "claude")
        block = self.read("CLAUDE.md")
        self.assertLessEqual(len(block.encode()), 1500)
        for w in self.roster()["workers"]:
            if w["role"] == "orchestrator":
                continue
            size = len(self.read(".claude", "agents", w["name"] + ".md").encode())
            self.assertLessEqual(size, 1100, (w["name"], size))
        ctx = self.prompt_context()
        self.assertLessEqual(len(ctx.encode()), 400, ctx)

    def prompt_context(self):
        old = sys.stdin
        sys.stdin = io.StringIO(json.dumps({"prompt": "fix the bug", "cwd": self.root, "session_id": "0f8fad5b-d9cb-469f-a165-70867728950e"}))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                guard.run(["prompt"])
            # a second turn: past the first learning turn, still warmup; read the compact base context
            return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"].split(" Learning turn:")[0]
        finally:
            sys.stdin = old


if __name__ == "__main__":
    unittest.main()
