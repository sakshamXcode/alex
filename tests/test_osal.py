"""troupe.osal: every OS branch, exercised on any host by patching osal.OS, shutil.which and subprocess."""
import base64
import io
import json
import os
import plistlib
import signal
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

from troupe import osal


def which_only(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


class OSPatch(unittest.TestCase):
    """Run a test as another OS with HOME / APPDATA / TROUPE_HOME inside a temp dir."""

    def as_os(self, name):
        patches = [mock.patch.object(osal, "OS", name)]
        if name != "windows" and not hasattr(os, "getuid"):
            patches.append(mock.patch.object(os, "getuid", create=True, return_value=501))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        os.makedirs(self.home)
        env = mock.patch.dict(os.environ, {"HOME": self.home, "APPDATA": os.path.join(self.home, "AppData", "Roaming"),
                                           "TROUPE_HOME": os.path.join(tmp.name, "th")})
        env.start()
        self.addCleanup(env.stop)
        osal._proc_cache.update(t=0.0, list=[])


class DetectTests(unittest.TestCase):
    def test_platform_names(self):
        self.assertEqual(osal._detect("linux"), "linux")
        self.assertEqual(osal._detect("darwin"), "macos")
        self.assertEqual(osal._detect("win32"), "windows")
        self.assertEqual(osal._detect("cygwin"), "windows")
        self.assertIn(osal.OS, ("linux", "macos", "windows"))

    def test_self_cmd_never_needs_a_shebang(self):
        argv = osal.self_cmd("alex", "ears")
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith(os.path.join("bin", "troupe")))
        self.assertEqual(argv[2:], ["alex", "ears"])
        with mock.patch.object(osal, "troupe_launcher", return_value="/nope/bin/troupe"):
            self.assertEqual(osal.self_cmd("face")[1:], ["-m", "troupe", "face"])
        self.assertIn(osal.PACKAGE_ROOT, osal.self_env({})["PYTHONPATH"])

    def test_windowless_python_on_windows(self):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "python.exe")
            for f in (exe, os.path.join(d, "pythonw.exe")):
                open(f, "w").close()
            with mock.patch.object(osal, "OS", "windows"), mock.patch.object(osal.sys, "executable", exe):
                self.assertEqual(osal.python_exe(windowless=True), os.path.join(d, "pythonw.exe"))
                self.assertEqual(osal.python_exe(), exe)
            with mock.patch.object(osal, "OS", "linux"), mock.patch.object(osal.sys, "executable", exe):
                self.assertEqual(osal.python_exe(windowless=True), exe)

    def test_detach_and_window_kwargs(self):
        with mock.patch.object(osal, "OS", "linux"):
            self.assertEqual(osal.detach_kwargs(), {"start_new_session": True})
            self.assertEqual(osal.no_window_kwargs(), {})
        with mock.patch.object(osal, "OS", "windows"):
            self.assertIn("creationflags", osal.detach_kwargs())
            self.assertEqual(osal.no_window_kwargs(), {"creationflags": 0x08000000})

    def test_shell_joins(self):
        with mock.patch.object(osal, "OS", "windows"):
            self.assertEqual(osal.hook_shell_join([r"C:\Program Files\py\python.exe", r"C:\t\bin\troupe", "hook", "x"]),
                             '"C:/Program Files/py/python.exe" "C:/t/bin/troupe" hook x')
            self.assertEqual(osal.shell_join(["a b", "c"]), '"a b" c')
        with mock.patch.object(osal, "OS", "macos"):
            self.assertEqual(osal.hook_shell_join(["/a b/py", "hook"]), "'/a b/py' hook")


class AutostartTests(OSPatch):
    def test_linux_systemd_unit_enabled_user_level_only(self):
        self.as_os("linux")
        calls = []
        run = lambda argv, **kw: calls.append(argv) or mock.Mock(returncode=0, stdout="enabled\n", stderr="")
        with mock.patch.object(osal.shutil, "which", which_only("systemctl")), \
                mock.patch.object(osal.subprocess, "run", side_effect=run):
            path = osal.autostart_install("alex-ears", ["/py", "/r/bin/troupe", "alex", "ears"], "listener")
            self.assertEqual(path, os.path.join(self.home, ".config", "systemd", "user", "alex-ears.service"))
            text = open(path).read()
            self.assertIn("ExecStart=/py /r/bin/troupe alex ears", text)
            self.assertIn("Restart=on-failure", text)
            self.assertIn("WantedBy=default.target", text)
            self.assertTrue(all(c[1] == "--user" for c in calls))            # never system level
            self.assertIn(["/usr/bin/systemctl", "--user", "enable", "alex-ears.service"], calls)
            self.assertTrue(osal.autostart_status("alex-ears"))
            self.assertTrue(osal.autostart_remove("alex-ears"))
        self.assertFalse(os.path.exists(path))
        self.assertTrue(any("disable" in c for c in calls))

    def test_linux_quotes_spaces_in_unit(self):
        self.assertIn('"/my dir/py"', osal.systemd_unit_text(["/my dir/py", "x"]))

    def test_linux_xdg_desktop_without_systemd(self):
        self.as_os("linux")
        with mock.patch.object(osal.shutil, "which", which_only()), \
                mock.patch.object(osal.subprocess, "run", side_effect=AssertionError("no commands")):
            path = osal.autostart_install("troupe-face", ["/py", "/a b/troupe", "face", "serve"], "Face")
            text = open(path).read()
            self.assertTrue(path.endswith(os.path.join(".config", "autostart", "troupe-face.desktop")))
            self.assertIn('Exec=/py "/a b/troupe" face serve', text)
            self.assertIn("X-GNOME-Autostart-enabled=true", text)
            self.assertTrue(osal.autostart_status("troupe-face"))
            self.assertTrue(osal.autostart_remove("troupe-face"))
            self.assertFalse(osal.autostart_status("troupe-face"))
            self.assertFalse(osal.autostart_remove("troupe-face"))

    def test_macos_launch_agent(self):
        self.as_os("macos")
        with mock.patch.object(osal.shutil, "which", which_only()), \
                mock.patch.object(osal.subprocess, "run", side_effect=AssertionError("no launchctl unless asked")):
            path = osal.autostart_install("alex-ears", ["/py", "/r/bin/troupe", "alex", "ears"], "listener")
        self.assertEqual(path, os.path.join(self.home, "Library", "LaunchAgents", "com.troupe.alex-ears.plist"))
        with open(path, "rb") as fh:
            data = plistlib.load(fh)
        self.assertEqual(data["Label"], "com.troupe.alex-ears")
        self.assertEqual(data["ProgramArguments"], ["/py", "/r/bin/troupe", "alex", "ears"])
        self.assertIs(data["RunAtLoad"], True)
        self.assertEqual(data["KeepAlive"], {"SuccessfulExit": False})
        self.assertIn("/opt/homebrew/bin", data["EnvironmentVariables"]["PATH"])
        self.assertTrue(osal.autostart_status("alex-ears"))
        calls = []
        with mock.patch.object(osal.shutil, "which", which_only("launchctl")), \
                mock.patch.object(osal.subprocess, "run", side_effect=lambda a, **k: calls.append(a) or mock.Mock(returncode=0)):
            self.assertTrue(osal.autostart_remove("alex-ears"))
        self.assertEqual(calls[0][:2], ["launchctl", "bootout"])
        self.assertTrue(calls[0][2].startswith("gui/"))           # the user's own GUI domain, never system
        self.assertFalse(osal.autostart_status("alex-ears"))

    def test_windows_startup_folder_vbs(self):
        self.as_os("windows")
        argv = [r"C:\Py\pythonw.exe", r"C:\my troupe\bin\troupe", "alex", "ears"]
        with mock.patch.object(osal.subprocess, "Popen", side_effect=AssertionError("no start unless asked")):
            path = osal.autostart_install("alex-ears", argv, "listener")
        self.assertEqual(path, os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs",
                                            "Startup", "alex-ears.vbs"))
        text = open(path, encoding="utf-8").read()
        self.assertIn('CreateObject("WScript.Shell").Run "C:\\Py\\pythonw.exe ""C:\\my troupe\\bin\\troupe"" alex ears", 0, False',
                      text)
        self.assertTrue(osal.autostart_status("alex-ears"))
        self.assertTrue(osal.autostart_remove("alex-ears"))
        self.assertFalse(osal.autostart_status("alex-ears"))

    def test_bad_names_and_argv(self):
        with self.assertRaises(ValueError):
            osal.autostart_install("../..", ["x"])
        with self.assertRaises(ValueError):
            osal.autostart_install("ok", [])
        self.assertEqual(osal._safe_name("a b/c"), "a-b-c")

    def test_cli_asks_first(self):
        self.as_os("windows")
        out = io.StringIO()
        with mock.patch.object(osal.sys, "stdin", io.StringIO("")):       # not a tty -> no
            self.assertEqual(osal.autostart_cli("alex-ears", ["py", "x"], "listener", ["on"], out=out), 1)
        self.assertFalse(osal.autostart_status("alex-ears"))
        self.assertEqual(osal.autostart_cli("alex-ears", ["py", "x"], "listener", ["on", "--yes"], out=out), 0)
        self.assertTrue(osal.autostart_status("alex-ears"))
        self.assertEqual(osal.autostart_cli("alex-ears", ["py", "x"], "listener", ["off"], out=out), 0)
        self.assertFalse(osal.autostart_status("alex-ears"))
        self.assertEqual(osal.autostart_cli("alex-ears", ["py"], "listener", ["bogus"], out=out), 2)


class AudioTests(OSPatch):
    def test_mic_linux(self):
        self.as_os("linux")
        with mock.patch.object(osal.shutil, "which", which_only("parecord", "arecord")):
            self.assertEqual(osal.mic_capture_cmd(16000, "src"),
                             ["parecord", "--raw", "--format=s16le", "--rate=16000", "--channels=1", "--device=src"])
        with mock.patch.object(osal.shutil, "which", which_only("arecord")):
            self.assertEqual(osal.mic_capture_cmd(16000)[0], "arecord")
        with mock.patch.object(osal.shutil, "which", which_only()):
            self.assertIsNone(osal.mic_capture_cmd(16000))

    def test_mic_macos(self):
        self.as_os("macos")
        with mock.patch.object(osal.shutil, "which", which_only("rec", "ffmpeg")):
            self.assertEqual(osal.mic_capture_cmd(16000)[:2], ["/usr/bin/rec", "-q"])
            cmd = osal.mic_capture_cmd(16000, "1")                     # a chosen device -> ffmpeg avfoundation
            self.assertEqual(cmd[cmd.index("-i") + 1], ":1")
        with mock.patch.object(osal.shutil, "which", which_only("ffmpeg")):
            cmd = osal.mic_capture_cmd(16000)
            self.assertIn("avfoundation", cmd)
            self.assertEqual(cmd[-3:], ["-f", "s16le", "-"])
        with mock.patch.object(osal.shutil, "which", which_only()):
            self.assertIsNone(osal.mic_capture_cmd(16000))

    def test_mic_windows_dshow_device(self):
        self.as_os("windows")
        listing = ('[dshow @ 0] "Integrated Webcam" (video)\n'
                   '[dshow @ 0]   Alternative name "@device_pnp_x"\n'
                   '[dshow @ 0] "Microphone Array (Realtek(R) Audio)" (audio)\n')
        with mock.patch.object(osal.shutil, "which", which_only("ffmpeg")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr=listing)):
            cmd = osal.mic_capture_cmd(16000)
        self.assertEqual(cmd[cmd.index("-i") + 1], "audio=Microphone Array (Realtek(R) Audio)")
        self.assertIn("dshow", cmd)
        legacy = ('[dshow @ 0] DirectShow video devices\n[dshow @ 0]  "Cam"\n'
                  '[dshow @ 0] DirectShow audio devices\n[dshow @ 0]  "Headset Mic"\n')
        with mock.patch.object(osal.shutil, "which", which_only("ffmpeg")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr=legacy)):
            self.assertEqual(osal._dshow_audio_devices(), ["Headset Mic"])
        with mock.patch.object(osal.shutil, "which", which_only("sox")):
            self.assertIn("waveaudio", osal.mic_capture_cmd(16000))
        with mock.patch.object(osal.shutil, "which", which_only()):
            self.assertIsNone(osal.mic_capture_cmd(16000))
        self.assertIn("ffmpeg", osal.mic_capture_hint())

    def test_pcm_players(self):
        self.as_os("linux")
        with mock.patch.object(osal.shutil, "which", which_only("paplay")):
            self.assertEqual(osal.pcm_player_cmd(24000),
                             ["/usr/bin/paplay", "--raw", "--rate=24000", "--channels=1", "--format=s16le"])
        self.as_os("macos")
        with mock.patch.object(osal.shutil, "which", which_only("play", "ffplay")):
            self.assertEqual(osal.pcm_player_cmd(24000)[0], "/usr/bin/play")
        self.as_os("windows")
        with mock.patch.object(osal.shutil, "which", which_only("play", "ffplay")):
            cmd = osal.pcm_player_cmd(22050)
            self.assertEqual(cmd[0], "/usr/bin/ffplay")
            self.assertIn("22050", cmd)
        with mock.patch.object(osal.shutil, "which", which_only()):
            self.assertIsNone(osal.pcm_player_cmd(22050))

    def test_speak_linux_spd_say(self):
        self.as_os("linux")
        with mock.patch.object(osal.shutil, "which", which_only("spd-say")):
            self.assertEqual(osal.speak_cmd("hello", 10, voice_type="male1", pitch=-35),
                             ["spd-say", "-w", "-r", "10", "-t", "male1", "-p", "-35", "--", "hello"])
            self.assertIsNone(osal.speak_cmd("hello", 0, engine="say"))     # not on this OS
            self.assertIsNone(osal.speak_cmd("   "))

    def test_speak_macos_say(self):
        self.as_os("macos")
        with mock.patch.object(osal.shutil, "which", which_only("say")):
            self.assertEqual(osal.speak_cmd("hi"), ["/usr/bin/say", "hi"])
            self.assertEqual(osal.speak_cmd("-x", 50), ["/usr/bin/say", "-r", "270", " -x"])
            self.assertEqual(osal.speech_engines(), ["say"])

    def test_speak_windows_sapi_is_injection_safe(self):
        self.as_os("windows")
        with mock.patch.object(osal.shutil, "which", which_only("powershell")):
            cmd = osal.speak_cmd("it's \"done\"; rm -r C:\\ $(evil)", -100, engine="sapi")
        self.assertEqual(cmd[:4], ["/usr/bin/powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand"])
        script = base64.b64decode(cmd[4]).decode("utf-16-le")
        self.assertIn("System.Speech", script)
        self.assertIn("$s.Rate = -10", script)
        self.assertIn("$s.Speak('it''s \"done\"; rm -r C:\\ $(evil)')", script)     # single-quoted: no expansion
        self.assertEqual(osal._ps_quote("a\u2019b"), "'a''b'")


class StateTests(OSPatch):
    PACTL = ('Source Output #1\n\tapplication.name = "ALEX"\n\tapplication.process.id = "100"\n'
             'Source Output #2\n\tapplication.name = "Google Chrome"\n\tapplication.process.id = "200"\n')

    def test_linux_mic_in_use(self):
        self.as_os("linux")
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=self.PACTL))
        with mock.patch.object(osal.shutil, "which", which_only("pactl")), mock.patch.object(osal.subprocess, "run", run):
            self.assertTrue(osal.mic_in_use_by_other(own_pid=100))
            self.assertFalse(osal.mic_in_use_by_other(own_pid=100, ignore_pids=[200]))
        with mock.patch.object(osal.shutil, "which", which_only()):
            self.assertIsNone(osal.mic_in_use_by_other())

    def test_unknown_off_linux(self):
        self.as_os("macos")
        self.assertIsNone(osal.mic_in_use_by_other())

    def test_screen_locked(self):
        self.as_os("macos")
        locked = '| "IOConsoleUsers" = ({"CGSSessionScreenIsLocked"=Yes,"kCGSSessionOnConsoleKey"=Yes})'
        with mock.patch.object(osal.shutil, "which", which_only("ioreg")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=locked)):
            self.assertTrue(osal.screen_locked())
        with mock.patch.object(osal.shutil, "which", which_only("ioreg")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="nothing")):
            self.assertFalse(osal.screen_locked())
        self.as_os("linux")
        with mock.patch.dict(os.environ, {"XDG_SESSION_ID": "3"}), \
                mock.patch.object(osal.shutil, "which", which_only("loginctl")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="yes\n")):
            self.assertTrue(osal.screen_locked())
        with mock.patch.dict(os.environ, {"XDG_SESSION_ID": ""}):
            self.assertIsNone(osal.screen_locked())


class ProcessTests(OSPatch):
    MAC_PS = ("    1     0     0 root      12000   1:02.50 Mon Dec  1 09:00:00 2026 /sbin/launchd\n"
              "  501     1   501 sam       81920   0:03.10 Tue Dec 23 10:15:30 2026 "
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/Users/" "sam/.troupe/alex/home-profile\n"
              "  777   501   501 sam        2048 1-02:03:04 Tue Dec 23 10:16:00 2026 python3 -m troupe face serve\n")
    MAC_COMM = ("    1 /sbin/launchd\n  501 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n"
                "  777 python3\n")
    WIN_JSON = json.dumps([
        {"pid": 4, "ppid": 0, "name": "System", "cmd": None, "exe": None, "ws": 1048576, "k": 10_000_000, "u": 0,
         "sid": 0, "start": 1766400000000},
        {"pid": 900, "ppid": 600, "name": "python.exe",
         "cmd": '"C:\\Program Files\\Python312\\python.exe" -m troupe face serve --no-open',
         "exe": "C:\\Program Files\\Python312\\python.exe", "ws": 52428800, "k": 5_000_000, "u": 15_000_000,
         "sid": 1, "start": 1766480000500}])

    def test_parse_mac_ps(self):
        procs = {p["pid"]: p for p in osal.parse_ps_mac(self.MAC_PS, self.MAC_COMM)}
        chrome = procs[501]
        self.assertEqual(chrome["name"], "Google Chrome")
        self.assertEqual(chrome["argv"], ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                                          "--user-data-dir=/Users/" "sam/.troupe/alex/home-profile"])
        self.assertEqual((chrome["ppid"], chrome["uid"], chrome["user"], chrome["rss_kb"]), (1, 501, "sam", 81920))
        self.assertAlmostEqual(chrome["cpu_time"], 3.1)
        self.assertEqual(chrome["start"], time.mktime((2026, 12, 23, 10, 15, 30, 0, 0, -1)))
        self.assertEqual(procs[777]["cpu_time"], 86400 + 2 * 3600 + 3 * 60 + 4)
        self.assertEqual(procs[777]["argv"], ["python3", "-m", "troupe", "face", "serve"])

    def test_parse_windows(self):
        procs = {p["pid"]: p for p in osal.parse_win_processes(self.WIN_JSON)}
        py = procs[900]
        self.assertEqual(py["argv"], ["C:\\Program Files\\Python312\\python.exe", "-m", "troupe", "face", "serve",
                                      "--no-open"])
        self.assertEqual((py["uid"], py["rss_kb"], py["cpu_time"], py["start"]), (1, 51200, 2.0, 1766480000.5))
        self.assertEqual(procs[4]["argv"], [])
        one = osal.parse_win_processes(json.dumps(json.loads(self.WIN_JSON)[0]))   # PowerShell's single object
        self.assertEqual([p["pid"] for p in one], [4])
        self.assertEqual(osal.parse_win_processes("not json"), [])

    def test_split_windows_cmdline(self):
        s = osal.split_windows_cmdline
        self.assertEqual(s('a "b c" d'), ["a", "b c", "d"])
        self.assertEqual(s(r'"C:\x y\a.exe" --user-data-dir="C:\p q\home" --x'),
                         [r"C:\x y\a.exe", r"--user-data-dir=C:\p q\home", "--x"])
        self.assertEqual(s(r'a\\\"b "c\\" d'), [r'a\"b', "c\\", "d"])
        self.assertEqual(s('x ""'), ["x", ""])

    def test_procargs2_and_cpu_time(self):
        raw = struct.pack("<i", 2) + b"/bin/py\0\0\0\0py\0-m\0KEY=V\0"
        with mock.patch.object(osal.sys, "byteorder", "little"):
            self.assertEqual(osal.parse_procargs2(raw), ["py", "-m"])
        self.assertEqual(osal.parse_cpu_time("0:01.50"), 1.5)
        self.assertEqual(osal.parse_cpu_time("junk"), 0.0)

    def test_list_processes_dispatch(self):
        self.as_os("macos")
        outs = iter([mock.Mock(returncode=0, stdout=self.MAC_PS), mock.Mock(returncode=0, stdout=self.MAC_COMM)])
        with mock.patch.object(osal.subprocess, "run", side_effect=lambda *a, **k: next(outs)):
            self.assertEqual(sorted(p["pid"] for p in osal.list_processes()), [1, 501, 777])
        self.as_os("windows")
        with mock.patch.object(osal.shutil, "which", which_only("powershell")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=self.WIN_JSON)) as run:
            self.assertEqual(sorted(p["pid"] for p in osal.list_processes()), [4, 900])
            self.assertIn("-EncodedCommand", run.call_args.args[0])
            self.assertEqual(sorted(p["pid"] for p in osal.list_processes(max_age=60)), [4, 900])
            self.assertEqual(run.call_count, 1)                    # cached

    def test_linux_proc_listing(self):
        if osal.OS != "linux":
            self.skipTest("reads a fake /proc tree with POSIX stat")
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "stat"), "w") as fh:
                fh.write("cpu 1 2 3\nbtime 1000\n")
            os.makedirs(os.path.join(root, "42"))
            fields = ["S", "1"] + ["0"] * 9 + ["100", "50"] + ["0"] * 6 + ["200", "0", "10"]
            with open(os.path.join(root, "42", "stat"), "w") as fh:
                fh.write("42 (my app) " + " ".join(fields))
            with open(os.path.join(root, "42", "cmdline"), "wb") as fh:
                fh.write(b"python3\0-m\0troupe\0")
            p = osal._linux_processes(root)[0]
        self.assertEqual((p["pid"], p["ppid"], p["name"], p["argv"]), (42, 1, "my app", ["python3", "-m", "troupe"]))
        clk = os.sysconf("SC_CLK_TCK")
        self.assertAlmostEqual(p["cpu_time"], 150 / clk)
        self.assertAlmostEqual(p["start"], 1000 + 200 / clk)

    def test_signals_windows(self):
        self.as_os("windows")
        self.assertEqual(osal.process_actions(), ("stop", "force_stop"))
        with mock.patch.object(osal.shutil, "which", which_only("taskkill")), \
                mock.patch.object(osal.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as run:
            self.assertEqual(osal.signal_process(55, "stop"), "WM_CLOSE")
            self.assertEqual(run.call_args.args[0], ["/usr/bin/taskkill", "/PID", "55"])       # never /F here
        with mock.patch.object(osal.shutil, "which", which_only("taskkill")), \
                mock.patch.object(osal.subprocess, "run",
                                  return_value=mock.Mock(returncode=128, stdout="", stderr="ERROR: process not found")):
            with self.assertRaises(ProcessLookupError):
                osal.signal_process(55, "stop")
            self.assertFalse(osal.terminate(55))
        with mock.patch.object(osal.os, "kill") as kill:
            self.assertEqual(osal.signal_process(55, "force_stop"), "TerminateProcess")
            kill.assert_called_once()
        with self.assertRaises(ValueError):
            osal.signal_process(55, "pause")

    @unittest.skipUnless(hasattr(signal, "SIGSTOP"), "Windows has no stop and continue signals")
    def test_signals_posix(self):
        self.as_os("macos")
        with mock.patch.object(osal.os, "kill") as kill:
            self.assertEqual(osal.signal_process(9, "stop"), "SIGTERM")
            self.assertTrue(osal.terminate(9, force=True))
        self.assertEqual(kill.call_args.args[1].name, "SIGKILL")
        self.assertEqual(osal.process_actions(), ("pause", "resume", "stop", "force_stop"))


class CallerTests(OSPatch):
    """The refactored callers on macOS / Windows (simulated)."""

    def test_sysmon_on_windows(self):
        from troupe.face import sysmon
        self.as_os("windows")
        rows = [
            {"pid": 4, "ppid": 0, "name": "System", "cmdline": "", "argv": [], "rss_kb": 1, "cpu_time": 1.0,
             "uid": 0, "user": "", "start": 100.0},
            {"pid": 600, "ppid": 4, "name": "explorer.exe", "cmdline": "explorer.exe", "argv": ["explorer.exe"],
             "rss_kb": 1, "cpu_time": 1.0, "uid": 1, "user": "", "start": 200.0},
            {"pid": 700, "ppid": 600, "name": "node.exe", "cmdline": "node.exe server.js",
             "argv": ["C:\\nodejs\\node.exe", os.path.join(self.home, "proj", "server.js")], "rss_kb": 2048,
             "cpu_time": 3.0, "uid": 1, "user": "", "start": 300.0},
            {"pid": 800, "ppid": 4, "name": "svchost.exe", "cmdline": "svchost.exe -k x", "argv": ["svchost.exe"],
             "rss_kb": 1, "cpu_time": 1.0, "uid": 0, "user": "", "start": 50.0},
        ]
        saved = (sysmon.CURRENT_UID, sysmon.FACE_PID, sysmon.HOME_ROOT)

        def restore():
            sysmon.CURRENT_UID, sysmon.FACE_PID, sysmon.HOME_ROOT = saved
        self.addCleanup(restore)
        sysmon.CURRENT_UID, sysmon.FACE_PID, sysmon.HOME_ROOT = 1, 999999, self.home
        sysmon._repo_cache.clear()
        sysmon._prev.update(t=0.0)
        with mock.patch.object(osal, "list_processes", return_value=rows), \
                mock.patch.object(osal, "memory", return_value={"total": 1000, "available": 250}), \
                mock.patch.object(osal, "battery", return_value=None), \
                mock.patch.object(sysmon.time, "sleep"):
            snap = sysmon.snapshot()
            tasks = {t["pid"]: t for g in snap["groups"] for t in g["tasks"]}
            self.assertEqual(tasks[700]["group"], "dev")
            self.assertEqual(tasks[700]["repo"], "proj")
            self.assertEqual(tasks[700]["actions"], ["stop", "force_stop"])
            self.assertTrue(tasks[800]["protected"])
            self.assertTrue(tasks[600]["protected"])
            self.assertEqual(snap["host"]["ram"]["percent"], 75.0)
            self.assertEqual(sysmon.act(800, 50.0, "stop")["reason"], "protected")
            self.assertIn("not available", sysmon.act(700, 300.0, "pause")["reason"])
            with mock.patch.object(osal, "signal_process", return_value="WM_CLOSE") as sig:
                res = sysmon.act(700, 300.0, "stop")
            self.assertTrue(res["ok"], res)
            sig.assert_called_once_with(700, "stop")
            self.assertFalse(sysmon.act(700, 301.0, "stop")["ok"])           # start changed: pid reused
        # Windows reuses pids: a "parent" that started after the child is not its ancestor.
        table = {800: sysmon._from_osal(rows[3]),
                 950: sysmon._from_osal(dict(rows[2], pid=950, ppid=800, start=10.0))}
        with mock.patch.object(osal, "list_processes", return_value=rows):
            self.assertEqual(sysmon._chain(950, table), [])

    def test_voice_auto_and_os_engines(self):
        from troupe.alex import voice
        self.as_os("macos")
        with mock.patch.object(osal.shutil, "which", which_only("say")):
            self.assertEqual(voice._system_cmd({"tts_engine": "auto"}, "hi"), ["/usr/bin/say", "hi"])
            self.assertEqual(voice._system_cmd({"tts_engine": "say"}, "hi"), ["/usr/bin/say", "hi"])
            # a Linux-only choice carried to a Mac still speaks with the Mac voice
            self.assertEqual(voice._system_cmd({"tts_engine": "spd-say"}, "hi"), ["/usr/bin/say", "hi"])
            self.assertIsNone(voice._kitten_cmds({"tts_engine": "auto"}))        # no model assets
            self.assertTrue(voice.available())
        with tempfile.TemporaryDirectory() as root:
            python = os.path.join(root, "python")
            model = os.path.join(root, "kitten")
            os.makedirs(model)
            for f in (python, os.path.join(model, "config.json"), os.path.join(model, "kitten_tts_micro_v0_8.onnx"),
                      os.path.join(model, "voices.npz")):
                open(f, "wb").close()
            cfg = {"tts_engine": "auto", "kitten_python": python, "kitten_model_dir": model}
            with mock.patch.object(osal.shutil, "which", which_only("ffplay")):
                synth, player = voice._kitten_cmds(cfg)
            self.assertEqual(player[0], "/usr/bin/ffplay")
            with mock.patch.object(osal.shutil, "which", which_only()):
                self.assertIsNone(voice._kitten_cmds(cfg))                       # no player -> not usable

    def test_ears_off_linux(self):
        from troupe.alex import ears
        self.as_os("macos")
        with mock.patch.object(osal.shutil, "which", which_only("rec")):
            self.assertEqual(ears.capture_command({})[0], "/usr/bin/rec")
        self.assertFalse(ears.call_active(123))            # unknown on macOS -> do not pause
        with mock.patch.object(osal, "screen_locked", return_value=None):
            self.assertFalse(ears.screen_locked())

    def test_window_off_linux(self):
        from troupe.alex import window
        self.as_os("windows")
        self.assertFalse(window.raise_window(":0"))
        prof = r"C:\Users\sam\.troupe\alex\home-profile"
        rows = [{"pid": 10, "ppid": 1, "name": "chrome.exe", "uid": osal.current_uid(),
                 "cmdline": f'"C:\\Chrome\\chrome.exe" --user-data-dir="{prof}" --app=http://x',
                 "argv": ["C:\\Chrome\\chrome.exe", f"--user-data-dir={prof}", "--app=http://x"]},
                {"pid": 11, "ppid": 10, "name": "chrome.exe", "uid": osal.current_uid(), "cmdline": "",
                 "argv": ["C:\\Chrome\\chrome.exe", "--type=renderer", f"--user-data-dir={prof}"]},
                {"pid": 12, "ppid": 1, "name": "msedge.exe", "uid": osal.current_uid(), "cmdline": "",
                 "argv": ["C:\\Edge\\msedge.exe"]}]
        with mock.patch.object(osal, "list_processes", return_value=rows):
            self.assertEqual(window.home_browser_pids(profile=prof), [10])
        self.assertTrue(window.is_home_browser(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                                                "--user-data-dir=/p"], "/p"))

    def test_launch_off_linux(self):
        from troupe.face import launch
        self.as_os("macos")
        with mock.patch.object(osal, "find_app_browsers", return_value=["/Applications/Brave"]):
            self.assertEqual(launch.browser_command("http://x/", (2, 3)),
                             ["/Applications/Brave", "--app=http://x/", "--window-size=2,3"])
        with mock.patch.object(osal, "find_app_browsers", return_value=[]), \
                mock.patch.object(launch.shutil, "which", which_only("open")):
            self.assertEqual(launch.browser_command("http://x/"), ["/usr/bin/open", "http://x/"])
        self.as_os("windows")
        with mock.patch.object(launch.subprocess, "run", side_effect=AssertionError("no systemctl")):
            self.assertEqual(launch.desktop_environment().get("PATH"), os.environ.get("PATH"))
            self.assertFalse(launch._has_service())
        with mock.patch.object(osal, "find_app_browsers", return_value=[]), \
                mock.patch.object(launch, "ensure_server", return_value=True), \
                mock.patch.object(launch, "read_token", return_value="t"), \
                mock.patch.object(osal, "open_url", return_value=True) as opened:
            self.assertEqual(launch.open_window(), 0)
        opened.assert_called_once()
        self.assertTrue(launch._is_face_server(["C:\\Py\\pythonw.exe", "-m", "troupe", "face", "serve"]))

    def test_install_off_linux(self):
        from troupe import install
        self.as_os("windows")
        files = install.face_files(self.home)
        self.assertEqual(sorted(os.path.relpath(p, self.home) for p in files),
                         sorted([os.path.join(".claude", "commands", "face.md"),
                                 os.path.join(".codex", "skills", "face", "SKILL.md")]))
        self.assertEqual(install.alex_files(self.home), {})
        self.assertTrue(install.hook_command("prompt").endswith("troupe\" hook prompt"))
        self.assertNotIn("PYTHONPATH=", install.hook_command("prompt"))
        self.assertTrue(install.face_hook_command().endswith("hook event"))
        out = io.StringIO()
        self.assertTrue(install.install_alex(home=self.home, out=out))
        self.assertIn("troupe alex autostart on", out.getvalue())
        data = install.merge_claude_hooks({"hooks": {"Stop": [{"hooks": [{"command": "x -m troupe hook stop"}]}]}})
        self.assertEqual(len(data["hooks"]["Stop"]), 1)       # an older-style entry is recognised, not doubled

    def test_terminal_off_linux(self):
        from troupe.face import background
        self.assertEqual(background.terminal_command(["claude", "--resume", "x"], os_name="windows"),
                         ["claude", "--resume", "x"])
        cmd = background.terminal_command(["claude"], which_only("osascript"), cwd="/a b", os_name="macos")
        self.assertEqual(cmd[0], "/usr/bin/osascript")
        self.assertIn("cd '/a b' && claude", cmd[2])
        self.assertIsNone(background.terminal_command(["claude"], which_only(), os_name="macos"))

    def test_brain_pid_off_linux(self):
        from troupe.alex import brain
        self.as_os("macos")
        me = osal.current_uid()
        rows = [{"pid": 5, "uid": me, "ppid": 1, "argv": ["python3", "-m", "troupe", "alex", "brain"]}]
        with mock.patch.object(osal, "list_processes", return_value=rows), \
                mock.patch.object(osal, "process_argv", return_value=rows[0]["argv"]):
            self.assertTrue(brain._is_brain_pid(5))
            self.assertFalse(brain._is_brain_pid(6))
            self.assertFalse(brain._is_brain_pid("x"))


if __name__ == "__main__":
    unittest.main()
