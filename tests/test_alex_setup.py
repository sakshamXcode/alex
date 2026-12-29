"""`alex setup | start | doctor | uninstall`: answers, consent defaults, login start only on yes, no keys stored."""
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from troupe import cli, setup
from troupe.alex import settings, tools_mcp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONSENT_KEYS = [k for k, _ in setup.PERMISSIONS]


def fake_osal():
    calls = []
    ns = types.SimpleNamespace(
        OS="linux", calls=calls,
        autostart_install=lambda name, argv, description="", **kw: calls.append(("install", name, list(argv))) or "/x/alex.service",
        autostart_remove=lambda name: calls.append(("remove", name)) or False,
        autostart_status=lambda name: False,
        self_cmd=lambda *a, windowless=False: ["python", "bin/troupe"] + list(a),
        self_env=lambda base=None: {},
        detach_kwargs=lambda: {},
        speech_engines=lambda: ["spd-say"],
        mic_capture_cmd=lambda *a, **k: ["parecord"],
        mic_capture_hint=lambda: "install parecord",
        pid_alive=lambda pid: False,
        terminate=lambda pid, force=False: True,
        find_app_browsers=lambda: [],
    )
    return ns


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        env = mock.patch.dict(os.environ, {"TROUPE_HOME": os.path.join(self.tmp, "troupe"),
                                           "HOME": os.path.join(self.tmp, "home")})
        env.start()
        self.addCleanup(env.stop)
        for var in setup.API_ENV.values():
            os.environ.pop(var, None)
        self.osal = fake_osal()
        p = mock.patch.object(setup, "_osal", return_value=self.osal)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(setup, "detect_providers", side_effect=self._providers)
        q.start()
        self.addCleanup(q.stop)

    @staticmethod
    def _providers(env=None):
        env = os.environ if env is None else env
        out = {"claude": (True, "found `claude`"), "gemini": (False, "`gemini` not found")}
        for prov, var in setup.API_ENV.items():
            out[prov] = (bool(env.get(var)), var)
        out["auto"] = (True, "cli")
        return out

    def run_setup(self, *argv, answers=None, inp=None):
        args = list(argv)
        if answers is not None:
            path = os.path.join(self.tmp, "answers.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(answers, fh)
            args += ["--answers", path]
        out = io.StringIO()
        code = setup.setup(args, inp=inp, out=out)
        return code, out.getvalue()

    def raw(self):
        with open(settings.settings_path(), encoding="utf-8") as fh:
            return fh.read()


class SetupWizardTests(Base):
    def test_defaults_first_run_every_permission_is_no_and_nothing_autostarts(self):
        code, out = self.run_setup("--defaults")
        self.assertEqual(code, 0)
        cfg = settings.load()
        for key in CONSENT_KEYS:
            self.assertIs(cfg[key], False, key)
            self.assertIn("at", cfg["consent_log"][key])           # every answer is recorded with a timestamp
        self.assertTrue(cfg["setup_done_at"])
        self.assertFalse(cfg["ears_enabled"])
        self.assertEqual(cfg["mail_route"], "off")
        self.assertEqual(cfg["name"], "")                           # neutral: nobody's name is preset
        self.assertNotIn("install", [c[0] for c in self.osal.calls])
        self.assertIn("alex start", out)

    def test_answers_file_sets_values_and_autostart_only_on_yes(self):
        answers = {"name": "Sam", "city": "Lisbon", "weather_country_code": "pt", "currency": "eur",
                   "provider": "anthropic_api", "model": "claude-sonnet-5-5", "daily_token_cap": 50000,
                   "large_run_threshold_tokens": 30000, "tts_engine": "auto", "news_enabled": True,
                   "consent_autostart": True, "consent_mic": True, "consent_voice": True, "stt_engine": "browser"}
        code, out = self.run_setup(answers=answers)
        self.assertEqual(code, 0)
        cfg = settings.load()
        self.assertEqual((cfg["name"], cfg["city"], cfg["weather_country_code"], cfg["currency"]),
                         ("Sam", "Lisbon", "PT", "EUR"))
        self.assertEqual((cfg["provider"], cfg["model"], cfg["daily_token_cap"], cfg["large_run_threshold_tokens"]),
                         ("anthropic_api", "claude-sonnet-5-5", 50000, 30000))
        self.assertTrue(cfg["consent_autostart"] and cfg["consent_mic"] and cfg["consent_voice"])
        self.assertFalse(cfg["consent_launch_agents"] or cfg["consent_self_edit"] or cfg["consent_mail"])
        self.assertTrue(cfg["ears_enabled"])
        self.assertTrue(settings.is_on("ears"))
        installs = {c[1]: c[2] for c in self.osal.calls if c[0] == "install"}
        self.assertEqual(sorted(installs), ["alex-ears", "troupe-face"])       # names osal/uninstall look for
        self.assertEqual(installs["troupe-face"][-3:], ["face", "serve", "--no-open"])
        self.assertEqual(installs["alex-ears"][-2:], ["alex", "ears"])
        self.assertIn("ANTHROPIC_API_KEY", out)                    # told which variable to set; key not present
        self.assertIn("Sam", out)

    def test_autostart_no_removes_and_never_installs(self):
        self.run_setup(answers={"consent_autostart": False, "consent_mic": True})
        self.assertEqual({c[0] for c in self.osal.calls}, {"remove"})
        self.assertIn(("remove", "troupe-face"), self.osal.calls)

    def test_autostart_yes_without_mic_starts_no_listener(self):
        self.run_setup(answers={"consent_autostart": True})
        installs = [c[1] for c in self.osal.calls if c[0] == "install"]
        self.assertEqual(installs, ["troupe-face"])
        self.assertIn(("remove", "alex-ears"), self.osal.calls)

    def test_rerun_keeps_values_as_defaults(self):
        self.run_setup(answers={"name": "Dr. Rao", "city": "Pune", "consent_voice": True, "consent_mail": True,
                                "mail_route": "graph", "daily_token_cap": 1234})
        self.osal.calls.clear()
        code, _ = self.run_setup("--defaults")
        self.assertEqual(code, 0)
        cfg = settings.load()
        self.assertEqual((cfg["name"], cfg["city"], cfg["daily_token_cap"], cfg["mail_route"]),
                         ("Dr. Rao", "Pune", 1234, "graph"))
        self.assertTrue(cfg["consent_voice"] and cfg["consent_mail"])
        self.assertFalse(cfg["consent_autostart"])
        self.assertNotIn("install", [c[0] for c in self.osal.calls])

    def test_no_api_key_is_ever_written(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-test-secret-123"
        self.addCleanup(os.environ.pop, "ANTHROPIC_API_KEY", None)
        code, out = self.run_setup(answers={"provider": "anthropic_api", "model": "claude-sonnet-5-5",
                                            "anthropic_api_key": "sk-test-secret-123",
                                            "api_key": "sk-test-secret-123", "name": "sk-test-secret-123"})
        self.assertEqual(code, 0)
        self.assertNotIn("sk-test-secret-123", self.raw())
        self.assertNotIn("api_key", self.raw())
        self.assertIn("never stored", out)

    def test_interactive_enter_means_no_for_every_permission(self):
        replies = iter(["Ari", "", "", "", "", "claude", "", "", "", "", "", "", ""])

        def inp(prompt):
            if prompt.rstrip().endswith("[y/N]:"):
                return ""                                           # Enter on every permission
            try:
                return next(replies)
            except StopIteration:
                return ""
        code, out = self.run_setup(inp=inp)
        self.assertEqual(code, 0)
        cfg = settings.load()
        self.assertEqual(cfg["name"], "Ari")
        self.assertEqual(cfg["provider"], "claude")
        self.assertFalse(any(cfg[k] for k in CONSENT_KEYS))
        self.assertNotIn("install", [c[0] for c in self.osal.calls])

    def test_interactive_yes_needs_an_explicit_y(self):
        def inp(prompt):
            if "listen to your microphone" in prompt and "[y/N]" in prompt:
                return "y"
            return ""
        self.run_setup(inp=inp)
        cfg = settings.load()
        self.assertTrue(cfg["consent_mic"])
        self.assertFalse(cfg["consent_autostart"])

    def test_bad_answer_is_reported(self):
        code, _ = self.run_setup(answers={"currency": "euros"})
        self.assertEqual(code, 2)

    def test_env_hint_per_os(self):
        self.assertIn("SetEnvironmentVariable", setup.env_hint("OPENAI_API_KEY", "windows"))
        self.assertIn("export OPENAI_API_KEY", setup.env_hint("OPENAI_API_KEY", "linux"))
        self.assertIn("launchctl setenv", setup.env_hint("OPENAI_API_KEY", "macos"))


class ConsentGateTests(Base):
    def test_permissions_cannot_be_set_outside_setup(self):
        for key in ("consent_mic", "consent_launch_agents"):
            with self.assertRaises(settings.InvalidSetting):
                settings.set_value(key, "yes")
        with self.assertRaises(settings.InvalidSetting):
            settings.set_value("ears_enabled", "on")                 # needs the microphone permission first
        res = tools_mcp._settings_set({"key": "consent_self_edit", "value": True})
        self.assertIn("alex setup", res["off"])

    def test_file_edits_cannot_switch_on_a_refused_feature(self):
        settings.save({"ears_enabled": True, "mail_route": "graph"})
        cfg = settings.load()
        self.assertFalse(cfg["ears_enabled"])
        self.assertEqual(cfg["mail_route"], "off")
        self.assertFalse(settings.is_on("ears") or settings.is_on("mail"))

    def test_tools_answer_off_until_allowed(self):
        self.run_setup("--defaults")
        for fn, args in ((tools_mcp._build_feature, {"request": "add a widget"}),
                         (tools_mcp._start_job, {"title": "t", "brief": "b"}),
                         (tools_mcp._ask_claude_code, {"text": "hi"}),
                         (tools_mcp._mail, {}), (tools_mcp._agents_stop, {"id": "1"})):
            self.assertEqual(fn(args), {"off": fn(args)["off"]})
            self.assertIn("enable with `alex setup`", fn(args)["off"])

    def test_tool_descriptions_use_the_configured_address(self):
        names = " ".join(t["description"] for t in tools_mcp.tools_for({"name": "Sam"}))
        neutral = " ".join(t["description"] for t in tools_mcp.tools_for({}))
        self.assertIn("Sam", names)
        self.assertNotIn("{user}", names + neutral)
        self.assertIn("the user", neutral)

    def test_server_gates(self):
        from troupe.face import server
        self.assertIn("alex setup", server._consent_off("voice")["off"])
        face = types.SimpleNamespace(SPEAK_NEEDS_HOME=False)
        with mock.patch("troupe.alex.voice.speak") as speak:
            self.assertFalse(server.FaceServer.speak(face, "hello"))
            speak.assert_not_called()
        self.assertIn("alex setup", server.FaceServer.alex_build(face, "x")["off"])
        self.assertIn("alex setup", server.FaceServer.start_job(face, "t", "brief")["off"])


class StartDoctorTests(Base):
    def test_start_refuses_before_setup_and_at_login_without_consent(self):
        out = io.StringIO()
        with mock.patch("troupe.face.launch.ensure_server") as ensure:
            self.assertEqual(setup.start([], out=out), 1)
            self.run_setup("--defaults")
            self.assertEqual(setup.start(["--login"], out=out), 0)
            ensure.assert_not_called()
        self.assertIn("alex setup", out.getvalue())

    def test_start_runs_server_and_home_but_no_listener_without_mic(self):
        self.run_setup("--defaults")
        out = io.StringIO()
        with mock.patch("troupe.face.launch.ensure_server", return_value=True), \
                mock.patch("troupe.alex.cli.run", return_value=0) as home, \
                mock.patch("subprocess.Popen") as popen:
            self.assertEqual(setup.start([], out=out), 0)
        home.assert_called_once_with(["home"])
        popen.assert_not_called()
        self.assertIn("listener: off", out.getvalue())

    def test_doctor_reports_consents_and_tools(self):
        self.run_setup(answers={"consent_voice": True})
        out = io.StringIO()
        with mock.patch("troupe.face.launch.is_running", return_value=False):
            self.assertEqual(setup.doctor([], out=out), 0)
        text = out.getvalue()
        for want in ("python", "provider claude", "microphone", "start at login", "consent_voice", "YES"):
            self.assertIn(want, text)

    def test_uninstall_asks_and_defaults_to_no(self):
        out = io.StringIO()
        self.assertEqual(setup.uninstall([], inp=lambda p: "", out=out), 0)
        self.assertIn("Nothing removed", out.getvalue())
        self.assertEqual(self.osal.calls, [])


class LauncherTests(unittest.TestCase):
    def test_alex_main_dispatch(self):
        with mock.patch("troupe.setup.run", return_value=0) as srun, mock.patch("troupe.alex.cli.run", return_value=0) as arun:
            self.assertEqual(cli.alex_main(["doctor"]), 0)
            srun.assert_called_with(["doctor"])
            cli.alex_main(["alex", "status"])
            arun.assert_called_with(["status"])
        for name in ("setup", "start", "stop", "doctor", "uninstall"):
            self.assertEqual(cli.COMMANDS[name][0], "setup")

    def test_launchers_exist_and_help_runs(self):
        with open(os.path.join(ROOT, "bin", "alex.cmd"), "rb") as fh:
            cmd = fh.read()
        self.assertIn(b"\r\n", cmd)
        self.assertIn(b"alex.py", cmd)
        with open(os.path.join(ROOT, "bin", "alex"), encoding="utf-8") as fh:
            self.assertTrue(fh.read().startswith("#!/bin/sh"))
        out = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "alex.py"), "--help"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0)
        self.assertIn("alex setup", out.stdout.replace("  setup", "alex setup"))


if __name__ == "__main__":
    unittest.main()
