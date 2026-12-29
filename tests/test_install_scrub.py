import glob
import io
import json
import os
import tempfile
import unittest

from troupe import install, scrub


def _write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


class ScrubTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def kinds(self, text, terms=None):
        _write(self.root, "f.txt", text)
        return sorted(h["kind"] for h in scrub.scan([self.root], terms))

    def test_finds_each_kind(self):
        cases = {
            "ipv4": "host " + "203.0.113." + "7",
            "email": "mail " + "alice" + "@" + "corp-mail" + ".io",
            "uri": "url = " + "mongodb" + "://" + "db.corp-mail.io" + ":27017/x",
            "home_path": "path " + "/home/" + "alice42" + "/proj",
        }
        secrets = [
            "sk" + "-" + "a1B2c3D4e5F6g7H8i9J0k1L2",
            "sk" + "-ant-" + "a1B2c3D4e5F6g7H8i9J0",
            "AK" + "IA" + "ABCDEFGHIJKLMNOP",
            "ghp" + "_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7",
            "xox" + "b-" + "1234567890-abcdef",
            "AI" + "za" + "A" * 35,
            "-----BEGIN RSA PRIVATE" + " KEY-----",
            "API_" + "TOKEN=" + "x9Zk3Qw8Lm2Vb7Nc4Rt6Yh1",
        ]
        for kind, text in cases.items():
            self.assertEqual(self.kinds(text), [kind], text)
        for text in secrets:
            self.assertEqual(self.kinds(text), ["secret"], text)

    def test_credential_uri(self):
        self.assertIn("uri", self.kinds("https://bob:" + "hunter22" + "@host.test/x"))

    def test_ignores_safe_cases(self):
        safe = [
            "127.0.0.1 0.0.0.0 10.1.2.3 192.168.1.5 172.20.0.1",
            "version 1.2.3.4 and v2.3.4.5 and pkg==9.8.7.6",
            "256.1.1.1 and 1.2.3.4.5",
            "bob@example.com noreply@anything.dev",
            "mongodb" + "://localhost:27017 redis" + "://127.0.0.1:6379",
            "postgres" + "://<host>/db",
            "path /home/user/proj and /Users/you/x",
            "API_KEY=changeme",
            "API_KEY=" + "your_key_example_value_here",
        ]
        for text in safe:
            self.assertEqual(self.kinds(text), [], text)

    def test_allow_marker(self):
        self.assertEqual(self.kinds("203.0.113." + "7  # scrub:allow"), [])

    def test_terms_file(self):
        term_file = _write(self.root, "terms.txt", "# comment\n\nAcmeCorp\n")
        terms = scrub.load_terms(term_file)
        self.assertEqual(terms, ["AcmeCorp"])
        sub = os.path.join(self.root, "src")
        _write(sub, "a.txt", "built for acmecorp users")
        _write(sub, "b.txt", "nothing here")
        hits = scrub.scan([sub], terms)
        self.assertEqual([(os.path.basename(h["file"]), h["line"], h["kind"]) for h in hits],
                         [("a.txt", 1, "term")])

    def test_skips_dirs_and_binary(self):
        bad = "203.0.113." + "7"
        _write(self.root, ".git/x.txt", bad)
        _write(self.root, "__pycache__/x.txt", bad)
        _write(self.root, ".troupe/state/s.json", bad)
        _write(self.root, ".troupe/runs/r.md", bad)
        _write(self.root, ".troupe/scrub_terms.txt", bad)
        with open(os.path.join(self.root, "b.bin"), "wb") as fh:
            fh.write(b"\0" + bad.encode())
        self.assertEqual(scrub.scan([self.root], []), [])

    def test_run_exit_codes(self):
        _write(self.root, "ok.txt", "fine")
        terms = _write(self.root, "scrub_terms.txt", "zzz\n")
        self.assertEqual(scrub.run([self.root, "--terms", terms]), 0)
        _write(self.root, "bad.txt", "zzz here")
        self.assertEqual(scrub.run([self.root, "--terms", terms, "--json"]), 1)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        self.out = io.StringIO()
        self.settings = os.path.join(self.repo, ".claude", "settings.local.json")

    def go(self, **kw):
        return install.install(self.repo, out=self.out, **kw)

    def load(self, *rel):
        with open(os.path.join(self.repo, *rel), encoding="utf-8") as fh:
            return json.load(fh)

    def test_fresh_install(self):
        self.assertTrue(self.go())
        hooks = self.load(".claude", "settings.local.json")["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"})
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "Bash|PowerShell")
        # Windows runs the launcher (its shell knows no `PYTHONPATH=... command`), the others the module
        self.assertRegex(hooks["Stop"][0]["hooks"][0]["command"], r'(-m troupe|bin/troupe") hook stop$')
        for rel in ((".mcp.json",), (".gemini", "settings.json")):
            troupe = self.load(*rel)["mcpServers"]["troupe"]
            self.assertEqual(troupe["args"], ["-m", "troupe", "bus", "serve"])
            self.assertEqual(troupe["env"]["PYTHONPATH"], install.package_root())

    def test_merge_keeps_user_keys_and_is_idempotent(self):
        user_hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
        original = {"model": "opus", "hooks": {"PreToolUse": [user_hook]},
                    "permissions": {"allow": ["Read"]}}
        _write(self.repo, ".claude/settings.local.json", json.dumps(original))
        _write(self.repo, ".mcp.json", json.dumps({"mcpServers": {"other": {"command": "x"}}}))
        self.go()
        first = self.load(".claude", "settings.local.json")
        self.assertEqual(first["model"], "opus")
        self.assertEqual(first["permissions"], {"allow": ["Read"]})
        self.assertEqual(first["hooks"]["PreToolUse"][0], user_hook)
        self.assertEqual(len(first["hooks"]["PreToolUse"]), 2)
        self.assertIn("other", self.load(".mcp.json")["mcpServers"])
        self.assertIn("troupe", self.load(".mcp.json")["mcpServers"])
        backups = glob.glob(self.settings + ".bak-*")
        self.assertEqual(len(backups), 1)
        with open(backups[0], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), original)
        self.go()
        self.assertEqual(self.load(".claude", "settings.local.json"), first)
        self.assertEqual(len(glob.glob(self.settings + ".bak-*")), 1)

    def test_refuses_invalid_json(self):
        _write(self.repo, ".claude/settings.local.json", "{not json")
        self.assertFalse(self.go(targets=("claude",)))
        with open(self.settings, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{not json")
        self.assertIn("REFUSED", self.out.getvalue())
        self.assertEqual(glob.glob(self.settings + ".bak-*"), [])

    def test_dry_run_writes_nothing(self):
        _write(self.repo, ".claude/settings.local.json", json.dumps({"a": 1}))
        self.assertTrue(self.go(dry_run=True))
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".mcp.json")))
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".gemini")))
        self.assertEqual(self.load(".claude", "settings.local.json"), {"a": 1})
        self.assertEqual(glob.glob(self.settings + ".bak-*"), [])
        self.assertIn("+", self.out.getvalue())

    def test_codex_snippet_and_global(self):
        self.go(targets=("codex",))
        self.assertIn("[mcp_servers.troupe]", self.out.getvalue())
        codex_home = os.path.join(self.repo, "cx")
        old = os.environ.get("CODEX_HOME")
        os.environ["CODEX_HOME"] = codex_home
        try:
            cfg = _write(codex_home, "config.toml", 'model = "x"\n')
            self.go(targets=("codex",), global_codex=True)
            self.go(targets=("codex",), global_codex=True)
            with open(cfg, encoding="utf-8") as fh:
                text = fh.read()
            self.assertEqual(text.count("[mcp_servers.troupe]"), 1)
            self.assertTrue(text.startswith('model = "x"'))
            self.assertEqual(len(glob.glob(cfg + ".bak-*")), 1)
        finally:
            if old is None:
                os.environ.pop("CODEX_HOME")
            else:
                os.environ["CODEX_HOME"] = old


if __name__ == "__main__":
    unittest.main()
