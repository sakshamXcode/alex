import datetime
import json
import os
import random
import stat
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import on_linux
from troupe.alex import ears, voice

F = ears.FRAME_SAMPLES


def frame(amp, rnd, tone=False):
    if tone:
        return struct.pack(f"<{F}h", *[int(amp * (1 if i % 40 < 20 else -1) * (0.6 + 0.4 * rnd.random())) for i in range(F)])
    return struct.pack(f"<{F}h", *[int(rnd.gauss(0, amp)) for _ in range(F)])


def build(events, noise=100, seed=1):
    """events: list of ('s', seconds) silence/noise | ('c', ) clap | ('v', seconds) speech burst."""
    rnd = random.Random(seed)
    out = []
    for e in events:
        if e[0] == "s":
            out += [frame(noise, rnd) for _ in range(int(e[1] * 50))]
        elif e[0] == "c":
            out += [frame(noise * 20, rnd), frame(noise * 12, rnd), frame(noise * 2, rnd)]
        elif e[0] == "v":
            out += [frame(noise * 8, rnd, tone=True) for _ in range(int(e[1] * 50))]
    return out


def detect(frames, clap_count=2, cal=10.0):
    det = ears.ClapDetector(clap_count, calibrate_s=cal)
    rms = ears.make_rms()
    evs = []
    for f in frames:
        evs += det.feed(rms(f))
    return det, evs


class DetectorTests(unittest.TestCase):
    def test_two_claps(self):
        det, evs = detect(build([("s", 11), ("c",), ("s", 0.27), ("c",), ("s", 1)]))
        self.assertEqual([e for e in evs if e[0] == "clap"], [("clap", 2)])
        self.assertTrue(80 < det.floor < 120)

    def test_one_clap(self):
        _, evs = detect(build([("s", 11), ("c",), ("s", 3)]))
        self.assertEqual(evs, [])

    def test_claps_far_apart(self):
        _, evs = detect(build([("s", 11), ("c",), ("s", 2), ("c",), ("s", 2)]))
        self.assertEqual(evs, [])

    def test_noise_no_false_positive(self):
        _, evs = detect(build([("s", 40)], noise=600))
        self.assertEqual(evs, [])

    def test_speech_is_not_a_clap_but_is_speech(self):
        _, evs = detect(build([("s", 11), ("v", 0.8), ("s", 1), ("v", 0.8), ("s", 1)]))
        self.assertEqual([k for k, _ in evs if k == "clap"], [])
        self.assertEqual([k for k, _ in evs].count("speech"), 2)

    def test_short_wake_word_reaches_speech_detector(self):
        _, evs = detect(build([("s", 11), ("v", 0.15), ("s", 1)]))
        self.assertEqual([k for k, _ in evs if k == "speech"], ["speech"])

    def test_three_claps_then_quiet_wake_but_typing_does_not(self):
        def woke(*after_calibration):
            _, evs = detect(build([("s", 11), *after_calibration, ("s", 1.5)]), clap_count=3)
            return [e for e in evs if e[0] == "wake_claps"]
        clap = [("c",), ("s", 0.25)]
        self.assertEqual(woke(*clap * 3), [("wake_claps", 3)])
        self.assertEqual(woke(*clap * 2), [])
        self.assertEqual(woke(*clap * 4), [])                       # four is not the signal
        self.assertEqual(woke(*[("c",), ("s", 0.15)] * 25), [])     # typing: a long train
        self.assertEqual(woke(*clap, ("v", 0.6), *clap * 2), [])    # noise in the middle of talk

    def test_single_clap_setting(self):
        _, evs = detect(build([("s", 11), ("c",), ("s", 1)]), clap_count=1)
        self.assertEqual([e for e in evs if e[0] == "clap"], [("clap", 1)])

    def test_pure_python_rms_matches(self):
        f = frame(500, random.Random(2))
        with mock.patch.object(ears, "np", None):
            slow = ears.make_rms()(f)
        self.assertAlmostEqual(slow, ears.make_rms()(f), delta=0.01)

    def test_match_wake(self):
        self.assertEqual(ears.match_wake("Hey Alex, open the mail", ["alex"]), (True, "open the mail"))
        self.assertEqual(ears.match_wake("nothing", ["alex"]), (False, ""))

    def test_offline_recognizer_wake_variants(self):
        phrase = ["good morning alex wake up"]
        for heard in ("good morning i wake up", "good morning and wake up",
                      "good morning wake up", "good morning elect wake up"):
            with self.subTest(heard=heard):
                self.assertEqual(ears.match_wake(heard, phrase), (True, ""))
        self.assertEqual(ears.match_wake("good morning", phrase), (False, ""))
        self.assertEqual(ears.match_wake("alex wake up", phrase), (True, "wake up"))
        self.assertEqual(ears.match_wake("Alex", phrase), (True, ""))
        self.assertEqual(ears.match_wake("Alexander", phrase), (False, ""))


class FakeFace:
    def __init__(self):
        self.events, self.said = [], []

    def post(self, kind, **f):
        self.events.append((kind, f))

    def say(self, text):
        self.said.append(text)


def write_script(path, body):
    """A small program written in Python; returns the path to start it by."""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"#!{sys.executable}\nimport sys\n" + body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    if os.name != "nt":
        return path
    with open(path + ".cmd", "w", encoding="utf-8") as fh:
        fh.write(f'@"{sys.executable}" "{path}" %*\n')
    return path + ".cmd"


class EarsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        env = mock.patch.dict(os.environ, {"TROUPE_HOME": os.path.join(self.tmp, "home")})
        env.start()
        self.addCleanup(env.stop)

    def pcm_file(self, frames):
        p = os.path.join(self.tmp, "audio.raw")
        with open(p, "wb") as fh:
            fh.write(b"".join(frames))
        return p

    def run_ears(self, frames, cfg, wait=2.5, transcriber=None):
        face = FakeFace()
        cmd = ["cat", self.pcm_file(frames)]
        with mock.patch.object(ears, "_settings", return_value=cfg), \
                mock.patch.object(ears, "CALIBRATE_S", 1.0), \
                mock.patch.object(ears.ClapDetector, "__init__", _fast_init(ears.ClapDetector.__init__)):
            e = ears.Ears(cmd=cmd, poster=face.post, say=face.say, transcriber=transcriber)
            self.assertTrue(e.start())
            time.sleep(wait)
            e.stop()
        return e, face

    def test_browser_mode_posts_claps_and_listening(self):
        frames = build([("s", 2), ("c",), ("s", 0.27), ("c",), ("s", 1)])
        e, face = self.run_ears(frames, {"stt_engine": "browser", "clap_count": 2})
        kinds = [k for k, _ in face.events]
        self.assertIn(("clap", {"count": 2}), face.events)
        self.assertIn("alex_state", kinds)
        self.assertEqual(face.said, [])
        self.assertEqual(e.claps, 1)

    def test_whisper_path_with_fake_binary(self):
        wbin = os.path.join(self.tmp, "fake-whisper")
        model = os.path.join(self.tmp, "m.bin")
        open(model, "w").close()
        marker = os.path.join(self.tmp, "wavpath")
        wbin = write_script(wbin, f"open({marker!r}, 'w').write(sys.argv[4])\nprint(' Alex wake up open the mail ')\n")
        cfg = {"stt_engine": "whisper", "whisper_bin": wbin, "whisper_model": model, "clap_count": 2,
               "wake_phrases": ["alex"]}
        frames = build([("s", 2), ("c",), ("s", 0.27), ("c",), ("s", 0.5), ("v", 0.6), ("s", 1.2)])
        e, face = self.run_ears(frames, cfg, wait=3.5)
        self.assertIn(("transcript", {"text": "Alex wake up open the mail", "final": True}), face.events)
        self.assertEqual(face.said, ["open the mail"])
        wav = open(marker).read().strip()
        self.assertTrue(wav.endswith("cmd.wav"))
        self.assertFalse(os.path.exists(wav))                # temp WAV deleted

    def test_transcribe_cleans_temp(self):
        wbin = os.path.join(self.tmp, "fw")
        wbin = write_script(wbin, "print('hello world')\n")
        before = set(os.listdir(tempfile.gettempdir()))
        text = ears.transcribe(b"\0\0" * 1600, {"whisper_bin": wbin, "whisper_model": "x"})
        self.assertEqual(text, "hello world")
        self.assertFalse([d for d in set(os.listdir(tempfile.gettempdir())) - before if d.startswith("alex-ears-")])

    def test_mute_stops_capture(self):
        face = FakeFace()
        with mock.patch.object(ears, "_settings", return_value={}):
            e = ears.Ears(cmd=["sleep", "30"], poster=face.post, say=face.say)
            self.assertTrue(e.start())
            proc = e._proc
            e.mute(True)
            self.assertIsNotNone(proc.wait(timeout=3))
            self.assertIsNone(e._proc)
            self.assertFalse(e.start())                      # muted: refuses to capture
            self.assertEqual(face.events[-1][1]["state"], "muted")
            e.stop()

    def test_post_drops_when_face_down(self):
        with mock.patch.object(ears.urllib.request, "urlopen", side_effect=OSError):
            self.assertFalse(ears.post_event("clap", count=2))

    def test_clap_and_open_up_do_not_wake(self):
        face, opened = FakeFace(), []
        e = ears.Ears(poster=face.post, say=face.say,
                      transcriber=lambda pcm, cfg: "Alex open up", wake=lambda: opened.append(True))
        e.pending_clap_until = time.time() + 8
        e._handle(b"", "clap", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(opened, [])                        # claps and "open up" no longer wake
        self.assertEqual(face.said, [])

    def test_stream_wake_ignores_near_names_and_unknown_words(self):
        class Recognizer:
            def __init__(self, text): self.text = text
            def AcceptWaveform(self, pcm): return True
            def Result(self): return json.dumps({"text": self.text})
            def FinalResult(self): return self.Result()
        for text, expected in (("alex", "alex"), ("good morning alex wake up", "good morning alex wake up"),
                               ("alice", ""), ("alexander", ""), ("hello", ""), ("[unk]", "")):
            with self.subTest(text=text):
                self.assertEqual(ears.stream_wake_text(Recognizer(text), b"\0\0"), expected)
                self.assertEqual(ears.finish_wake_text(Recognizer(text)), expected)

    def test_wake_alternative_must_be_close_to_best(self):
        def result(gap):
            return json.dumps({"alternatives": [
                {"text": "hello", "confidence": 100},
                {"text": "alex", "confidence": 100 - gap}]})
        self.assertEqual(ears.wake_text_from_result(result(0.3)), "alex")
        self.assertEqual(ears.wake_text_from_result(result(2)), "")

    def test_stream_wake_does_not_forward_same_utterance_as_model_turn(self):
        face, opened = FakeFace(), []
        e = ears.Ears(poster=face.post, say=face.say,
                      transcriber=lambda pcm, cfg: "hello", wake=lambda: opened.append(True),
                      awake=lambda: True)
        rec_start = time.time() - 1
        self.assertTrue(e._on_stream_wake("alex"))
        for _ in range(50):
            if opened: break
            time.sleep(0.01)
        self.assertEqual(opened, [True])
        e._handle(b"", "speech", {"wake_phrases": ["alex"]}, rec_start)
        self.assertEqual(face.said, [])
        self.assertFalse(e._on_stream_wake("alex"))

    def test_wake_tail_is_not_sent_to_a_model(self):
        face = FakeFace()
        e = ears.Ears(poster=face.post, say=face.say, transcriber=lambda pcm, cfg: "and it")
        e.awake_until = time.time() + 30
        e._handle(b"", "speech", {"wake_phrases": ["alex"]})
        e._handle(b"", "speech", {"wake_phrases": ["alex"]})
        self.assertEqual(face.said, [])
        e._transcribe = lambda pcm, cfg: "Alex and it"
        e._handle(b"", "speech", {"wake_phrases": ["alex"]})
        self.assertEqual(face.said, [])

    def test_clear_followup_and_same_utterance_commands_still_work(self):
        face = FakeFace()
        e = ears.Ears(poster=face.post, say=face.say, transcriber=lambda pcm, cfg: "open weather",
                      awake=lambda: True)
        e.awake_until = time.time() + 30
        e._prev_named, e._prev_named_at = True, time.time()    # the user said "Alex" just before
        e._handle(b"", "speech", {"wake_phrases": ["alex"]})
        self.assertEqual(face.said, ["open weather"])
        e._prev_named, e._prev_named_at = True, time.time()
        e._transcribe = lambda pcm, cfg: "what are you doing"
        e._handle(b"", "speech", {"wake_phrases": ["alex"]})
        self.assertEqual(face.said[-1], "what are you doing")
        e._transcribe = lambda pcm, cfg: "open news"
        rec_start = time.time() - 1
        self.assertTrue(e._on_stream_wake("alex"))
        e._handle(b"", "speech", {"wake_phrases": ["alex"]}, rec_start)
        self.assertEqual(face.said[-1], "open news")

    def test_city_command_is_local_voice_request(self):
        self.assertTrue(ears.intentional_voice_command("change weather city to Delhi"))
        self.assertTrue(ears.intentional_voice_command("refresh news"))
        self.assertFalse(ears.intentional_voice_command("and it"))
        self.assertFalse(ears.intentional_voice_command("hello"))
        self.assertFalse(ears.intentional_voice_command("you have a meal"))

    def test_stream_wake_ignores_long_misheard_statement(self):
        face = FakeFace()
        e = ears.Ears(poster=face.post, say=face.say,
                      transcriber=lambda pcm, cfg: "you have a meal", awake=lambda: True)
        rec_start = time.time() - 1
        self.assertTrue(e._on_stream_wake("alex"))
        e._handle(b"", "speech", {"wake_phrases": ["alex"]}, rec_start)
        self.assertEqual(face.said, [])

    def test_own_voice_cannot_be_forwarded(self):
        face = FakeFace()
        e = ears.Ears(poster=face.post, say=face.say,
                      transcriber=lambda pcm, cfg: "weather and agents working")
        e.awake_until = time.time() + 30
        with mock.patch.object(voice, "playback_active", return_value=True):
            e._handle(b"", "speech", {"wake_phrases": ["good morning alex wake up"]})
        self.assertEqual(face.said, [])
        self.assertEqual(face.events, [])


def _fast_init(orig):
    def init(self, clap_count=2, calibrate_s=1.0):
        orig(self, clap_count, calibrate_s=1.0)
    return init


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(voice.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"TROUPE_HOME": os.path.join(tmp.name, "home")})
        env.start()
        self.addCleanup(env.stop)
        s = mock.patch.object(voice, "_settings", return_value={"greet_on": ["boot", "new_day", "open_up"]})
        s.start()
        self.addCleanup(s.stop)

    def at(self, h, day=15):
        return datetime.datetime(2026, 11, day, h, 0)

    def test_boot_full_then_same_day_one_line(self):
        d = {"name": "Sam", "mails": 3, "temp": 24, "sky": "clear", "agents": 2}
        t = voice.greeting("boot", dict(d, now=self.at(8)))
        self.assertEqual(t, "Good morning, Sam. 3 mails need you, 24° and clear, 2 agents waiting on you. "
                            "Briefing's up. Let's roll.")
        self.assertEqual(voice.greeting("wake", dict(d, now=self.at(9))), "Yes, Sam?")

    def test_new_day_full_after_5am_only(self):
        d = {"name": "Sam"}
        voice.greeting("boot", dict(d, now=self.at(8, 14)))
        self.assertIn("Briefing's up", voice.greeting("new_day", dict(d, now=self.at(7, 15))))
        self.assertEqual(voice.greeting("new_day", dict(d, now=self.at(7, 15))), "Yes, Sam?")

    def test_before_5am_is_not_new_day(self):
        self.assertEqual(voice.greeting("new_day", {"name": "Sam", "now": self.at(3)}), "Yes, Sam?")

    def test_open_up_always_full_and_greet_on(self):
        d = {"name": "Sam", "now": self.at(20)}
        voice.greeting("boot", d)
        self.assertIn("Good evening", voice.greeting("open_up", d))
        self.assertEqual(voice.greeting("open_up", dict(d, greet_on=["boot"])), "")

    def test_playback_marker_is_owner_guarded(self):  # Windows: the marker must go, or ALEX stays deaf after each reply
        token = "greeting"
        voice._mark_playing(token, "Hello Mr. Smith")
        self.assertTrue(voice.playback_active())
        voice._clear_playing("another utterance")
        self.assertTrue(voice.playback_active())
        voice._clear_playing(token)
        self.assertFalse(voice.playback_active())

    def test_speak_newest_wins(self):
        calls = []

        class P:
            def __init__(self, c, **k):
                calls.append(c)
                self.dead = False

            def poll(self):
                return 1 if self.dead else None

            def terminate(self):
                self.dead = True
        with mock.patch.object(voice.subprocess, "Popen", P), \
                mock.patch.object(voice.shutil, "which", return_value="/usr/bin/spd-say"):
            voice.speak("one")
            first = voice._procs[0]
            voice.speak("two")
        self.assertTrue(first.dead)
        self.assertEqual(len(calls), 2)
        voice._stop_current()

    def test_local_male_voice_commands(self):
        on_linux(self)
        with tempfile.TemporaryDirectory() as root:
            model = os.path.join(root, "male.onnx")
            binary = os.path.join(root, "piper")
            open(model, "wb").close()
            open(binary, "wb").close()
            with open(model + ".json", "w", encoding="utf-8") as fh:
                json.dump({"audio": {"sample_rate": 22050}}, fh)
            cfg = {"tts_engine": "piper", "piper_bin": binary, "piper_voice": model}
            with mock.patch.object(voice.shutil, "which", side_effect=lambda n: "/usr/bin/paplay" if n == "paplay" else None):
                synth, play = voice._piper_cmds(cfg)
            self.assertEqual(synth, [binary, "-m", model, "--output-raw", "--length-scale", "0.82",
                                     "--sentence-silence", "0.05"])
            self.assertEqual(play, ["/usr/bin/paplay", "--raw", "--rate=22050", "--channels=1", "--format=s16le"])

        calls = []
        class P:
            def __init__(self, args, **_kwargs):
                calls.append(args)
            def poll(self):
                return 0
        with mock.patch.object(voice, "_settings", return_value={"tts_engine": "spd-say", "speech_voice_type": "male1", "speech_pitch": -35}), \
                mock.patch.object(voice.subprocess, "Popen", P), \
                mock.patch.object(voice.shutil, "which", side_effect=lambda n: "/usr/bin/spd-say" if n == "spd-say" else None):
            voice.speak("hello")
        self.assertEqual(calls[0][-6:], ["-t", "male1", "-p", "-35", "--", "hello"])
        voice._stop_current()

    def test_kitten_uses_local_model_and_piper_fallback(self):
        on_linux(self)
        with tempfile.TemporaryDirectory() as root:
            python = os.path.join(root, "python")
            model_dir = os.path.join(root, "kitten")
            os.makedirs(model_dir)
            for path in (python, os.path.join(model_dir, "config.json"),
                         os.path.join(model_dir, "kitten_tts_micro_v0_8.onnx"),
                         os.path.join(model_dir, "voices.npz")):
                open(path, "wb").close()
            cfg = {"tts_engine": "kitten", "kitten_python": python,
                   "kitten_model_dir": model_dir, "kitten_voice": "bruno", "kitten_speed": 1.1}
            with mock.patch.object(voice.shutil, "which", side_effect=lambda n: "/usr/bin/paplay" if n == "paplay" else None):
                synth, player = voice._kitten_cmds(cfg)
                self.assertEqual(synth[-3:], [model_dir, "Bruno", "1.1"])
                self.assertEqual(player[-1], "--format=s16le")
                os.unlink(os.path.join(model_dir, "voices.npz"))
                self.assertIsNone(voice._kitten_cmds(cfg))

        with mock.patch.object(voice, "_settings", return_value={"tts_engine": "kitten"}), \
                mock.patch.object(voice, "_kitten_cmds", return_value=None), \
                mock.patch.object(voice, "_fallback_piper", return_value=(["piper"], ["player"])), \
                mock.patch.object(voice, "_start_pipeline") as start:
            self.assertTrue(voice.speak("Hello"))
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0], (["piper"], ["player"]))


class KittenChunkTests(unittest.TestCase):
    def test_sentence_stream_preserves_greeting_and_numbers(self):
        from troupe.alex.kitten_worker import chunks
        parts = list(chunks("Good morning, Mr. Smith. The ledger shows $0.08. Let's roll."))
        self.assertEqual(parts, ["Good morning, Mister Smith.", "The ledger shows $0.08.", "Let's roll."])


if __name__ == "__main__":
    unittest.main()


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
