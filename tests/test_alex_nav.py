"""Screen words and the "Alex, wake up" rule."""
import json
import time
import unittest
from unittest import mock

from tests import test_alex_conversation as conv
from troupe.alex import ears, nav
from troupe.face import server


class Words(unittest.TestCase):
    def test_screen_words(self):
        for text in ("come back", "Alex, come back.", "hey alex go home please", "back to the main screen",
                     "take me to the home screen", "main screen", "Alex come back home"):
            self.assertEqual(nav.screen_for(text), ("home", True), text)
        self.assertEqual(nav.screen_for("go back"), ("home", False))
        self.assertEqual(nav.screen_for("Alex open my desk"), ("desk", True))
        self.assertEqual(nav.screen_for("open the control room"), ("control", True))

    def test_ordinary_requests_are_not_screen_words(self):
        for text in ("", "alex", "hey alex", "come back to me about the report", "open the news",
                     "show me the files", "go back and fix the test"):
            self.assertIsNone(nav.screen_for(text), text)


class Wake(unittest.TestCase):
    def make(self, text, home=False, awake=False):
        self.said, self.woke = [], []
        e = ears.Ears(poster=lambda kind, **f: None, say=lambda t: self.said.append(("say", t)),
                      order=lambda t: self.said.append(("order", t)), transcriber=lambda pcm, cfg: text,
                      wake=lambda: self.woke.append(1), awake=lambda: awake, home_open=lambda: home)
        e._cfg = {}
        return e

    def handle(self, e, rec_start=None):
        with mock.patch.object(ears.voice, "playback_active", return_value=False):
            e._handle(b"", "speech", {}, rec_start or time.time())

    def test_wake_phrase_with_a_task(self):
        e = self.make("alex wake up run tests")
        self.handle(e)
        self.assertEqual((self.said, self.woke), ([("order", "run tests")], [1]))

    def test_soft_wake_phrase_wakes_without_a_recording(self):
        e = self.make("")
        e._on_stream_wake("alex wake up")
        time.sleep(0.2)
        self.assertEqual(self.woke, [1])
        e._transcribe = lambda pcm, cfg: "alex wake up"            # recorded after all: not opened twice
        self.handle(e, time.time() - 1)
        self.assertEqual(self.woke, [1])

    def test_open_window_that_does_not_hear_is_backed_up(self):
        e = self.make("", home=True)
        with mock.patch.object(ears, "WAKE_BACKUP_S", 0.1):
            e._on_stream_wake("alex wake up")
            time.sleep(0.4)
        self.assertEqual((self.said, self.woke), ([("order", "alex wake up")], []))

    def test_nothing_else_acts_while_asleep(self):
        for text in ("hey alex run tests", "alex come back", "alex", "yes", "run tests"):
            e = self.make(text)
            self.assertFalse(e._on_stream_wake(text))
            self.handle(e)
            self.assertEqual((self.said, self.woke), ([], []), text)

    def test_worded_differently_after_the_wake_recogniser_heard_it(self):
        e = self.make("alex make up tidy that file")
        start = time.time() - 1
        self.assertFalse(e._on_stream_wake("alex wake up [unk]"))
        self.handle(e, start)
        self.assertEqual(self.said, [("order", "tidy that file")])

    def test_home_browser_speech_keeps_the_sentence(self):
        e = self.make("alex wake up run tests", home=True)
        self.handle(e)
        self.assertEqual(self.said, [])

    def test_come_back_while_awake_is_sent_once(self):
        e = self.make("alex come back", awake=True)
        start = time.time() - 1
        e._on_stream_wake("alex come back")
        self.handle(e, start)
        time.sleep(0.2)
        self.assertEqual((self.said, self.woke), ([("order", "alex come back")], []))

    def test_wake_needs_the_best_guess(self):
        def heard(*texts):
            alts = [{"text": t, "confidence": 10.0 - i / 10} for i, t in enumerate(texts)]
            return ears.wake_text_from_result(json.dumps({"alternatives": alts}))
        self.assertEqual(heard("alex wake up", "alex"), "alex wake up")
        self.assertEqual(heard("alex", "alex wake up"), "alex")


def server_voice():
    from troupe.alex import voice
    return voice


class Screens(conv.FaceCase):
    def say(self, **body):
        sent = []
        h = mock.Mock(face=self.face)
        h._body.return_value = body
        h._send.side_effect = lambda code, data: sent.append(data)
        with mock.patch.object(self.face, "goto") as goto:
            server.r_alex_say(h)
        return sent[0], goto

    def test_browser_speech_is_ignored_while_asleep(self):
        data, goto = self.say(text="come back", voice=True)
        self.assertEqual(data["kind"], "asleep")
        goto.assert_not_called()

    def test_come_back_moves_the_window(self):
        data, goto = self.say(text="come back", order=True)
        self.assertEqual((data["kind"], data["screen"]), ("goto", "home"))
        goto.assert_called_once_with("home")
        self.assertTrue(self.face.order_open())
        self.assertTrue(self.face.session_awake())

    def test_moving_to_another_screen_is_not_closing(self):
        self.face.home_seen("homepage1")
        self.face.nav_arrived("n1", "desk")
        self.assertFalse(self.face.home_open()["open"])
        self.assertTrue(self.face.ui_open())
        self.face.alex_session.update(state="awake", last=time.time(), day=server._alex_day())
        self.face._home_closed_check()
        self.assertTrue(self.face.session_awake())

    def test_a_late_write_does_not_revive_a_left_home(self):
        self.face.home_seen("homepage1")
        self.face.home_gone.add("homepage1")
        self.face.home_clients.clear()
        self.face.home_seen("homepage1")
        self.assertFalse(self.face.home_open()["open"])

    def test_talk_in_the_room_is_not_answered(self):
        self.face.rouse()
        data, goto = self.say(text="lovely weather", ambient=True)
        self.assertEqual(data["text"], "")
        self.assertEqual(self.spoken, [])
        goto.assert_not_called()

    def test_doze_sleeps_without_a_word(self):
        self.face.rouse()
        sent = []
        server.r_alex_doze(mock.Mock(face=self.face, _send=lambda code, data: sent.append(data)))
        self.assertTrue(sent[0]["slept"])
        self.assertFalse(self.face.session_awake())
        self.assertEqual(self.spoken, [])

    def test_a_new_line_waits_for_the_one_being_said(self):
        voice = server_voice()
        with mock.patch.object(voice, "playback_active", return_value=True):
            self.face._speak_here("first")
            self.face._speak_here("final answer")
            time.sleep(0.5)
            self.assertEqual(self.spoken, [])
        deadline = time.time() + 3
        while len(self.spoken) < 2 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.spoken, ["first", "final answer"])

    def test_order_is_spoken_with_the_window_closed(self):
        with mock.patch.object(server.FaceServer, "SPEAK_NEEDS_HOME", True):
            self.face.speak("silent")
            self.face.order_at = time.time()
            self.face.speak("heard")
        self.assertEqual(self.spoken, ["heard"])


class SplitWake(unittest.TestCase):
    def ears(self):
        from troupe.alex import ears
        e = ears.Ears(poster=lambda k, **f: None, say=lambda t: None, wake=lambda: None,
                      awake=lambda: False, home_open=lambda: False)
        woke = []
        e._wake_now = lambda: woke.append(1)
        return e, woke

    def test_wake_up_counts_only_right_after_the_name(self):
        e, woke = self.ears()
        with mock.patch("builtins.print"):
            e._on_stream_wake("wake up")
            self.assertEqual(woke, [])
            e._on_stream_wake("alex")
            e._on_stream_wake("wake up")
        self.assertEqual(woke, [1])


if __name__ == "__main__":
    unittest.main()
