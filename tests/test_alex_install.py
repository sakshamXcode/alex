import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from tests import on_linux
from troupe import install, osal
from troupe.alex import cli, settings


def _tree(root):
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"TROUPE_HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def test_defaults_all_off(self):
        data = settings.load()
        for key in ("ears_enabled", "brain_enabled", "weather_enabled", "news_enabled"):
            self.assertIs(data[key], False)
        self.assertEqual(data["mail_route"], "off")
        self.assertEqual(data["daily_token_cap"], 0)
        self.assertEqual((data["max_ai_workers"], data["troupe_ram_cap_mb"]), (3, 3072))
        for feature in ("ears", "brain", "weather", "news", "mail"):
            self.assertFalse(settings.is_on(feature))

    def test_local_kitten_voice_settings(self):
        self.assertEqual(settings.set_value("tts_engine", "kitten"), "kitten")
        self.assertEqual(settings.set_value("kitten_voice", "Bruno"), "bruno")
        self.assertEqual(settings.set_value("kitten_speed", "1.1"), 1.1)
        with self.assertRaises(settings.InvalidSetting):
            settings.set_value("kitten_speed", "1.6")

    def test_set_get_validation(self):
        for key, val in (("ears_enabled", "on"), ("mail_route", "graph"), ("consent_mic", "yes")):
            with self.assertRaises(settings.InvalidSetting, msg=key):     # permissions come only from `alex setup`
                settings.set_value(key, val)
        self.assertFalse(settings.is_on("ears"))
        data = settings.load()
        data.update(consent_mic=True, consent_mail=True)                   # what `alex setup` writes on a yes
        settings.save(data)
        self.assertEqual(settings.set_value("ears_enabled", "on"), True)
        self.assertTrue(settings.is_on("ears"))
        self.assertEqual(settings.get("ears_enabled"), True)
        settings.set_value("daily_token_cap", "5000")
        self.assertEqual(settings.get("daily_token_cap"), 5000)
        settings.set_value("mail_route", "graph")
        self.assertTrue(settings.is_on("mail"))
        for key, bad in (("mail_route", "pigeon"), ("stt_engine", "x"), ("daily_token_cap", "-1"),
                         ("ears_enabled", "maybe"), ("max_ai_workers", "0"), ("nope", "1"), ("lat", "99")):
            with self.assertRaises(settings.InvalidSetting, msg=key):
                settings.set_value(key, bad)
        self.assertEqual(settings.get("mail_route"), "graph")

    def test_unknown_keys_preserved_and_atomic(self):
        with open(settings.settings_path(), "w") as fh:
            json.dump({"custom": [1, 2], "city": "Pune"}, fh)
        settings.set_value("name", "Raja")
        with open(settings.settings_path()) as fh:
            raw = json.load(fh)
        self.assertEqual(raw["custom"], [1, 2])
        self.assertEqual((raw["city"], raw["name"]), ("Pune", "Raja"))
        self.assertEqual(settings.load()["custom"], [1, 2])
        self.assertEqual([f for f in os.listdir(os.path.dirname(settings.settings_path()))], ["settings.json"])

    def test_bad_file_falls_back_to_defaults(self):
        with open(settings.settings_path(), "w") as fh:
            fh.write("{broken")
        self.assertEqual(settings.load()["clap_count"], 3)


class InstallAlexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        os.makedirs(self.home)
        on_linux(self)

    def go(self, **kw):
        out = io.StringIO()
        ok = install.install_alex(home=self.home, out=out, **kw)
        return ok, out.getvalue()

    def test_dry_run_writes_nothing(self):
        ok, text = self.go(dry_run=True)
        self.assertTrue(ok)
        self.assertEqual(_tree(self.home), [])
        self.assertIn("would create", text)

    def test_real_run_disabled_and_idempotent(self):
        with mock.patch("subprocess.run", side_effect=AssertionError("must not run systemctl")):
            ok, text = self.go()
        self.assertTrue(ok)
        units = os.path.join(self.home, ".config", "systemd", "user")
        for sub in ("ears",):
            body = open(os.path.join(units, f"alex-{sub}.service")).read()
            self.assertIn(f"-m troupe alex {sub}", body)
            self.assertIn("Restart=on-failure", body)
        desktop = open(os.path.join(self.home, ".config", "autostart", "troupe-home.desktop")).read()
        self.assertIn("X-GNOME-Autostart-enabled=false", desktop)
        self.assertNotIn("enabled=true", desktop)
        self.assertIn("systemctl --user enable --now alex-ears.service", text)
        self.assertFalse(os.path.exists(os.path.join(units, "alex-brain.service")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config", "systemd", "user",
                                                    "default.target.wants")))
        before = _tree(self.home)
        ok, text = self.go()
        self.assertTrue(ok)
        self.assertEqual(_tree(self.home), before)
        self.assertNotIn("backup", text)


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"TROUPE_HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.run(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_questions_lists_every_decision(self):
        code, out, _ = self.call("questions")
        self.assertEqual(code, 0)
        for needle in ("city", "name", "stt_engine", "whisper", "piper", "mail_route", "policy",
                       "daily_token_cap", "max_ai_workers", "troupe_ram_cap_mb",
                       "systemctl --user enable" if osal.OS == "linux" else "troupe alex autostart on"):
            self.assertIn(needle, out)
        self.assertEqual(len(cli.QUESTIONS), 8)

    def test_set_and_status(self):
        self.assertEqual(self.call("set", "city", "Pune")[0], 0)
        self.assertEqual(self.call("set", "mail_route", "bad")[0], 2)
        with mock.patch.object(cli.shutil, "which", return_value=None):
            code, out, _ = self.call("status")
        self.assertEqual(code, 0)
        self.assertIn("ears", out)
        self.assertIn("city=Pune", out)

    def test_ears_missing_module_explains(self):
        with mock.patch.object(cli.importlib, "import_module", side_effect=ImportError):
            code, _, err = self.call("brain")
        self.assertEqual(code, 1)
        self.assertIn("not installed", err)

    def test_registered_in_main_cli(self):
        from troupe import cli as main_cli
        self.assertIn("alex", main_cli.COMMANDS)


if __name__ == "__main__":
    unittest.main()
