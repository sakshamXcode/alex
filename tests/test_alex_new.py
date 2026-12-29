import datetime
import getpass
import json
import os
import tempfile
import threading
import types
import unittest
from unittest import mock

from tests import on_linux
from troupe import bus
from troupe.alex import ears, providers, spending, tools_mcp
from troupe.face import server
from troupe.face.server import FaceServer


class SpendingTests(unittest.TestCase):
    def test_per_user_tokens_and_unknown_cost(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TROUPE_HOME": tmp, "HOME": tmp}):
            spending.record("claude", {"input_tokens": 12, "output_tokens": 3}, 0.001, user="one")
            spending.record("codex", {"last": {"inputTokens": 5, "outputTokens": 2}}, user="two")
            s = spending.summary(datetime.date.today().isoformat())
            self.assertEqual(s["users"]["one"]["claude"]["total_tokens"], 15)
            self.assertEqual(s["users"]["two"]["codex"]["unpriced_turns"], 1)
            self.assertEqual(s["users"]["one"]["claude"]["reported_cost_usd"], 0.001)

    def test_alex_turn_seen_by_face_counts_once_and_keeps_richer_usage(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TROUPE_HOME": tmp, "HOME": tmp}):
            now = datetime.datetime.now().astimezone()
            later = (now + datetime.timedelta(seconds=2)).isoformat()
            spending.record("claude", {"input_tokens": 12, "output_tokens": 3}, None,
                            user="one", session="alex-session", source="alex", at=now.isoformat())
            spending.record("claude", {"input_tokens": 12, "output_tokens": 3}, 0.001,
                            user="one", session="alex-session", source="face", at=later)
            spending.record("claude", {"input_tokens": 9, "output_tokens": 1}, 0.002,
                            user="one", session="face-only", source="face", at=later)
            s = spending.summary(now.date().isoformat())["users"]["one"]["claude"]
            self.assertEqual(s["turns"], 2)
            self.assertEqual(s["total_tokens"], 25)
            self.assertAlmostEqual(s["reported_cost_usd"], 0.003)

    def test_duplicate_face_row_can_supply_missing_alex_usage(self):
        at = datetime.datetime.now().astimezone().isoformat()
        rows = [
            {"at": at, "provider": "claude", "user": "one", "session": "same", "source": "alex",
             "input_tokens": 0, "total_tokens": 0, "reported_cost_usd": None, "unmetered": True},
            {"at": at, "provider": "claude", "user": "one", "session": "same", "source": "face",
             "input_tokens": 8, "total_tokens": 8, "reported_cost_usd": None, "unmetered": False},
        ]
        merged = spending._one_row_per_turn(rows)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["total_tokens"], 8)

    def test_codex_local_counters_are_daily_deltas_and_unpriced(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TROUPE_HOME": tmp, "HOME": tmp}):
            today = datetime.date.today()
            folder = os.path.join(tmp, ".codex", "sessions", today.strftime("%Y/%m/%d"))
            os.makedirs(folder)
            path = os.path.join(folder, "rollout-test.jsonl")
            before = datetime.datetime.combine(today - datetime.timedelta(days=1), datetime.time(23, 59),
                                               datetime.datetime.now().astimezone().tzinfo).isoformat()
            after = datetime.datetime.combine(today, datetime.time(0, 1),
                                              datetime.datetime.now().astimezone().tzinfo).isoformat()
            def event(at, input_tokens, output_tokens):
                return {"timestamp": at, "type": "event_msg", "payload": {"type": "token_count", "info": {
                    "total_token_usage": {"input_tokens": input_tokens, "cached_input_tokens": input_tokens - 2,
                                          "cache_write_input_tokens": 2, "output_tokens": output_tokens,
                                          "total_tokens": input_tokens + output_tokens}}}}
            with open(path, "w") as fh:
                fh.write(json.dumps(event(before, 100, 10)) + "\n")
                fh.write(json.dumps(event(after, 130, 15)) + "\n")
            s = spending.summary(today.isoformat())
            row = s["users"][getpass.getuser()]["Codex local sessions"]
            self.assertEqual(row["total_tokens"], 35)
            self.assertEqual(row["cached_tokens"], 30)
            self.assertEqual(row["unpriced_turns"], 1)


class ProviderTests(unittest.TestCase):
    def test_auto_prefers_available_subscription_cli(self):
        found = dict.fromkeys(("codex", "claude", "gemini", "openai_api", "anthropic_api", "gemini_api", "compatible_api"), False)
        found.update(codex=True, claude=True, openai_api=True)
        with mock.patch.object(providers, "available", return_value=found):
            self.assertEqual(providers.choose({"provider": "auto"}), "claude")
            self.assertEqual(providers.choose({"provider": "codex"}), "codex")
            found["claude"] = False
            found["gemini"] = True
            self.assertEqual(providers.choose({"provider": "auto"}), "gemini")
            found["gemini"] = False
            self.assertEqual(providers.choose({"provider": "auto"}), "codex")     # codex last, still automatic fallback
            found["codex"] = False
            with self.assertRaisesRegex(RuntimeError, "No subscription CLI"):
                providers.choose({"provider": "auto"})
            self.assertEqual(providers.choose({"provider": "openai_api"}), "openai_api")

    def test_openai_adapter_reads_env_key_and_reports_usage(self):
        events = []
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b''
        data = {"choices": [{"message": {"content": "Hello"}}], "usage": {"prompt_tokens": 2, "completion_tokens": 1}}
        class JsonResp(Resp):
            def read(self): return json.dumps(data).encode()
        chat = providers.ApiChat(types.SimpleNamespace(emit=events.append), "openai_api", {"model": "test-model"}, "You are ALEX")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-secret"}), \
             mock.patch.object(providers.urllib.request, "urlopen", return_value=JsonResp()) as open_url:
            chat.start("/tmp")
            answer, _ = chat._request("Hi")
        self.assertEqual(answer, "Hello")
        req = open_url.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer test-secret")
        self.assertNotIn("test-secret", json.dumps(chat.history))


class WorkerRoutingTests(unittest.TestCase):
    def test_alex_never_dispatches_to_codex_or_broadcasts(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TROUPE_HOME": tmp}):
            bus.register("OGAT-3", kind="codex")
            with mock.patch.object(bus, "send", return_value={"id": 1, "to": "Claude_Scout"}) as send:
                self.assertFalse(tools_mcp._agents_start({"task": "Ask Codex to research"})["ok"])
                self.assertFalse(tools_mcp._agents_message({"to": "OGAT-3", "text": "new task"})["ok"])
                self.assertFalse(tools_mcp._bus_send({"to": "Codex_Engineer", "body": "new task"})["ok"])
                self.assertFalse(tools_mcp._bus_send({"to": "*", "body": "new task"})["ok"])
                send.assert_not_called()
                self.assertTrue(tools_mcp._agents_message({"to": "Claude_Scout", "text": "new task"})["id"])
                send.assert_called_once_with("alex", "Claude_Scout", "new task", None)


class HomeLaunchTests(unittest.TestCase):
    def test_voice_home_uses_live_display_before_widget_pass(self):
        from troupe.alex import cli
        from troupe.face import launch
        calls = []
        def browser(url):
            return ["/usr/bin/google-chrome", "--app=" + url]
        def opened(*args, **kwargs):
            calls.append("browser")
            return mock.Mock()
        def briefing(*args, **kwargs):
            calls.append("briefing")
            return {"ok": True}
        with mock.patch.object(launch, "ensure_server", return_value=True), \
             mock.patch.object(cli, "_home_window_open", return_value=False), \
             mock.patch.object(launch, "read_token", return_value="private"), \
             mock.patch.object(launch, "browser_command", side_effect=browser), \
             mock.patch.object(launch, "desktop_environment", return_value={
                 "DISPLAY": ":1", "XAUTHORITY": "/run/user/1001/gdm/Xauthority"}), \
             mock.patch.object(cli.subprocess, "Popen", side_effect=opened) as popen, \
             mock.patch.object(tools_mcp, "face_post", side_effect=briefing) as post:
            cli._last_launch[0] = 0.0
            with mock.patch.object(cli.window, "home_browser_pids", return_value=[]), \
                 mock.patch.object(cli.shutil, "which", return_value=None):
                self.assertEqual(cli.home(), 0)
        self.assertEqual(calls, ["browser", "briefing"])
        self.assertEqual(popen.call_args.kwargs["env"]["DISPLAY"], ":1")
        self.assertEqual(post.call_args.args[0], "/api/alex/open")

    def test_no_desktop_does_not_refresh_widgets(self):
        on_linux(self)
        from troupe.alex import cli
        from troupe.face import launch
        with mock.patch.object(launch, "ensure_server", return_value=True), \
             mock.patch.object(cli, "_home_window_open", return_value=False), \
             mock.patch.object(launch, "read_token", return_value="private"), \
             mock.patch.object(launch, "browser_command", return_value=["chrome", "--app=url"]), \
             mock.patch.object(launch, "desktop_environment", return_value={}), \
             mock.patch.object(cli.window, "home_browser_pids", return_value=[]), \
             mock.patch.object(cli.subprocess, "Popen") as popen, \
             mock.patch.object(tools_mcp, "face_post") as post:
            cli._last_launch[0] = 0.0
            self.assertEqual(cli.home(), 1)
        popen.assert_not_called()
        post.assert_not_called()


class WakeTests(unittest.TestCase):
    def setUp(self):
        # Live ALEX speech on this machine must not make the wake tests flaky.
        patcher = mock.patch.object(ears.voice, "playback_active", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_vosk_transcribes_raw_pcm_without_a_temp_audio_file(self):
        class Recognizer:
            def __init__(self, model, rate):
                self.model, self.rate = model, rate
            def AcceptWaveform(self, pcm):
                self.pcm = pcm
            def FinalResult(self):
                return '{"text":"good morning alex wake up"}'
        fake = types.SimpleNamespace(Model=lambda path: path, KaldiRecognizer=Recognizer,
                                     SetLogLevel=lambda level: None)
        with mock.patch.dict("sys.modules", {"vosk": fake}), mock.patch.object(ears.paths, "alex_dir", return_value="/tmp"):
            ears._vosk_models.clear()
            self.assertEqual(ears.transcribe(b"\0\0" * 320, {"stt_engine": "vosk", "vosk_model": "/tmp/model"}),
                             "good morning alex wake up")

    def test_alex_alone_long_phrase_or_three_claps(self):
        said, woke = [], []
        e = ears.Ears(poster=lambda *a, **k: None, say=said.append,
                      transcriber=lambda pcm, cfg: pcm.decode(), wake=lambda: woke.append(1),
                      awake=lambda: True)   # a bare "Alex" while awake takes attention
        cfg = {"wake_phrases": ["good morning alex wake up"]}
        e._handle(b"Good Morning Alex, wake up", "speech", cfg)
        self.assertEqual(len(woke), 1)
        self.assertEqual(said, [])
        e.awake_until = 0
        e._handle(b"Alex", "speech", cfg)
        self.assertEqual(len(woke), 2)
        e.pending_clap_until = ears.time.time() + 8
        e._handle(b"Alex", "clap", cfg)
        self.assertEqual(len(woke), 3)

    def test_server_open_command_deduplicates_worker_pass(self):
        done, calls, events, others = threading.Event(), [], [], set(threading.enumerate())
        fake = types.SimpleNamespace(_open_runs=set(), hub=types.SimpleNamespace(sessions=lambda: []))
        def event(kind, data, summary=""):
            events.append((kind, data))
            if kind == "widget_update" and data.get("widget") == "briefing": done.set()
        fake.alex_event = event
        fake.speak = lambda *a, **k: True
        def run_once(self, run_id):
            calls.append(run_id)
            self.post("weather", {"place": "Test", "now": {"temp": 20, "text": "clear"}})
            return ["weather"]
        with mock.patch("troupe.alex.workers.scheduler.Scheduler.run_once", run_once), \
             mock.patch("troupe.alex.settings.load", return_value={"name": "Mr. Smith"}), \
             mock.patch("troupe.alex.voice.speak"):
            self.assertTrue(FaceServer.open_up(fake, "same"))
            self.assertFalse(FaceServer.open_up(fake, "same"))
            self.assertTrue(done.wait(2))
            for t in set(threading.enumerate()) - others:   # still at work, it would write into the next test's folder
                t.join(10)
        self.assertEqual(calls, ["same"])
        self.assertTrue(any(k == "widget_update" and d.get("widget") == "briefing" for k, d in events))

    def test_voice_city_change_preserves_other_settings_and_refreshes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TROUPE_HOME": tmp}):
            from troupe.alex import settings
            os.makedirs(os.path.join(tmp, "alex"))
            settings.save({"city": "Lisbon", "weather_enabled": True, "news_enabled": True})
            refreshed, sent = [], []
            h = types.SimpleNamespace(_body=lambda: {"text": "Alex, change city to Pune."},
                                      _send=lambda code, data: sent.append((code, data)),
                                      face=types.SimpleNamespace(refresh_widget=lambda name: refreshed.append(name) or True))
            server.r_alex_say(h)
            self.assertEqual(settings.load()["city"], "Pune")
            self.assertTrue(settings.load()["news_enabled"])
            self.assertEqual(refreshed, ["weather"])
            self.assertEqual(sent[0][1]["kind"], "city")


class PlainCommandWhileAwakeTests(unittest.TestCase):
    def test_plain_command_is_taken_while_awake(self):
        said = []
        e = ears.Ears(poster=lambda *a, **k: None, say=said.append,
                      transcriber=lambda pcm, cfg: pcm.decode(), wake=lambda: None,
                      awake=lambda: True)
        e.awake_until = 0            # the local 30 s window has passed
        with mock.patch.object(ears.voice, "playback_active", return_value=False):
            e._handle(b"refresh the news", "speech", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(said, ["refresh the news"])   # once awake, ALEX listens to everything

    def test_plain_command_ignored_when_asleep(self):
        said = []
        e = ears.Ears(poster=lambda *a, **k: None, say=said.append,
                      transcriber=lambda pcm, cfg: pcm.decode(), wake=lambda: None,
                      awake=lambda: False)
        e.awake_until = 0
        with mock.patch.object(ears.voice, "playback_active", return_value=False):
            e._handle(b"refresh the news", "speech", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(said, [])


class HomeWindowTests(unittest.TestCase):
    def test_chrome_joined_cmdline_is_split_and_matched(self):
        on_linux(self)
        from troupe.alex import window
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "42"))
            prof = "/x/home-profile"
            with open(os.path.join(root, "42", "cmdline"), "wb") as fh:
                fh.write(("/opt/google/chrome/chrome --user-data-dir=" + prof + " --app=http://127.0.0.1:7377/home\0").encode())
            os.makedirs(os.path.join(root, "43"))
            with open(os.path.join(root, "43", "cmdline"), "wb") as fh:
                fh.write(("/opt/google/chrome/chrome\0--type=renderer\0--user-data-dir=" + prof + "\0").encode())
            self.assertEqual(window.home_browser_pids(root, prof), [42])

    def test_running_live_home_is_raised_not_reopened(self):
        from troupe.alex import cli
        cli._last_launch[0] = 0.0
        with mock.patch.object(cli.window, "home_browser_pids", return_value=[42]), \
             mock.patch.object(cli, "_home_window_open", return_value=True), \
             mock.patch.object(cli, "_raise_window", return_value=True) as raised, \
             mock.patch.object(cli, "_open") as opened, \
             mock.patch.object(tools_mcp, "face_post", return_value={"ok": True}):
            self.assertEqual(cli.home(), 0)
        raised.assert_called_once()
        opened.assert_not_called()

    def test_running_browser_is_never_restarted(self):
        from troupe.alex import cli
        cli._last_launch[0] = 0.0
        with mock.patch.object(cli.window, "home_browser_pids", return_value=[42]), \
             mock.patch.object(cli, "_home_window_open", return_value=False), \
             mock.patch.object(cli, "_raise_window", return_value=True), \
             mock.patch.object(cli.window, "close_home_browser") as closed, \
             mock.patch.object(cli, "_open", return_value=0) as opened, \
             mock.patch.object(tools_mcp, "face_post", return_value={"ok": True}):
            self.assertEqual(cli.home(), 0)
        closed.assert_not_called()
        opened.assert_not_called()

    def test_nothing_running_opens_once(self):
        from troupe.alex import cli
        cli._last_launch[0] = 0.0
        with mock.patch.object(cli.window, "home_browser_pids", return_value=[]), \
             mock.patch.object(cli, "_home_window_open", return_value=False), \
             mock.patch.object(cli, "_raise_window", return_value=False), \
             mock.patch.object(cli, "_open", return_value=0) as opened, \
             mock.patch.object(tools_mcp, "face_post", return_value={"ok": True}):
            self.assertEqual(cli.home(), 0)
            self.assertEqual(cli.home(), 0)
        opened.assert_called_once()


_ORIG_HOME_IS_OPEN = None


def _no_live_home():
    # Unit tests must not see the user's live Home window (browser-speech route).
    global _ORIG_HOME_IS_OPEN
    from troupe.alex import ears as _ears
    _ORIG_HOME_IS_OPEN = _ears.home_is_open
    _ears.home_is_open = lambda: False


def _restore_live_home():
    from troupe.alex import ears as _ears
    _ears.home_is_open = _ORIG_HOME_IS_OPEN


def setUpModule():
    _no_live_home()


def tearDownModule():
    _restore_live_home()
