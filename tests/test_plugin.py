"""The repository as a Claude Code plugin: complete, consistent, and never the home of permanent hooks."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import troupe
from troupe import install, paths, setup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class ManifestTests(unittest.TestCase):
    def test_versions_agree(self):
        plugin = json.loads(read(".claude-plugin", "plugin.json"))
        market = json.loads(read(".claude-plugin", "marketplace.json"))
        self.assertEqual(plugin["version"], troupe.__version__)
        self.assertEqual([p["name"] for p in market["plugins"]], [plugin["name"]])
        self.assertIn(f"## {troupe.__version__} ", read("CHANGELOG.md"))

    def test_skill_has_a_name_and_a_description(self):
        for name in os.listdir(os.path.join(ROOT, "skills")):
            head = read("skills", name, "SKILL.md").split("---")[1]
            self.assertIn(f"name: {name}\n", head)
            self.assertLess(len(re.search(r"^description: (.+)$", head, re.M).group(1)), 1024)

    def test_pages_load_nothing_from_other_servers(self):
        web = os.path.join(ROOT, "troupe", "face", "web")
        for folder, _, names in os.walk(web):
            for name in names:
                if name.endswith((".html", ".css")):
                    text = read(os.path.relpath(os.path.join(folder, name), ROOT))
                    self.assertIsNone(re.search(r"""(?:src|href)=["']https?://[^"']+\.(?:js|css|woff2?)|url\(["']?https?:|@import\s+["']https?:""", text), name)


class PluginFolderTests(unittest.TestCase):
    """The plugin's own folder is replaced with every update, so nothing permanent may point into it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.object(paths, "PACKAGE_DIR", os.path.join(tmp.name, "plugins", "cache", "alex", "alex", "0.2.0", "troupe")),
                      mock.patch.object(paths, "repo_root", return_value=tmp.name),
                      mock.patch.dict(os.environ, {"TROUPE_HOME": os.path.join(tmp.name, "home")})):
            patch.start()
            self.addCleanup(patch.stop)
        self.dir = tmp.name

    def test_install_and_setup_refuse_and_say_how(self):
        for run in (lambda: install.run([]), lambda: install.run(["--face"]), lambda: setup.setup(["--defaults"])):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(run(), 1)
            self.assertIn("install.ps1" if os.name == "nt" else "install.sh", err.getvalue())
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_normal_copy_is_fine(self):
        with mock.patch.object(paths, "PACKAGE_DIR", os.path.join(self.dir, "alex", "troupe")):
            self.assertEqual(paths.plugin_copy_problem(), "")


class LauncherTests(unittest.TestCase):
    def exit_code(self, *argv):
        return subprocess.run(argv, capture_output=True, timeout=60, cwd=ROOT).returncode

    def test_python_file(self):
        self.assertEqual(self.exit_code(sys.executable, "bin/troupe", "--help"), 0)
        self.assertNotEqual(self.exit_code(sys.executable, "bin/troupe", "no-such-command"), 0)

    @unittest.skipUnless(os.name == "nt", "the .cmd launchers are for Windows")
    def test_cmd_launchers_report_failure(self):
        for name in ("alex.cmd", "troupe.cmd"):
            self.assertEqual(self.exit_code("cmd", "/c", os.path.join(ROOT, "bin", name), "--help"), 0)
            self.assertNotEqual(self.exit_code("cmd", "/c", os.path.join(ROOT, "bin", name), "no-such-command"), 0)

    @unittest.skipIf(os.name == "nt", "Windows starts the .cmd launchers")
    def test_shell_launchers(self):
        for name in ("alex", "troupe"):
            self.assertEqual(self.exit_code(os.path.join(ROOT, "bin", name), "--help"), 0)
            self.assertNotEqual(self.exit_code(os.path.join(ROOT, "bin", name), "no-such-command"), 0)


if __name__ == "__main__":
    unittest.main()
