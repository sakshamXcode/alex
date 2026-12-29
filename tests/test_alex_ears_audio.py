import math
import os
import random
import struct
import unittest
from unittest import mock

from tests import on_linux
from troupe.alex import ears

F = ears.FRAME_SAMPLES


def pcm(vals):
    return struct.pack(f"<{len(vals)}h", *[int(v) for v in vals])


def rms_of(b):
    v = struct.unpack(f"<{len(b) // 2}h", b)
    return math.sqrt(sum(x * x for x in v) / len(v))


class ConditionerTests(unittest.TestCase):
    def test_removes_dc_and_rumble_keeps_speech_band(self):
        for backend in ("scipy", "python"):
            with self.subTest(backend):
                ctx = mock.patch.object(ears, "_butter", None) if backend == "python" else mock.patch.object(ears, "_butter", ears._butter)
                with ctx:
                    c = ears.Conditioner(120, agc=False)
                    n = 0
                    dc = [3000 + 4000 * math.sin(2 * math.pi * 30 * (n + i) / 16000) for i in range(F)]
                    out = None
                    for k in range(60):
                        out, _ = c.process(pcm([3000 + 4000 * math.sin(2 * math.pi * 30 * (k * F + i) / 16000) for i in range(F)]))
                    self.assertLess(rms_of(out), 700)          # 3000 DC + 30 Hz mostly gone
                    c = ears.Conditioner(120, agc=False)
                    for k in range(10):
                        out, _ = c.process(pcm([1000 * math.sin(2 * math.pi * 1000 * (k * F + i) / 16000) for i in range(F)]))
                    self.assertGreater(rms_of(out), 600)        # 1 kHz passes (707 nominal)

    def test_agc_lifts_quiet_speech_and_limits(self):
        c = ears.Conditioner(120, agc=True)
        rnd = random.Random(3)
        for _ in range(100):                                    # quiet room first
            c.process(pcm([rnd.gauss(0, 20) for _ in range(F)]))
        lev = None
        for k in range(120):
            _, lev = c.process(pcm([300 * math.sin(2 * math.pi * 500 * (k * F + i) / 16000) for i in range(F)]))
        self.assertGreater(rms_of(lev), 1500)                   # was ~212
        _, loud = c.process(pcm([32000 * math.sin(2 * math.pi * 500 * i / 16000) for i in range(F)]))
        self.assertTrue(all(abs(v) <= 32767 for v in struct.unpack(f"<{F}h", loud)))

    def test_disabled_is_passthrough(self):
        c = ears.Conditioner(0, agc=False)
        raw = pcm(range(F))
        self.assertEqual(c.process(raw), (raw, raw))


class CaptureAndMuteTests(unittest.TestCase):
    def test_capture_command_mic_source(self):
        on_linux(self)
        with mock.patch.object(ears.shutil, "which", return_value="/usr/bin/parecord"):
            self.assertNotIn("--device=x", ears.capture_command({}))
            self.assertIn("--device=x", ears.capture_command({"mic_source": "x"}))

    def test_stale_mute_cleared_once(self):
        cfg = {"muted": True, "muted_at": "2000-01-01"}
        with mock.patch("troupe.alex.settings.set_value") as sv, mock.patch.object(ears, "post_event") as pe:
            self.assertTrue(ears.clear_stale_mute(cfg))
            sv.assert_called_once_with("muted", False)
            pe.assert_called_once_with("alex_state", state="idle", text="Microphone back on")

    def test_todays_mute_kept(self):
        import time
        cfg = {"muted": True, "muted_at": time.strftime("%Y-%m-%d")}
        with mock.patch("troupe.alex.settings.set_value") as sv:
            self.assertFalse(ears.clear_stale_mute(cfg))
            sv.assert_not_called()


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
