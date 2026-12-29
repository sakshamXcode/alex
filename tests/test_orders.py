"""When does a message order a commit or a push? (The same rules as in Troupe Lite.)"""
import json
import os
import tempfile
import unittest

from troupe import orders

ORDERS = {
    "commit": [
        "Commit this but don't push.", "now commit", "please commit this", "Looks good, commit it.",
        "commit with message 'fix typo'", "commit src/app.py", "commit everything", "Commit: fix the header",
    ],
    "push": [
        "push it", "commit and push", "can you push it?", "could you please commit and push?", "push", "git push",
        "push to main", "push to the forge repo", "also commit and push the changes for forge in its repo",
        "yes, push it to the forge repo", "yes, make the normal commit and push it", "fix the typo, then push",
        "I want you to push it", "go ahead and push", "No, push it", "run the tests and push when they pass",
        "push main", "push --force to origin", "force push it", "commit + push", "push the changes",
        "you need to push this now",
    ],
}
NO_ORDERS = {
    "commit": [
        "what was the last commit?", "why did my last commit break the build?", "write a commit message",
        "commit messages should be short", "the commit broke the build", "show me the commit history",
        "fix the pre-commit hook", "revert the last commit", "explain what a commit is",
    ],
    "push": [
        "add a push notification button", "implement push notifications", "don\u2019t push yet",
        "don't commit, push or deploy", "do not commit or push", "before you push, run the tests",
        "I'll push it myself", "how to push", "should I push?", "is it ready to push?",
        "make the script push data to the server", "I pushed it already", "did you push?",
        "the push button is broken", "push notifications should work", "can you push or should I?", "no push for now",
        "never push", "users push the button twice", "if the push fails, retry",
    ],
}
GIT = [  # command line, the guarded actions in it
    ("git commit -m x && git push origin main", ["commit", "push"]), ("git -C /repo commit -am fix", ["commit"]),
    ("git status && git log --oneline", []), ("git.exe push", ["push"]), ("GIT PUSH", ["push"]), ("cmd /c git push", ["push"]),
    ('& "C:\\Program Files\\Git\\cmd\\git.exe" push', ["push"]), ("/usr/bin/git push", ["push"]), ("sh -c 'git push'", ["push"]),
    ('git -c user.name="a b" commit -m x', ["commit"]), ("git --no-pager -C 'a b' push", ["push"]),
    ("git stash push", []), ("git commit-tree x", []), ("gh repo create x --source . --push", ["push"]), ("gh repo view", []),
]
OFFERS = [  # what the agent said, what the user answers, whether that orders a push
    ("All tests pass. Shall I commit and push it?", "yes", True), ("Done.\n\nWant me to push this to GitHub?", "ok, go ahead", True),
    ("Want me to push it, or keep it local?", "yes", False), ("Want me to push it?", "yes, but wait for CI", False),
    ("Want me to push it?", "fix the header first", False), ("I pushed nothing. Want me to refactor?", "yes", False),
    ("Shall I leave it without a push?", "yes", False),
]

class WhatPeopleSay(unittest.TestCase):
    def test_orders(self):
        for want, rows in ((True, ORDERS), (False, NO_ORDERS)):
            for word, messages in rows.items():
                for message in messages:
                    with self.subTest(message=message, word=word):
                        self.assertEqual(orders.orders(message, word), want)

    def test_a_yes_to_an_offer(self):
        for reply, answer, want in OFFERS:
            with self.subTest(reply=reply, answer=answer):
                self.assertEqual(orders.agrees(answer) and orders.offers(reply, "push"), want)

    def test_git_command_lines(self):
        for cmd, want in GIT:
            with self.subTest(cmd=cmd):
                self.assertEqual(orders.git_actions(cmd), want)

    def test_the_offer_is_read_from_the_transcript(self):
        def line(kind, text, **more):
            return json.dumps(dict({"type": kind, "message": {"role": kind, "content": [{"type": "text", "text": text}]}}, **more))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "t.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join([line("user", "fix it"), line("assistant", "Fixed \u2713. Shall I commit it?"),
                                    line("assistant", "Want me to push?", isSidechain=True), "{broken", line("user", "yes")]))
            self.assertEqual(orders.ordered({"prompt": "yes", "transcript_path": path}), {"commit": True, "push": False})
            self.assertEqual(orders.ordered({"prompt": "no", "transcript_path": path}), {"commit": False, "push": False})
        self.assertEqual(orders.ordered({"prompt": "yes", "transcript_path": "/nowhere"}), {"commit": False, "push": False})
        self.assertEqual(orders.ordered({"prompt": "yes"}), {"commit": False, "push": False})


if __name__ == "__main__":
    unittest.main()
