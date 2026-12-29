"""ALEX conversation: one briefing per wake-up session, one Home window, barge-in, local voice skills."""
import io
import os
import random
import shutil
import struct
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from troupe.alex import ears, intents, voice
from troupe.face import server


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
    # These tests have no Home window; HomeCloseTests below checks the real gate.
    server.FaceServer.SPEAK_NEEDS_HOME = False


def tearDownModule():
    _restore_live_home()
    server.FaceServer.SPEAK_NEEDS_HOME = True

F = ears.FRAME_SAMPLES


def frame(amp, rnd, tone=False):
    if tone:
        return struct.pack(f"<{F}h", *[int(amp * (1 if i % 40 < 20 else -1) * (0.6 + 0.4 * rnd.random())) for i in range(F)])
    return struct.pack(f"<{F}h", *[int(rnd.gauss(0, amp)) for _ in range(F)])


NEWS = [{"id": f"hn:{i}", "title": f"Story {i}", "url": f"https://example.test/{i}", "source": "hn"} for i in range(1, 8)]


class FaceCase(unittest.TestCase):
    """A real FaceServer object (not started) in a private TROUPE_HOME; speech is captured, never played."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)     # a background thread may still be writing: never fail on it
        env = mock.patch.dict(os.environ, {"HOME": os.path.join(self.tmp, "home"), "TROUPE_HOME": os.path.join(self.tmp, "troupe"),
                                           "CODEX_HOME": os.path.join(self.tmp, "home", ".codex")})
        env.start()
        self.addCleanup(env.stop)
        os.makedirs(os.path.join(self.tmp, "home"))
        from troupe.alex import settings
        self.settings = settings
        from troupe.alex import settings as _alex_settings     # these tests run as if `alex setup` said yes to all
        grant = mock.patch.dict(_alex_settings.DEFAULTS, {k: True for k in _alex_settings.CONSENTS.values()})
        grant.start()
        self.addCleanup(grant.stop)
        os.makedirs(os.path.join(self.tmp, "troupe", "alex"), exist_ok=True)
        settings.save({"news_enabled": True, "weather_enabled": True, "brain_enabled": False})
        self.spoken, self.stopped = [], []
        self.spoke = threading.Event()
        quiet = mock.patch.object(voice, "playback_active", return_value=False)   # never a leftover marker
        quiet.start()
        self.addCleanup(quiet.stop)
        for name, fn in (("speak", self._speak), ("stop", lambda: self.stopped.append(1))):
            p = mock.patch.object(voice, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.face = server.FaceServer(port=0, watch=False, background=False, backfill=False)
        self.addCleanup(self.face.httpd.server_close)
        self.events = []
        orig = self.face.alex_event

        def record(kind, data, summary="", persist=True):
            self.events.append((kind, data))
            return orig(kind, data, summary, persist)
        self.face.alex_event = record

    def _speak(self, text):
        self.spoken.append(text)
        self.spoke.set()
        return True

    def say(self, text, **extra):
        sent = []
        h = types.SimpleNamespace(_body=lambda: dict(extra, text=text), face=self.face,
                                  _send=lambda code, data: sent.append((code, data)))
        server.r_alex_say(h)
        return sent[0][1]

    def kinds(self, kind):
        return [d for k, d in self.events if k == kind]


class SessionTests(FaceCase):
    def test_first_wake_briefs_second_only_focuses(self):
        with mock.patch.object(server.FaceServer, "open_up", return_value=True) as open_up:
            self.assertEqual(self.say("alex")["kind"], "asleep")     # a bare name does not wake
            first = self.say("alex, wake up")
            second = self.say("Alex.")
        self.assertEqual(first["kind"], "opened")
        self.assertEqual(second["kind"], "focused")
        self.assertEqual(open_up.call_count, 1)
        self.assertIn({"action": "focus", "target": "alex", "args": {}}, self.kinds("ui_command"))
        self.assertEqual(self.kinds("alex_state")[-1]["state"], "listening")

    def test_open_route_uses_the_same_session(self):
        sent = []
        h = types.SimpleNamespace(_body=lambda: {"run_id": "r1"}, face=self.face, _send=lambda c, d: sent.append(d))
        with mock.patch.object(server.FaceServer, "open_up", return_value=True) as open_up:
            server.r_alex_open(h)
            server.r_alex_open(h)
        self.assertEqual(open_up.call_count, 1)
        self.assertEqual((sent[0]["started"], sent[1]["started"], sent[1]["focused"]), (True, False, True))

    def test_sleep_idle_and_new_day_reset_the_session(self):
        with mock.patch.object(server.FaceServer, "open_up", return_value=True) as open_up:
            self.say("good morning alex, wake up")
            self.assertEqual(self.say("alex sleep")["skill"], "sleep")
            self.assertFalse(self.face.session_awake())
            self.assertEqual(self.say("alex")["kind"], "asleep")
            self.say("alex wake up")                             # after sleep: a new briefing
            self.face.alex_session["last"] = time.time() - server.ALEX_IDLE_S - 1
            self.say("alex wake up")                             # two quiet minutes: a new briefing
            self.face.alex_session["day"] = "1999-01-01"
            self.say("alex wake up")                             # a new day: a new briefing
            self.say("alex")                                     # same session: focus only
        self.assertEqual(open_up.call_count, 4)


class SingleWindowTests(FaceCase):
    def test_home_clients_and_staleness(self):
        self.assertFalse(self.face.home_open()["open"])
        self.face.home_seen("abc123")
        self.assertTrue(self.face.home_open()["open"])
        self.face.home_clients["abc123"] = time.time() - server.HOME_STALE_S - 1
        self.assertFalse(self.face.home_open()["open"])
        self.face.home_seen("abc123")
        h = types.SimpleNamespace(query={"cid": ["abc123"]}, face=self.face, _send=lambda c, d: None)
        server.r_alex_home_bye(h)
        self.assertFalse(self.face.home_open()["open"])

    def test_cli_focuses_an_open_home_instead_of_launching(self):
        from troupe.alex import cli, tools_mcp
        from troupe.face import launch
        with mock.patch.object(cli, "_home_window_open", return_value=True), \
             mock.patch.object(cli.window, "home_browser_pids", return_value=[]), \
             mock.patch.object(cli, "_raise_window") as raise_window, \
             mock.patch.object(cli.subprocess, "Popen") as popen, \
             mock.patch.object(launch, "ensure_server", return_value=True), \
             mock.patch.object(tools_mcp, "face_post", return_value={"ok": True}) as post:
            self.assertEqual(cli.home(), 0)
        popen.assert_not_called()
        raise_window.assert_called_once()
        self.assertEqual(post.call_args.args[0], "/api/alex/open")

    def test_cli_launches_when_no_home_and_returns_failure_code(self):
        from troupe.alex import cli, tools_mcp
        with mock.patch.object(cli, "_home_window_open", return_value=False), \
             mock.patch.object(cli, "_open", return_value=1) as opener, \
             mock.patch.object(tools_mcp, "face_post") as post:
            self.assertEqual(cli.home(), 1)                       # a failed launch is reported, no briefing
        opener.assert_called_once()
        post.assert_not_called()

    def test_raise_window_only_uses_installed_tools(self):
        from troupe.alex import cli
        from troupe.face import launch
        with mock.patch.object(launch, "desktop_environment", return_value={"DISPLAY": ":1"}), \
             mock.patch.object(cli.shutil, "which", return_value=None), \
             mock.patch.object(cli.subprocess, "run") as run:
            with mock.patch.object(cli.window, "raise_window", return_value=False):
                self.assertFalse(cli._raise_window())
        run.assert_not_called()


class FakeStop:
    """Vosk stand-in: 'hears' the stop phrase after `after` frames."""

    def __init__(self, text="alex wait", after=20):
        self.text, self.after, self.n = text, after, 0

    def AcceptWaveform(self, pcm):
        self.n += 1
        return self.n == self.after

    def Result(self):
        return '{"text": "%s"}' % self.text

    def PartialResult(self):
        return '{"partial": ""}'

    def Reset(self):
        self.n = 0


class BargeInTests(unittest.TestCase):
    def run_loop(self, frames, recognizer):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "audio.raw")
        with open(path, "wb") as fh:
            fh.write(b"".join(frames))
        events, said = [], []
        with mock.patch.object(ears, "_settings", return_value={"stt_engine": "vosk"}), \
             mock.patch.object(ears, "make_wake_recognizer", return_value=None), \
             mock.patch.object(ears, "make_stop_recognizer", return_value=recognizer), \
             mock.patch.object(voice, "playback_active", return_value=True), \
             mock.patch.object(voice, "stop") as stop:
            e = ears.Ears(cmd=["cat", path], poster=lambda k, **f: events.append((k, f)), say=said.append,
                          awake=lambda: False)
            self.assertTrue(e.start())
            for _ in range(100):
                if e._thread is None or not e._thread.is_alive():
                    break
                time.sleep(0.02)
            e.stop()
        return e, events, said, stop

    def test_alex_wait_during_speech_stops_and_listens(self):
        rnd = random.Random(3)
        frames = [frame(900, rnd, tone=True) for _ in range(40)]
        e, events, said, stop = self.run_loop(frames, FakeStop("alex wait"))
        self.assertEqual(said, ["alex wait"])
        stop.assert_called()
        self.assertIn(("alex_state", {"state": "listening", "text": ""}), events)
        self.assertGreater(e.awake_until, time.time())        # the next command is taken without a wake word

    def test_quiet_echo_cannot_stop_alex(self):
        rnd = random.Random(4)
        frames = [frame(8, rnd) for _ in range(40)]
        e, events, said, stop = self.run_loop(frames, FakeStop("stop"))
        self.assertEqual(said, [])
        stop.assert_not_called()

    def test_other_words_do_not_stop(self):
        rnd = random.Random(5)
        frames = [frame(900, rnd, tone=True) for _ in range(40)]
        _, _, said, _ = self.run_loop(frames, FakeStop("hello"))
        self.assertEqual(said, [])

    def test_server_stop_word_stops_speech(self):
        case = FaceCase("setUp")
        case.setUp()
        try:
            res = case.say("alex wait")
            self.assertEqual((res["kind"], res["skill"]), ("skill", "stop"))
            self.assertEqual(case.stopped, [1])
            self.assertEqual(case.kinds("alex_state")[-1]["state"], "listening")
        finally:
            case.doCleanups()


class NewsSkillTests(FaceCase):
    def fake_page(self, html):
        resp = io.BytesIO(html.encode())
        resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        resp.__enter__ = lambda *a: resp
        cm = mock.MagicMock()
        cm.__enter__.return_value = resp
        return cm

    def test_news_narrates_top_five_from_cache(self):
        self.face.widgets["news"] = {"items": NEWS}
        with mock.patch("troupe.alex.workers.news.run_once") as fetch:
            self.face.narrate_news()
        fetch.assert_not_called()
        self.assertIn("One: Story 1.", self.spoken[-1])
        self.assertIn("Five: Story 5.", self.spoken[-1])
        self.assertNotIn("Story 6", self.spoken[-1])
        card = self.kinds("narration")[-1]
        self.assertEqual((card["widget"], card["index"]), ("news", 0))

    def test_empty_cache_fetches_first_and_refresh_forces(self):
        with mock.patch("troupe.alex.workers.news.run_once", return_value={"items": NEWS[:2]}) as fetch:
            self.face.narrate_news()
            self.assertEqual(fetch.call_count, 1)
            self.face.narrate_news()                          # cached now
            self.assertEqual(fetch.call_count, 1)
            self.face.narrate_news(refresh=True)
            self.assertEqual(fetch.call_count, 2)
            self.assertTrue(fetch.call_args.args[0].get("_force"))
        self.assertTrue(self.spoken[-1].startswith("Fresh dev news."))

    def test_detail_reads_the_page_locally_without_brain(self):
        self.face.widgets["news"] = {"items": NEWS}
        html = "<html><head><title>x</title><script>var a=1;</script></head><body><p>First sentence here.</p>" \
               "<p>Second &amp; last.</p></body></html>"
        with mock.patch("urllib.request.urlopen", return_value=self.fake_page(html)) as get:
            self.face.narrate_story(1)
        self.assertEqual(get.call_args.kwargs.get("timeout"), server.PAGE_TIMEOUT)
        self.assertEqual(self.spoken[-1], "Number 2: Story 2. First sentence here. Second & last.")
        self.assertEqual(self.kinds("narration")[-1]["index"], 1)

    def test_detail_with_brain_asks_for_summary_and_falls_back(self):
        self.settings.save({"news_enabled": True, "brain_enabled": True})
        self.face.widgets["news"] = {"items": NEWS}
        from troupe.alex import brain
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")), \
             mock.patch.object(brain, "forward", return_value=True) as forward:
            self.face.narrate_story(0)
        self.assertIn("five sentence summary", self.spoken[-1])
        self.assertIn("Story 1", forward.call_args.args[0])
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")), \
             mock.patch.object(brain, "forward", return_value=False):
            self.face.narrate_story(0)
        self.assertIn("couldn't open the page", self.spoken[-1])   # brain down: still narrated

    def test_follow_up_refresh_and_detail_in_one_line(self):
        self.face.widgets["news"] = {"items": NEWS}
        fresh = [dict(NEWS[3], title="Fresh top story")]
        with mock.patch("troupe.alex.workers.news.run_once", return_value={"items": fresh}) as fetch, \
             mock.patch.object(server, "page_text", return_value="Body text."):
            res = self.say("no, refresh the news and narrate me the top one in detail")
            self.assertEqual((res["kind"], res["skill"]), ("skill", "news_detail"))
            self.assertTrue(self.spoke.wait(3))
        fetch.assert_called_once()
        self.assertEqual(self.spoken[-1], "Number 1: Fresh top story. Body text.")

    def test_weather_narrates_now_and_next_hours(self):
        self.face.widgets["weather"] = {"place": "Pune", "now": {"temp": 27, "text": "clear"},
                                        "next": [{"time": "2999-01-01T10:00", "temp": 28, "text": "sunny"}]}
        self.face.narrate_weather()
        self.assertEqual(self.spoken[-1], "In Pune it's 27 degrees and clear. Next hours: 10:00, 28 degrees, sunny.")


class FallbackTests(FaceCase):
    def test_unknown_with_brain_off_is_spoken_not_dropped(self):
        res = self.say("tell me a joke")
        self.assertEqual(res["kind"], "unknown")
        self.assertEqual(res["text"], server.FALLBACK_LINE)
        self.assertEqual(self.spoken, [server.FALLBACK_LINE])
        self.assertEqual(self.kinds("narration")[-1]["text"], server.FALLBACK_LINE)

    def test_brain_on_but_unavailable_still_answers(self):
        self.settings.save({"brain_enabled": True})
        from troupe.alex import brain
        with mock.patch.object(brain, "forward", return_value=False):
            res = self.say("tell me a joke")
        self.assertFalse(res["forwarded"])
        self.assertEqual(self.spoken[0], "On it.")           # acknowledged at once, then the reason out loud
        self.assertIn("couldn't pass that to my brain", self.spoken[-1])

    def test_ui_command_says_done_and_news_open_reads_headlines(self):
        res = self.say("close news")
        self.assertEqual(res["kind"], "ui")
        self.assertEqual(self.spoken, ["Done. Closed news."])
        self.assertEqual(self.say("what time is it")["kind"], "ui")
        self.assertRegex(self.spoken[-1], r"^It's \d\d:\d\d\.$")
        with mock.patch.object(self.face, "narrate_news", return_value="x") as news:
            res = self.say("show me news")
            for _ in range(50):
                if news.called:
                    break
                time.sleep(0.02)
        self.assertTrue(news.called)
        self.assertEqual(self.kinds("ui_command")[-1]["action"], "open")

    def test_new_local_skills(self):
        for text in ("how hot is it", "read the temperature", "what's it like outside"):
            got = intents.route(text, brain_enabled=True)
            self.assertEqual((got["kind"], got["skill"]), ("skill", "weather"), text)
        self.assertEqual(intents.route("what's the date", brain_enabled=True)["skill"], "date")
        self.assertEqual(intents.route("agents status", brain_enabled=True)["skill"], "agents")
        self.assertEqual(intents.route("what are you doing", brain_enabled=True)["skill"], "doing")
        self.assertIn("agent", self.face.agents_line())
        self.assertIn("brain", self.face.doing_line())

    def test_brain_reply_is_shown_and_spoken(self):
        h = types.SimpleNamespace(_body=lambda: {"source": "alex", "kind": "transcript", "data": {
            "who": "alex", "final": True, "text": "Four."}}, face=self.face, _send=lambda c, d: None)
        server.r_alex_event(h)
        for _ in range(50):
            if self.spoken:
                break
            time.sleep(0.02)
        self.assertEqual(self.spoken, ["Four."])
        self.assertEqual(self.kinds("narration")[-1]["text"], "Four.")


class ConfidenceTests(FaceCase):
    def conf(self, text):
        return intents.route(text, brain_enabled=True)

    def test_scores(self):
        self.assertEqual(self.conf("refresh the news")["confidence"], 1.0)
        self.assertEqual(self.conf("news")["confidence"], 1.0)
        self.assertEqual(self.conf("open news")["confidence"], 1.0)
        self.assertGreaterEqual(self.conf("read the temper ture")["confidence"], 0.8)
        noose = self.conf("refresh the noose")
        self.assertTrue(0.5 <= noose["confidence"] < 0.8, noose)
        self.assertEqual(noose["action_label"], "refresh the news and read it to you")
        self.assertLess(self.conf("tell me a joke")["confidence"], 0.5)

    def test_high_confidence_misheard_acts(self):
        with mock.patch.object(self.face, "narrate_weather", return_value="x") as weather:
            res = self.say("read the temperture")
            for _ in range(50):
                if weather.called:
                    break
                time.sleep(0.02)
        self.assertEqual(res["kind"], "skill")
        self.assertTrue(weather.called)

    def test_middle_band_asks_then_yes_acts(self):
        with mock.patch.object(self.face, "narrate_news", return_value="x") as news:
            res = self.say("refresh the noose")
            self.assertEqual(res["kind"], "confirm")
            self.assertEqual(self.spoken[-1], "I think you want me to refresh the news and read it to you. Say yes and I'll do it.")
            self.assertFalse(news.called)
            self.say("yes")
            for _ in range(50):
                if news.called:
                    break
                time.sleep(0.02)
        news.assert_called_once_with(True)            # refresh=True: refreshes, then reads
        self.assertEqual(self.say("yes")["kind"], "none_pending")

    def test_no_cancels(self):
        self.say("refresh the noose")
        res = self.say("never mind")
        self.assertEqual((res["kind"], self.spoken[-1]), ("cancelled", "Okay, cancelled."))
        self.assertEqual(self.say("yes")["text"], "Nothing pending.")

    def test_expiry(self):
        self.say("refresh the noose")
        self.face.pending_confirm["expires"] = time.time() - 1
        res = self.say("yes")
        self.assertEqual((res["kind"], self.spoken[-1]), ("none_pending", "Nothing pending."))

    def test_low_confidence_noise_and_requests(self):
        self.settings.save({"brain_enabled": True})
        res = self.say("hmm banana")
        self.assertEqual(res["kind"], "unclear")
        self.assertEqual(self.spoken[-1], "Sorry, I didn't catch that. Try 'Alex, refresh the news'.")
        from troupe.alex import brain
        with mock.patch.object(brain, "forward", return_value=True):
            res = self.say("please summarise my open pull requests")
        self.assertEqual((res["kind"], self.spoken[-1]), ("brain", "On it."))

    def test_yes_cannot_release_tap_items(self):
        self.face.pending_confirm = {"res": {"kind": "ui", "command": {"action": "stop", "target": "x", "args": {}, "requires_tap": True},
                                             "confidence": 0.6}, "text": "x", "expires": time.time() + 20}
        res = self.say("yes")
        self.assertEqual(res["kind"], "needs_tap")
        self.assertEqual(self.kinds("ui_command"), [])
        # a voice yes never reaches the brain's big-work approval either
        sent = []
        from troupe import bus
        with mock.patch.object(bus, "send", lambda *a: sent.append(a)):
            self.say("yes")
        self.assertEqual(sent, [])

    def test_ears_lets_replies_through(self):
        for word in ("yes", "no", "cancel", "okay", "never mind", "refresh the noose"):
            self.assertTrue(ears.intentional_voice_command(word), word)
        self.assertFalse(ears.intentional_voice_command("hmm"))


class FrontDeskTests(FaceCase):
    def wait(self, cond):
        for _ in range(100):
            if cond():
                return True
            time.sleep(0.02)
        return False

    def test_heard_event_comes_first_and_brain_gets_reply_id(self):
        self.settings.save({"brain_enabled": True})
        from troupe.alex import brain
        with mock.patch.object(brain, "forward", return_value=True) as fwd:
            self.say("please summarise my open pull requests")
        stages = [d["stage"] for d in self.kinds("reply")]
        self.assertEqual(stages[:2], ["heard", "thinking"])
        self.assertEqual(self.kinds("reply")[0]["text"], "please summarise my open pull requests")
        self.assertEqual(fwd.call_args.kwargs["reply_id"], self.kinds("reply")[0]["id"])
        self.assertTrue(fwd.call_args.kwargs["t0"])

    def test_local_skill_ends_with_reply_done(self):
        self.say("close news")
        self.assertEqual([d["stage"] for d in self.kinds("reply")], ["heard", "done"])

    def test_hub_streams_text_then_done(self):
        from troupe.alex import brain
        posts = []
        hub = brain.Hub(brain.TokenMeter(0, path=os.path.join(self.tmp, "t.json")), lambda: None,
                        lambda kind, summary="", **d: posts.append((kind, d)))
        hub.STREAM_GAP = 0
        hub.begin("r1", "hi")
        for part in ("Hel", "lo"):
            hub.emit({"kind": "chat_delta", "data": {"part": "text", "text": part}})
        hub.emit({"kind": "chat_message", "summary": "Hello", "data": {"role": "assistant", "text": "Hello"}})
        hub.emit({"kind": "turn_end", "data": {"usage": {}}})
        replies = [d for k, d in posts if k == "reply"]
        self.assertEqual([(r["stage"], r["text"]) for r in replies],
                         [("text", "Hel"), ("text", "Hello"), ("text", "Hello"), ("done", "Hello")])
        self.assertTrue(all(r["id"] == "r1" for r in replies))
        self.assertIn("transcript", [k for k, _ in posts])          # old path still fires

    def test_pack_unpack_and_front_model(self):
        from troupe.alex import brain
        body = brain.pack("hello\nworld", "ab12", 5.5)
        self.assertEqual(brain.unpack(body), ("hello\nworld", "ab12", 5.5))
        self.assertEqual(brain.unpack("plain"), ("plain", None, None))
        self.assertEqual(self.settings.load()["front_model"], "haiku")
        started = {}

        class Chat:
            def __init__(s, *a): pass
            def start(s, cwd, model=None, mode=None):
                started.update(model=model, mode=mode)
                return "c"
        with mock.patch.object(brain.providers, "choose", return_value="claude"):
            b = brain.Brain({"provider": "claude", "front_model": "haiku", "model": "sonnet"},
                            chat_factory=lambda *a: Chat(), post=lambda *a, **k: None)
        b.start()
        self.assertEqual(started["model"], "haiku")

    def test_job_announced_runs_and_reports(self):
        ran = []

        def runner(argv, cwd, out_dir):
            ran.append(cwd)
            return 0, "Report finished with 3 sections. Everything is in the folder. Extra sentence here."
        self.face.job_runner = runner
        res = self.face.start_job("quarterly report", "write the report", None)
        self.assertEqual(res["state"], "running")
        self.assertTrue(self.wait(lambda: any(d["state"] == "done" for d in self.kinds("job"))))
        self.assertIn("On it. A heavy worker is doing quarterly report; I'll tell you when it's done.", self.spoken)
        self.assertTrue(self.wait(lambda: any(t.startswith("Quarterly report is done: Report finished") for t in self.spoken)))
        self.assertEqual([d["state"] for d in self.kinds("job")], ["running", "done"])
        self.assertEqual(self.face.job_list()[0]["title"], "quarterly report")
        self.assertTrue(any("is done" in n["text"] for n in self.kinds("notification")))

    def test_job_failure_is_spoken(self):
        self.face.job_runner = lambda *a: (1, "")
        self.face.start_job("x", "do x")
        self.assertTrue(self.wait(lambda: any(d["state"] == "failed" for d in self.kinds("job"))))
        self.assertTrue(self.wait(lambda: any("failed" in t for t in self.spoken)))

    def test_job_gate_concurrency_and_argv(self):
        self.settings.set_value("big_work_tokens", 10)
        self.face.job_runner = lambda *a: (0, "ok")
        res = self.face.start_job("huge", "x" * 400)
        self.assertEqual(res["state"], "held")
        self.assertEqual(self.kinds("job")[-1]["state"], "held")
        self.assertTrue(self.kinds("notification")[-1]["requires_tap"])
        # the on-screen tap releases it; a voice yes does not
        self.say("yes")
        self.assertIn(res["id"], self.face.held_jobs)
        self.assertTrue(self.face.release_job(res["id"]))
        self.assertTrue(self.wait(lambda: any(d["state"] == "done" for d in self.kinds("job"))))
        # concurrency: max_ai_workers running jobs block a new one
        self.settings.set_value("big_work_tokens", 100000)
        self.settings.set_value("max_ai_workers", 1)
        self.face.jobs["busy"] = {"id": "busy", "title": "b", "state": "running", "started": 1}
        self.assertEqual(self.face.start_job("another", "do it")["error"], "system busy")
        # argv: heavy model, never a bypass mode
        self.settings.set_value("heavy_model", "opus")
        cfg = dict(self.settings.load(), permission_mode="bypassPermissions")
        with mock.patch("troupe.face.claude_chat.find_claude", return_value="/bin/claude"):
            argv = self.face.job_argv({"brief": "b"}, cfg)
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "manual")

    def test_start_job_tool_posts_to_face(self):
        from troupe.alex import tools_mcp
        with mock.patch.object(tools_mcp, "face_post", return_value={"ok": True}) as post:
            tools_mcp.call_tool("start_job", {"title": "T", "brief": "B"})
        self.assertEqual(post.call_args.args[0], "/api/alex/job")
        self.assertFalse(tools_mcp.call_tool("start_job", {"title": "T"})["ok"])


class ApproveTests(FaceCase):
    def call(self, body):
        sent = []
        h = types.SimpleNamespace(_body=lambda: body, face=self.face, _send=lambda c, d: sent.append((c, d)))
        server.r_alex_approve(h)
        return sent[0]

    def test_tap_releases_big_work_on_the_bus(self):
        with mock.patch("troupe.bus.send") as send:
            code, data = self.call({"id": "ab12cd34", "via": "tap"})
            self.call({"id": "ab12cd34", "decision": "deny"})
        self.assertEqual(code, 200)
        self.assertEqual(send.call_args_list[0].args, ("tap", "alex", "ALEX_APPROVE ab12cd34"))
        self.assertEqual(send.call_args_list[1].args, ("tap", "alex", "ALEX_DENY ab12cd34"))

    def test_voice_and_brain_can_never_approve(self):
        with mock.patch("troupe.bus.send") as send:
            for via in ("voice", "brain", "alex"):
                with self.assertRaises(server.ApiError):
                    self.call({"id": "ab12cd34", "via": via})
            with self.assertRaises(server.ApiError):
                self.call({"id": "bad id!"})
        send.assert_not_called()


class WakeRuleTests(unittest.TestCase):
    def setUp(self):
        # Live ALEX speech on this machine (playback marker) must not make these tests flaky.
        patcher = mock.patch.object(ears.voice, "playback_active", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ears(self, awake=False, text="Alex"):
        woke, said, events = [], [], []
        e = ears.Ears(poster=lambda k, **f: events.append((k, f)), say=said.append,
                      transcriber=lambda pcm, cfg: text, wake=lambda: woke.append(1), awake=lambda: awake)
        return e, woke, said

    CFG = {"wake_phrases": ["good morning alex wake up"]}

    def test_bare_alex_and_near_phrases_do_not_wake(self):
        for text in ("Alex", "Hey Alex", "Alex open the news", "good morning i wake up", "wake up"):
            e, woke, said = self.ears(awake=False, text=text)
            e._handle(b"", "speech", self.CFG)
            self.assertEqual((woke, said), ([], []), text)
        self.assertFalse(e._on_stream_wake("alex"))

    def test_claps_do_not_wake(self):
        e, woke, said = self.ears(awake=False)
        e.pending_clap_until = time.time() + 8
        e._handle(b"", "clap", self.CFG)
        self.assertEqual((woke, said), ([], []))

    def test_wake_phrase_and_awake_attention(self):
        e, woke, said = self.ears(awake=False, text="alex wake up")
        e._handle(b"", "speech", self.CFG)
        self.assertEqual((woke, said), ([1], []))
        e2, woke2, said2 = self.ears(awake=True, text="Alex news")
        e2._handle(b"", "speech", self.CFG)
        self.assertEqual((woke2, said2), ([1], ["news"]))       # attention: focus the running Home + command

    def test_awake_takes_short_known_intents(self):
        e, woke, said = self.ears(awake=True, text="stop")
        e._handle(b"", "speech", self.CFG)
        self.assertEqual(said, ["stop"])
        for short in ("news", "weather", "wait", "sleep", "refresh the news"):
            self.assertTrue(ears.intentional_voice_command(short), short)
        self.assertFalse(ears.intentional_voice_command("hello"))

    def test_sleep_command_ends_local_attention(self):
        e, _, said = self.ears(awake=True, text="Alex sleep")
        e._handle(b"", "speech", self.CFG)
        self.assertEqual(said, ["sleep"])
        self.assertEqual(e.awake_until, 0.0)

    def test_clap_count_default_three_and_clap_without_alex_setting(self):
        rnd = random.Random(1)
        quiet = [frame(100, rnd) for _ in range(60)]
        clap = [frame(2000, rnd), frame(1200, rnd), frame(200, rnd)]
        gap = [frame(100, rnd) for _ in range(14)]
        frames = quiet + clap + gap + clap + gap + clap + [frame(100, rnd) for _ in range(40)]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "a.raw")
        with open(path, "wb") as fh:
            fh.write(b"".join(frames))
        for requires, expect_wake in ((True, 1), (False, 1)):
            woke = []
            cfg = {"stt_engine": "browser", "clap_requires_alex": requires}
            with mock.patch.object(ears, "_settings", return_value=cfg), \
                 mock.patch.object(ears, "CALIBRATE_S", 1.0), \
                 mock.patch.object(ears.ClapDetector, "__init__", _fast_init(ears.ClapDetector.__init__)), \
                 mock.patch.object(voice, "playback_active", return_value=False):
                e = ears.Ears(cmd=["cat", path], poster=lambda k, **f: None, say=lambda t: None,
                              wake=lambda: woke.append(1), awake=lambda: False)
                self.assertTrue(e.start())
                time.sleep(1.2)
                e.stop()
            self.assertEqual(e.claps, 1, requires)               # three claps = one wake gesture
            self.assertEqual(len(woke), expect_wake, requires)   # three clear claps, then quiet, wake


def _fast_init(orig):
    def init(self, clap_count=3, calibrate_s=1.0):
        orig(self, clap_count, calibrate_s=1.0)
    return init


class GrammarTests(unittest.TestCase):
    def test_skills(self):
        cases = {
            "news": ("news", None), "give me new dev news": ("news", None), "what's new": ("news", None),
            "refresh the news": ("news", None), "alex wait": ("stop", None), "stop": ("stop", None),
            "tell me more about the second one": ("news_detail", 1), "the top one in detail": ("news_detail", 0),
            "weather": ("weather", None), "alex sleep": ("sleep", None),
        }
        for text, (name, index) in cases.items():
            got = intents.route(text, brain_enabled=False)
            self.assertEqual((got["kind"], got["skill"]), ("skill", name), text)
            if index is not None:
                self.assertEqual(got["index"], index, text)
        self.assertEqual(intents.route("close news", brain_enabled=False)["kind"], "ui")
        self.assertEqual(intents.route("take this news and find more on the same", brain_enabled=False)["kind"], "unknown")


if __name__ == "__main__":
    unittest.main()


class HushTests(unittest.TestCase):
    def setUp(self):
        from troupe.alex import settings as _alex_settings     # voice output allowed, as after `alex setup`
        grant = mock.patch.dict(_alex_settings.DEFAULTS, {"consent_voice": True})
        grant.start()
        self.addCleanup(grant.stop)
        self.face = server.FaceServer(port=0, watch=False, background=False, backfill=False)
        self.addCleanup(self.face.httpd.server_close)
        self.spoken = []
        p = mock.patch("troupe.alex.voice.speak", side_effect=lambda t: self.spoken.append(t) or True)
        p.start(); self.addCleanup(p.stop)
        s = mock.patch("troupe.alex.voice.stop")
        self.stopped = s.start(); self.addCleanup(s.stop)
        quiet = mock.patch("troupe.alex.voice.playback_active", return_value=False)     # never a leftover marker
        quiet.start(); self.addCleanup(quiet.stop)

    def test_no_speech_without_home(self):
        with mock.patch.object(server.FaceServer, "SPEAK_NEEDS_HOME", True):
            self.face.narrate("hello")
        self.assertEqual(self.spoken, [])

    def test_late_reply_after_stop_stays_silent_new_one_speaks(self):
        with mock.patch.object(server.FaceServer, "SPEAK_NEEDS_HOME", False):
            self.face.begin_reply("r1", "question")
            since = self.face.reply_started
            self.face.stop_speaking()
            self.face.narrate("late answer", reply=False, since=since)
            self.assertEqual(self.spoken, [])
            time.sleep(0.05)
            self.face.begin_reply("r2", "new question")
            self.face.narrate("fresh answer", reply=False, since=self.face.reply_started)
        self.assertEqual(self.spoken, ["fresh answer"])

    def test_closing_home_stops_and_sleeps(self):
        with mock.patch.object(server.FaceServer, "SPEAK_NEEDS_HOME", True):
            self.face.home_seen("c1")
            self.face.alex_session["state"] = "awake"
            self.face.alex_session.update(last=time.time(), day=server._alex_day())
            with mock.patch.object(server.threading, "Timer") as timer:
                self.face.home_seen("c1", gone=True)
            timer.assert_called_once()
            self.face._home_closed_check()
            self.stopped.assert_called()
            self.assertFalse(self.face.session_awake())
            self.face.narrate("anything")
        self.assertEqual(self.spoken, [])


class NameOnlyStopTests(unittest.TestCase):
    def test_only_the_name_halts_speech(self):
        for heard in ("alex", "alex wait", "alex stop"):
            self.assertTrue(ears.STOP_WORDS.match(heard), heard)
        for heard in ("stop", "wait", "okay", "hello"):
            self.assertFalse(ears.STOP_WORDS.match(heard), heard)


class NameRuleTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(ears.voice, "playback_active", return_value=False)
        p.start(); self.addCleanup(p.stop)

    def run_lines(self, lines):
        said, it = [], iter(lines)
        e = ears.Ears(poster=lambda *a, **k: None, say=said.append,
                      transcriber=lambda pcm, cfg: next(it), wake=lambda: None, awake=lambda: True)
        for _ in lines:
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
        return said

    def test_awake_needs_no_name_but_skips_fillers(self):
        self.assertEqual(self.run_lines(["refresh the news"]), ["refresh the news"])
        self.assertEqual(self.run_lines(["alex refresh the news"]), ["refresh the news"])
        self.assertEqual(self.run_lines(["the", "hmm", "uh the", "read the temperature"]), ["read the temperature"])

    def test_yes_no_answers_pass_without_name(self):
        self.assertEqual(self.run_lines(["yes"]), ["yes"])
        self.assertEqual(self.run_lines(["cancel"]), ["cancel"])


class FollowUpAfterReplyTests(unittest.TestCase):
    def test_every_sentence_counts_while_awake(self):
        said = []
        it = iter(["how many are there", "and the next one"])
        e = ears.Ears(poster=lambda *a, **k: None, say=said.append,
                      transcriber=lambda pcm, cfg: next(it), wake=lambda: None, awake=lambda: True)
        e._prev_named, e._prev_named_at = True, time.time()   # set when ALEX's reply finished playing
        with mock.patch.object(ears.voice, "playback_active", return_value=False):
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(said, ["how many are there", "and the next one"])


class BrowserRouteTests(unittest.TestCase):
    def make(self, lines):
        said, posted, it = [], [], iter(lines)
        e = ears.Ears(poster=lambda *a, **k: None, say=said.append, transcriber=lambda pcm, cfg: next(it),
                      wake=lambda: None, awake=lambda: True, home_open=lambda: True)
        e._cfg = {"home_listens": False}          # the hand-off mode (Home listens only when asked)
        return e, said, posted

    def test_home_listening_means_ears_stay_out(self):
        e, said, posted = self.make(["alex what is the weather"])
        e._cfg = {}
        with mock.patch.object(ears.voice, "playback_active", return_value=False), \
             mock.patch.object(ears, "post_event", side_effect=lambda k, **f: posted.append((k, f))):
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
            self.assertFalse(e._on_stream_wake("alex"))
        self.assertEqual((said, posted), ([], []))

    def test_name_alone_hands_the_request_to_home(self):
        e, said, posted = self.make(["alex"])
        with mock.patch.object(ears.voice, "playback_active", return_value=False), \
             mock.patch.object(ears, "post_event", side_effect=lambda k, **f: posted.append((k, f))):
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(said, [])
        self.assertIn(("ui_command", {"action": "listen", "target": "alex", "args": {"seconds": 8}}), posted)

    def test_clear_command_with_name_still_acts_and_vosk_follow_up_is_dropped(self):
        e, said, posted = self.make(["alex refresh the news", "read the temperature"])
        with mock.patch.object(ears.voice, "playback_active", return_value=False), \
             mock.patch.object(ears, "post_event", side_effect=lambda k, **f: posted.append((k, f))):
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
            e._prev_named, e._prev_named_at = True, time.time()
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(said, ["refresh the news"])     # the follow-up comes from Home's browser speech instead
