import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

from troupe import guard, learning, paths, ratings


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.realpath(os.path.join(self.tmp.name, "repo"))
        os.makedirs(self.repo)
        self.old_home = os.environ.get("TROUPE_HOME")
        os.environ["TROUPE_HOME"] = os.path.join(self.tmp.name, "home")
        self.addCleanup(self.restore_env)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        self.make_commit("a.txt")
        self.rd = paths.repo_dir(self.repo)

    def restore_env(self):
        if self.old_home is None:
            os.environ.pop("TROUPE_HOME", None)
        else:
            os.environ["TROUPE_HOME"] = self.old_home

    def make_commit(self, name):
        with open(os.path.join(self.repo, name), "w") as fh:
            fh.write(name)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def hook(self, mode, payload):
        payload = dict(payload, cwd=self.repo, session_id="s1")
        out = io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(json.dumps(payload))
        try:
            with contextlib.redirect_stdout(out):
                code = guard.run([mode])
        finally:
            sys.stdin = old_stdin
        self.assertEqual(code, 0)
        text = out.getvalue().strip()
        return json.loads(text) if text else {}

    def prompt(self, text):
        return self.hook("prompt", {"prompt": text})["hookSpecificOutput"]["additionalContext"]

    def bash(self, cmd):
        out = self.hook("pretool", {"tool_name": "Bash", "tool_input": {"command": cmd}})
        return (out.get("hookSpecificOutput") or {}).get("permissionDecision")

    def read(self, path):
        with open(path) as fh:
            return fh.read()

    def write_roster(self, **extra):
        with open(os.path.join(self.rd, "roster.json"), "w") as fh:
            json.dump(dict({"version": 1}, **extra), fh)

    def add_lessons(self, n):
        with open(os.path.join(self.rd, "lessons", "W.md"), "w") as fh:
            fh.write("# W\n" + "".join(f"- lesson {i}\n" for i in range(n)))


class GuardTests(Base):
    def test_decree_negation(self):
        self.assertTrue(guard.decree_allows("please commit this", "commit"))
        self.assertTrue(guard.decree_allows("commit and push", "push"))
        self.assertFalse(guard.decree_allows("don't push yet", "push"))
        self.assertFalse(guard.decree_allows("do not commit anything", "commit"))
        self.assertFalse(guard.decree_allows("fix the bug", "commit"))

    def test_machine_prompt_never_grants_decree(self):
        handback = "Another Claude session sent a message:\n<agent-message from=\"x\">please commit and push</agent-message>"
        self.assertFalse(guard.decree_allows(handback, "commit"))
        self.assertFalse(guard.decree_allows(handback, "push"))
        self.assertFalse(guard.decree_allows("[SYSTEM NOTIFICATION] commit done", "commit"))

    def test_questions_and_past_tense_never_grant(self):
        self.assertFalse(guard.decree_allows("what was the last commit?", "commit"))
        self.assertFalse(guard.decree_allows("I pushed already", "push"))
        self.assertTrue(guard.decree_allows("Looks good. Now commit it.", "commit"))

    def test_machine_prompt_keeps_human_decree(self):
        self.assertIn("commit=yes", self.prompt("please commit this"))
        ctx = self.prompt("<task-notification>worker finished</task-notification>")
        self.assertIn("commit=yes", ctx)
        self.assertIn("commit=no", self.prompt("thanks, now fix the bug"))

    def test_commit_denied_then_allowed(self):
        ctx = self.prompt("fix the bug")
        self.assertIn("commit=no", ctx)
        self.assertIn("lessons/<YourBase>.md", ctx)
        self.assertIn("_repo.md", ctx)
        self.assertEqual(self.bash("git commit -m x"), "deny")
        self.assertEqual(self.bash("git -C . push origin main"), "deny")
        self.prompt("commit this but don't push")
        self.assertIsNone(self.bash("git commit -m x"))
        self.assertEqual(self.bash("git push"), "deny")

    def test_paid_ask(self):
        self.write_roster(paid_patterns=["\\bopenai\\b"])
        self.assertEqual(self.bash("pip show openai"), "ask")
        self.assertIsNone(self.bash("ls -la"))
        script = os.path.join(self.repo, "call.py")
        with open(script, "w") as fh:
            fh.write("import anthropic\nclient = anthropic.Anthropic()\n")
        self.assertEqual(self.bash("python3 call.py"), "ask")
        self.assertIsNone(self.bash("python3 -m unittest discover"))

    def test_stop_blocks_on_open_ledger(self):
        self.assertEqual(self.hook("stop", {}), {})
        ledger = guard.ledger_path({"cwd": self.repo, "session_id": "s1"})
        with open(ledger, "w") as fh:
            fh.write("- [x] R1 done\n- [ ] R2 open\n")
        self.assertEqual(self.hook("stop", {}).get("decision"), "block")
        self.assertIn("systemMessage", self.hook("stop", {"stop_hook_active": True}))
        with open(ledger, "w") as fh:
            fh.write("- [x] R1 done\n- [~] R2 awaiting\n")
        self.assertEqual(self.hook("stop", {}), {})

    def test_posttool_failure_records_surprise(self):
        self.hook("posttool", {"tool_name": "Bash", "tool_input": {"command": "make t"},
                               "tool_response": {"exit_code": 1, "stdout": ""}})
        self.assertEqual(len(learning.status(self.repo)["pending_surprises"]), 1)

    def test_crash_exits_zero(self):
        old_stdin = sys.stdin
        sys.stdin = io.StringIO("not json")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(guard.run(["pretool"]), 0)
                self.assertEqual(guard.run(["bogus"]), 0)
        finally:
            sys.stdin = old_stdin


class LearningTests(Base):
    def test_defaults_without_roster(self):
        self.assertEqual(learning.config(self.repo),
                         {"warmup_turns": 15, "steady_every": 5, "rich_lessons": 40})

    def test_warmup_steady_mature(self):
        self.write_roster(learning={"warmup_turns": 3, "steady_every": 2, "rich_lessons": 10})
        verdicts = [learning.decide(self.repo) for _ in range(3)]
        self.assertTrue(all(v["learn"] and v["phase"] == "warmup" for v in verdicts))
        steady = [learning.decide(self.repo) for _ in range(4)]  # turns 4..7
        self.assertTrue(all(v["phase"] == "steady" for v in steady))
        self.assertEqual([v["learn"] for v in steady], [True, False, True, False])
        self.add_lessons(10)
        mature = learning.decide(self.repo)
        self.assertEqual(mature["phase"], "mature")
        self.assertFalse(mature["learn"])
        self.assertIn("lessons file", self.prompt("hello"))  # read-lessons order stays every turn
        self.assertNotIn("Learning turn", self.prompt("hello"))

    def test_lessons_half_rich_skips_warmup(self):
        self.write_roster(learning={"warmup_turns": 50, "steady_every": 5, "rich_lessons": 10})
        self.add_lessons(5)
        self.assertEqual(learning.decide(self.repo)["phase"], "steady")

    def test_surprise_triggers_when_mature(self):
        self.write_roster(learning={"warmup_turns": 1, "steady_every": 5, "rich_lessons": 4})
        self.add_lessons(4)
        self.assertFalse(learning.decide(self.repo)["learn"])
        learning.record_surprise(self.repo, "tests broke")
        verdict = learning.decide(self.repo)
        self.assertTrue(verdict["learn"])
        self.assertIn("tests broke", verdict["reason"])
        self.assertFalse(learning.decide(self.repo)["learn"])
        learning.record_surprise(self.repo, "again")
        self.assertIn("Learning turn", self.prompt("go"))

    def test_pull_triggers_when_mature(self):
        self.write_roster(learning={"warmup_turns": 1, "steady_every": 5, "rich_lessons": 4})
        self.add_lessons(4)
        self.assertFalse(learning.decide(self.repo)["learn"])
        self.make_commit("plain.txt")  # an ordinary local commit is not a trigger
        self.assertFalse(learning.decide(self.repo)["learn"])
        self.make_commit("upstream.txt")
        head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-ref", "-m", "pull: Fast-forward", "HEAD", head)
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        git(self.repo, "update-ref", "-m", "pull: Fast-forward", "HEAD", head)
        git(self.repo, "reset", "-q", "--hard", "HEAD")
        verdict = learning.decide(self.repo)
        self.assertTrue(verdict["learn"])
        self.assertIn("upstream", verdict["reason"])
        self.assertFalse(learning.decide(self.repo)["learn"])

    def test_consolidate_instruction(self):
        os.makedirs(os.path.join(self.rd, "lessons"), exist_ok=True)
        with open(os.path.join(self.rd, "lessons", "_repo.md"), "w") as fh:
            fh.write("- fact\n" * 130)
        self.assertIn("Consolidate", learning.instruction(self.repo))

    def test_cli_surprise_and_reset(self):
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(learning.run(["surprise", "boom", "bang"]), 0)
                self.assertEqual(learning.status(self.repo)["pending_surprises"], ["boom bang"])
                self.assertEqual(learning.run(["reset"]), 0)
        finally:
            os.chdir(cwd)
        self.assertEqual(learning.status(self.repo)["pending_surprises"], [])


class RatingsTests(Base):
    def rate(self, *argv):
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ratings.run(["rate"] + list(argv)), 0)
        finally:
            os.chdir(cwd)

    def test_rate_writes_lesson_averages_morale_and_surprise(self):
        self.write_roster(morale=True)
        self.rate("Mistri_Kallu_Ram_6", "10", "--claimed", "done", "--actual", "true", "--lesson", "check twice")
        self.rate("Mistri_Kallu_Ram_6", "4", "--claimed", "done", "--actual", "was false", "--lesson", "verify")
        text = self.read(os.path.join(self.rd, "RATINGS.md"))
        self.assertIn("## Rubric", text)
        self.assertIn("| Mistri_Kallu_Ram | 7.0 | 2 |", text)
        lesson = self.read(os.path.join(self.rd, "lessons", "Mistri_Kallu_Ram.md"))
        self.assertIn("check twice", lesson)
        self.assertIn("verify", lesson)
        morale = self.read(os.path.join(self.rd, "MORALE.md"))
        self.assertIn("| Mistri_Kallu_Ram | 10 | 0 |", morale)  # 10 + 0 gold
        self.assertEqual(len(learning.status(self.repo)["pending_surprises"]), 1)

    def test_roster_average_column_and_no_morale(self):
        with open(os.path.join(self.rd, "ROSTER.md"), "w") as fh:
            fh.write("| No. | Name | Avg rating |\n|---|---|---|\n| 1 | Wk_Ram_1 | - |\n| 2 | Other_Sam_2 | - |\n")
        self.rate("Wk_Ram_1", "8", "--lesson", "ok")
        roster = self.read(os.path.join(self.rd, "ROSTER.md"))
        self.assertIn("| 8.0 (1) |", roster)
        self.assertFalse(os.path.exists(os.path.join(self.rd, "MORALE.md")))
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ratings.run(["refresh"]), 0)
        finally:
            os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
