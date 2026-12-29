import io
import json
import os
import tempfile
import unittest
from unittest import mock

from tests import on_linux
from troupe import install
from troupe.face import launch


def _tree(root):
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs)


class InstallFaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        self.repo = os.path.join(tmp.name, "repo")
        os.makedirs(self.home)
        os.makedirs(self.repo)
        icon = mock.patch.object(install.paths, "PACKAGE_DIR", os.path.join(tmp.name, "pkg"))
        icon.start()
        self.addCleanup(icon.stop)
        os.makedirs(os.path.join(tmp.name, "pkg", "face", "vscode"))
        on_linux(self)

    def go(self, **kw):
        out = io.StringIO()
        ok = install.install_face(self.repo, home=self.home, out=out, **kw)
        return ok, out.getvalue()

    def test_dry_run_writes_nothing(self):
        ok, text = self.go(dry_run=True)
        self.assertTrue(ok)
        self.assertEqual(_tree(self.home) + _tree(self.repo), [])
        self.assertIn("would", text)

    def test_real_run_writes_all_and_is_idempotent(self):
        settings = os.path.join(self.repo, ".claude", "settings.local.json")
        os.makedirs(os.path.dirname(settings))
        existing = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine stop"}]}]}}
        with open(settings, "w") as fh:
            json.dump(existing, fh)
        self.assertTrue(self.go()[0])
        data = json.load(open(settings))
        self.assertEqual(data["hooks"]["Stop"][0]["hooks"][0]["command"], "mine stop")
        for ev in install.FACE_EVENTS:
            last = data["hooks"][ev][-1]["hooks"][0]
            self.assertTrue(last["command"].endswith("bin/troupe hook event") or " hook event" in last["command"])
            self.assertIs(last["async"], True)
            self.assertEqual(last["timeout"], 5)
        self.assertEqual(len(data["hooks"]["Stop"]), 2)
        for rel in (".claude/commands/face.md", ".codex/skills/face/SKILL.md",
                    ".config/systemd/user/troupe-face.service", ".config/autostart/troupe-face.desktop",
                    ".local/share/applications/troupe-face.desktop"):
            self.assertTrue(os.path.exists(os.path.join(self.home, rel)), rel)
        self.assertIn("name: face", open(os.path.join(self.home, ".codex/skills/face/SKILL.md")).read())
        before = _tree(self.home) + _tree(self.repo)
        _, text = self.go()
        self.assertEqual(_tree(self.home) + _tree(self.repo), before)  # no backups, nothing new
        self.assertNotIn("updated", text)

    def test_vscode_link_and_pill_autostart(self):
        dest = os.path.join(self.home, ".vscode", "extensions", "troupe-face-0.1.0")
        self.go(dry_run=True)
        self.assertFalse(os.path.lexists(dest))
        _, text = self.go()
        # a link, or (Windows without Developer Mode) a copy that knows where troupe is
        self.assertTrue(os.path.islink(dest) or os.path.isfile(os.path.join(dest, "root.txt")))
        self.assertIn("reload VS Code", text)
        self.assertIn("face pill", open(os.path.join(self.home, ".config/autostart/troupe-face.desktop")).read())
        self.assertIn("face open", open(os.path.join(self.home, ".local/share/applications/troupe-face.desktop")).read())
        self.assertNotIn("reload VS Code", self.go()[1])  # already present: skipped

    def test_global_targets_user_settings(self):
        self.go(global_settings=True)
        self.assertTrue(os.path.exists(os.path.join(self.home, ".claude", "settings.json")))
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude")))


class LaunchTests(unittest.TestCase):
    def setUp(self):
        on_linux(self)

    def which(self, present):
        return lambda name: f"/usr/bin/{name}" if name in present else None

    def test_picks_chrome_first(self):
        with mock.patch.object(launch.shutil, "which", self.which({"chromium", "google-chrome", "xdg-open"})):
            self.assertEqual(launch.browser_command("http://x/"), ["/usr/bin/google-chrome", "--app=http://x/"])

    def test_falls_back_to_xdg_open_then_none(self):
        with mock.patch.object(launch.shutil, "which", self.which({"xdg-open"})):
            self.assertEqual(launch.browser_command("http://x/"), ["/usr/bin/xdg-open", "http://x/"])
        with mock.patch.object(launch.shutil, "which", self.which(set())):
            self.assertIsNone(launch.browser_command("http://x/"))

    def test_service_recovers_desktop_display_at_window_launch(self):
        manager = mock.Mock(returncode=0, stdout=(
            "DISPLAY=:1\nXAUTHORITY=/run/user/1001/gdm/Xauthority\n"
            "SECRET=do-not-copy\n"))
        with mock.patch.dict(os.environ, {"DISPLAY": "", "XAUTHORITY": ""}), \
             mock.patch.object(launch.subprocess, "run", return_value=manager), \
             mock.patch.object(launch, "read_token", return_value="tok"), \
             mock.patch.object(launch, "is_running", return_value=True), \
             mock.patch.object(launch.shutil, "which", self.which({"google-chrome"})), \
             mock.patch.object(launch.subprocess, "Popen") as popen:
            self.assertEqual(launch.run(["open"]), 0)
        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["DISPLAY"], ":1")
        self.assertEqual(env["XAUTHORITY"], "/run/user/1001/gdm/Xauthority")
        self.assertNotIn("SECRET", env)

    def test_open_spawns_server_only_when_down(self):
        with mock.patch.object(launch, "read_token", return_value="tok"), \
             mock.patch.object(launch, "is_running", return_value=True), \
             mock.patch.object(launch, "start_server") as start, \
             mock.patch.object(launch.shutil, "which", self.which({"brave-browser"})), \
             mock.patch.object(launch, "desktop_environment", return_value={}), \
             mock.patch.object(launch.subprocess, "Popen") as popen:
            self.assertEqual(launch.run(["open"]), 0)
        start.assert_not_called()
        self.assertEqual(popen.call_args[0][0], ["/usr/bin/brave-browser",
                                                 "--app=http://127.0.0.1:7377/?t=tok"])

    def test_pill_url_and_size(self):
        with mock.patch.object(launch, "read_token", return_value="tok"), \
             mock.patch.object(launch, "is_running", return_value=True), \
             mock.patch.object(launch.shutil, "which", self.which({"chromium"})), \
             mock.patch.object(launch, "desktop_environment", return_value={}), \
             mock.patch.object(launch.subprocess, "Popen") as popen:
            launch.run(["pill"])
        self.assertEqual(popen.call_args[0][0], ["/usr/bin/chromium",
                         "--app=http://127.0.0.1:7377/static/pill.html?t=tok", "--window-size=260,120"])


class VscodeExtTests(unittest.TestCase):
    def test_manifest(self):
        d = os.path.join(install.paths.PACKAGE_DIR, "face", "vscode")
        pkg = json.load(open(os.path.join(d, "package.json")))
        self.assertIn("vscode", pkg["engines"])
        self.assertEqual(pkg["contributes"]["commands"][0]["command"], "troupe.face.open")
        self.assertIn("$(sparkle) Face", open(os.path.join(d, "extension.js")).read())


class OwnInstallOnly(unittest.TestCase):
    """stop and uninstall must never reach a second install (or the real one, from a test copy)."""

    def test_only_servers_of_this_troupe_home(self):
        import tempfile
        from troupe import paths
        with tempfile.TemporaryDirectory() as root:
            for pid, home in (("101", paths.troupe_home()), ("102", "/another/home/.troupe")):
                os.makedirs(os.path.join(root, pid))
                with open(os.path.join(root, pid, "cmdline"), "wb") as fh:
                    fh.write(b"python3\0-m\0troupe\0face\0serve\0")
                with open(os.path.join(root, pid, "environ"), "wb") as fh:
                    fh.write(b"TROUPE_HOME=" + home.encode() + b"\0")
            on_linux(self)
            self.assertEqual(launch._server_pids(root), [101])

    def test_uninstall_leaves_a_listener_it_did_not_install(self):
        import tempfile
        from troupe.alex import cli
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "TROUPE_HOME": os.path.join(home, ".troupe")}), \
                mock.patch.object(cli, "_systemctl") as systemctl:
            cli.uninstall()
        systemctl.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class StopSafetyTest(unittest.TestCase):
    def test_only_real_face_servers_match(self):
        from troupe.face.launch import _is_face_server as f
        self.assertTrue(f(["python3", "-m", "troupe", "face", "serve", "--no-open"]))
        self.assertTrue(f(["/opt/x/troupe/bin/troupe", "face", "serve"]))
        self.assertFalse(f(["bash", "-c", "troupe face stop; python3 -m troupe face serve"]))
        self.assertFalse(f(["vim", "notes on troupe face serve"]))
        self.assertFalse(f(["python3", "-m", "troupe", "face", "open"]))
        self.assertFalse(f([]))
