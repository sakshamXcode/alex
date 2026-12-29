"""A.L.E.X ears: local capture -> clap detector + optional offline speech recognition.

Audio stays on this machine; the only file ever written is a temp WAV deleted right after
transcription. Muting stops capture entirely. Events go to the Face hub; if Face is down they drop.
"""
import array
import collections
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave

from troupe import osal, paths
from . import voice

try:  # optional speed-up, pure-Python fallback below
    import numpy as np
except Exception:  # pragma: no cover
    np = None
try:  # optional: fast stateful filter; a pure-Python biquad is the fallback
    from scipy.signal import butter as _butter, sosfilt as _sosfilt
except Exception:  # pragma: no cover
    _butter = _sosfilt = None

RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = RATE * FRAME_MS // 1000          # 320
FRAME_BYTES = FRAME_SAMPLES * 2
CALIBRATE_S = 10.0
CLAP_MAX_FRAMES = 6                               # < 120 ms above threshold
CLAP_RATIO = 6.0
DECAY_FRAMES = 3                                  # must fall below threshold within 60 ms
SPEECH_RATIO = 2.3
SPEECH_FRAMES = 6                                 # 120 ms catches a short "Alex"
MIN_FLOOR = 20.0
EMA_ALPHA = 0.002                                 # ~10 s time constant at 50 frames/s
CLAP_WINDOW_S = 1.2
# Waking by claps is stricter than counting them (typing fired the counter hundreds of times a day): exactly
# `clap_count` separate spikes, with a quiet moment before and after. Typing is a long train, so it never fits.
WAKE_CLAP_QUIET_S = 0.8
WAKE_CLAP_GAP_S = 0.12
WAKE_CLAP_TALK_FRAMES = 20            # a noise longer than 400 ms is talk; a clap's echo is not
WAKE_CLAP_MIN_RMS = 600.0
WAKE_BACKUP_S = 3.0
SPLIT_WAKE_S = 4.0                    # "Alex" … pause … "wake up" still counts
RECENT_FRAMES = 250                   # 5 s kept in memory for a second look when only the name was caught
# The fuller recogniser often mangles the name; "wake up" near the start is enough once the name was caught.
SECOND_LOOK = re.compile(r"^(?:\W*[\w']+){0,2}\W*wake[\W_]*up\b", re.I)
# Heard while awake but plainly not an order.
FILLER = re.compile(r"(?:(?:uh+|um+|hmm+|mm+|huh|ah+|oh|the|a|an|and|so|it|i|you|he|she|but|or)\b\W*)+", re.I)
RECORD_MAX_S = 8.0
AWAKE_S = 30.0
BARGE_RATIO = 4.5                                 # while ALEX talks, a stop word must be louder (speaker echo)
BARGE_HOLD_S = 1.5
PREROLL_FRAMES = 40                               # ~0.8 s kept so the first word is never clipped
HIGHPASS_HZ = 120.0                               # laptop mic arrays carry heavy sub-100 Hz rumble
AGC_TARGET_RMS = 2600.0                           # ~ -22 dBFS speech level Vosk likes
AGC_MAX_GAIN = 40.0                               # +32 dB ceiling
AGC_MIN_GAIN = 0.5
FACE_EVENT_URL = "http://127.0.0.1:7377/api/alex/event"
FACE_SAY_URL = "http://127.0.0.1:7377/api/alex/say"
FACE_HOME_URL = "http://127.0.0.1:7377/api/alex/home_open"
FACE_DOZE_URL = "http://127.0.0.1:7377/api/alex/doze"
_vosk_models = {}
_vosk_lock = threading.Lock()
WAKE_GRAMMAR = ["alex wake up", "alex", "alec", "alix", "hey alex", "wake up", "alex come back", "alex go home",
                "hello", "alice", "alexander", "[unk]"]
# "Alex, wake up" is the only thing that wakes a sleeping ALEX. Whatever follows it is done too.
WAKE = re.compile(r"\b(?:alex|alec|aleks|alix)\b[\W_]*wake[\W_]*up\b", re.I)
STOP_GRAMMAR = ["alex wait", "alex stop", "wait", "stop", "alex",
                "hello", "alice", "okay", "[unk]"]
# command_mode "grammar": restricted post-wake commands; "free" (default) = open dictation.
COMMAND_GRAMMAR = ["open the mail", "open mail", "open the news", "open the weather", "read the news",
                   "read the weather", "read the temperature", "what is the weather", "refresh the news",
                   "refresh the weather", "zoom in", "zoom out", "go to sleep", "sleep", "stop", "wait",
                   "close", "show the news", "show the weather", "what time is it", "[unk]"]
# Only ALEX's NAME halts speech. "wait"/"stop" stay in the grammar only to absorb those sounds.
FOLLOW_S = 30.0                 # "Alex" … then the request, within this many seconds
ANSWER_WORDS = re.compile(r"yes|yeah|yep|sure|ok|okay|do it|go ahead|no|nope|cancel|never mind")
STOP_WORDS = re.compile(r"^alex(?:\s+(?:wait|stop))?$", re.I)


def make_rms():
    """Return rms(buf) for 16-bit LE mono frames; reuses one scratch buffer."""
    if np is not None:
        scratch = np.zeros(FRAME_SAMPLES, dtype=np.float32)

        def rms(buf):
            x = np.frombuffer(buf, dtype=np.int16)
            if x.size != scratch.size:
                return math.sqrt(float(np.mean(x.astype(np.float64) ** 2))) if x.size else 0.0
            np.copyto(scratch, x)
            return math.sqrt(float(np.dot(scratch, scratch)) / scratch.size)
        return rms

    def rms(buf):
        a = array.array("h")
        a.frombytes(bytes(buf[: len(buf) // 2 * 2]))
        if sys.byteorder == "big":
            a.byteswap()
        return math.sqrt(sum(v * v for v in a) / len(a)) if a else 0.0
    return rms


class Conditioner:
    """Per-frame audio clean-up before Vosk: high-pass (rumble/DC) then slow AGC with a limiter.

    process(frame_bytes) -> (filtered, levelled). `filtered` feeds the loudness/clap detector so its
    ratios are unaffected by AGC; `levelled` feeds speech recognition and the pre-roll."""

    def __init__(self, highpass_hz=HIGHPASS_HZ, agc=True):
        self.hp = float(highpass_hz or 0)
        self.agc = bool(agc)
        self.gain = 4.0
        self.noise = 0.0                  # slow estimate of the quiet-frame level (filtered domain)
        self._sos = None
        self._zi = None
        self._py = [0.0, 0.0]             # biquad state for the pure-Python path
        self._coef = None
        if self.hp > 0:
            try:
                self._sos = _butter(2, self.hp / (RATE / 2), btype="highpass", output="sos")
                self._zi = np.zeros((self._sos.shape[0], 2))
            except Exception:
                self._sos = None
                w = 2 * math.pi * self.hp / RATE
                alpha = math.sin(w) / (2 * 0.7071)
                c = math.cos(w)
                a0 = 1 + alpha
                self._coef = ((1 + c) / 2 / a0, -(1 + c) / a0, (1 + c) / 2 / a0, -2 * c / a0, (1 - alpha) / a0)

    @property
    def enabled(self):
        return self.hp > 0 or self.agc

    def _highpass(self, x):
        if self._sos is not None:
            y, self._zi = _sosfilt(self._sos, x, zi=self._zi)
            return y
        b0, b1, b2, a1, a2 = self._coef
        z1, z2 = self._py
        out = []
        for v in x:
            y = b0 * v + z1
            z1 = b1 * v - a1 * y + z2
            z2 = b2 * v - a2 * y
            out.append(y)
        self._py = [z1, z2]
        return np.asarray(out) if np is not None else out

    def process(self, frame):
        raw = bytes(frame)
        if not self.enabled:
            return raw, raw
        a = array.array("h")
        a.frombytes(raw)
        x = np.asarray(a, dtype=np.float64) if np is not None else list(a)
        if self.hp > 0:
            x = self._highpass(x)
        rms = (math.sqrt(float(np.mean(x * x))) if np is not None
               else math.sqrt(sum(v * v for v in x) / max(1, len(x))))
        filt = _to_pcm(x, 1.0)
        if not self.agc:
            return filt, filt
        # noise estimate: fall fast to quiet frames, creep up slowly
        self.noise = rms if self.noise <= 0 else (rms if rms < self.noise else self.noise + 0.002 * (rms - self.noise))
        if rms > max(self.noise * 2.2, 30.0):                    # speech-like frame: track the target
            want = min(AGC_MAX_GAIN, max(AGC_MIN_GAIN, AGC_TARGET_RMS / max(rms, 1.0)))
            self.gain += (0.5 if want < self.gain else 0.06) * (want - self.gain)
        else:                                                    # quiet: drift slowly toward a mid gain
            self.gain += 0.002 * (min(AGC_MAX_GAIN, 12.0) - self.gain)
        peak = max((abs(v) for v in x), default=0.0)
        g = self.gain if peak * self.gain < 30000 else 30000.0 / max(peak, 1.0)   # limiter
        return filt, _to_pcm(x, g)


def _to_pcm(x, gain):
    """float samples * gain -> clipped int16 LE bytes."""
    if np is not None:
        return np.clip(np.asarray(x) * gain, -32768, 32767).astype("<i2").tobytes()
    a = array.array("h", (max(-32768, min(32767, int(v * gain))) for v in x))
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


class ClapDetector:
    """Feed one RMS value per 20 ms frame. Time is counted in frames, not wall clock.

    feed(rms) -> list of events: ("clap", n) when n claps landed within the window,
    ("speech", None) when a sustained burst (>=120 ms above 2.3x floor) begins.
    """

    def __init__(self, clap_count=2, calibrate_s=CALIBRATE_S):
        self.clap_count = max(1, int(clap_count))
        self.cal_frames = int(calibrate_s * 1000 / FRAME_MS)
        self._cal = []
        self.floor = 0.0
        self.t = 0                    # frame index
        self._run = 0                 # frames in current above-threshold run
        self._run_start = 0
        self._sustained = False
        self._pending = None          # (start_frame, frames_waited) awaiting decay proof
        self._claps = []
        self._speech_run = 0
        self._speech_on = False
        self._peak = 0.0                    # loudest frame of the current run
        self._group, self._group_bad = [], False      # spikes of one clap gesture: (frame, peak)

    @property
    def calibrated(self):
        return self.floor > 0

    def reset_activity(self):
        """Discard partial speech and claps when ALEX starts speaking."""
        self._run = 0
        self._sustained = False
        self._pending = None
        self._claps = []
        self._speech_run = 0
        self._speech_on = False
        self._group, self._group_bad = [], False

    def feed(self, r):
        ev = []
        self.t += 1
        if not self.calibrated:
            self._cal.append(r)
            if len(self._cal) >= self.cal_frames:
                s = sorted(self._cal)
                self.floor = max(MIN_FLOOR, s[len(s) // 2])
                self._cal = []
            return ev
        thr = self.floor * CLAP_RATIO
        if r >= thr:
            self._peak = r if self._run == 0 else max(self._peak, r)
            if self._run == 0:
                self._run_start = self.t
            self._run += 1
            if self._pending is not None:       # spike did not decay: not a clap
                self._pending = None
                self._sustained = True
            if self._run > CLAP_MAX_FRAMES:
                self._sustained = True
            if self._run > WAKE_CLAP_TALK_FRAMES and self._group:
                self._group_bad = True      # talking or a long noise in the middle: not a clap gesture
        else:
            if self._run > 0:
                if not self._sustained:
                    self._pending = [self._run_start, 0]
                self._run = 0
                self._sustained = False
            if self._pending is not None:
                self._pending[1] += 1
                if self._pending[1] >= DECAY_FRAMES:
                    ev.extend(self._register(self._pending[0]))
                    self._pending = None
        # speech burst (VAD)
        if r >= self.floor * SPEECH_RATIO:
            self._speech_run += 1
            if self._speech_run >= SPEECH_FRAMES and not self._speech_on:
                self._speech_on = True
                ev.append(("speech", None))
        else:
            self._speech_run = 0
            self._speech_on = False
        # a finished gesture: quiet since its last spike
        if self._group and self.t - self._group[-1][0] >= WAKE_CLAP_QUIET_S * 1000 / FRAME_MS:
            frames = [f for f, _ in self._group]
            loud = WAKE_CLAP_MIN_RMS                   # every spike is already CLAP_RATIO above the room
            gaps = [round((b - a) * FRAME_MS / 1000, 2) for a, b in zip(frames, frames[1:])]
            why = ("talk or long noise in between" if self._group_bad
                   else "wrong number" if len(frames) != self.clap_count
                   else "too soft" if any(p < loud for _, p in self._group)
                   else "too close together" if any(g < WAKE_CLAP_GAP_S for g in gaps) else "")
            if 2 <= len(frames) <= 6:          # numbers only, to tune clapping; no audio is kept
                print(f"alex ears: claps={len(frames)} loudness={[round(p) for _, p in self._group]} needed={round(loud)} "
                      f"gaps={gaps} -> {why or 'wake'}", flush=True)
            if not why:
                ev.append(("wake_claps", self.clap_count))
            self._group, self._group_bad = [], False
        # slow floor tracking, only on quiet frames
        if r < self.floor * 2.0:
            self.floor = max(MIN_FLOOR, self.floor + EMA_ALPHA * (r - self.floor))
        return ev

    def _register(self, start):
        self._group.append((start, self._peak))
        window = CLAP_WINDOW_S * 1000 / FRAME_MS
        self._claps = [c for c in self._claps if start - c <= window] + [start]
        if len(self._claps) >= self.clap_count:
            self._claps = []
            return [("clap", self.clap_count)]
        return []


# ---------- Face I/O ----------
def _token():
    try:
        with open(os.path.join(paths.troupe_home(), "face.token"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _post(url, payload):
    """POST json to Face, 1 s timeout; silently drop when Face is down."""
    try:
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Troupe-Token": _token()}, method="POST")
        urllib.request.urlopen(req, timeout=1).close()
        return True
    except Exception:
        return False


def post_event(kind, **fields):
    return _post(FACE_EVENT_URL, dict(fields, kind=kind))


def home_is_open():
    """True while a Face Home page is connected (Face reports a live SSE client)."""
    try:
        req = urllib.request.Request(FACE_HOME_URL, headers={"X-Troupe-Token": _token()})
        with urllib.request.urlopen(req, timeout=1) as resp:
            return bool(json.loads(resp.read().decode("utf-8", "replace") or "{}").get("open"))
    except Exception:
        return False


def ask_home_to_listen(seconds=8):
    """Home captures the request with the browser's speech recognition (much better than the small offline model)."""
    post_event("ui_command", action="listen", target="alex", args={"seconds": seconds})


def session_awake():
    """Ask Face whether a wake-up session is running (False when Face is down)."""
    try:
        req = urllib.request.Request(FACE_HOME_URL, headers={"X-Troupe-Token": _token()})
        with urllib.request.urlopen(req, timeout=1) as resp:
            state = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        return bool(state.get("awake"))          # an open window is not "awake": only "Alex, wake up" is
    except Exception:
        return False


def _settings():
    try:
        from troupe.alex import settings  # lazy: owned by another module
        return settings.load() or {}
    except Exception:
        return {}


def capture_command(cfg=None):
    """Raw 16 kHz mono s16le capture argv for this OS (osal.mic_capture_cmd); `mic_source` picks the device
    (a pactl source on Linux, an avfoundation ':index' on macOS, a dshow device name on Windows). None = no tool."""
    source = str((cfg or {}).get("mic_source") or "").strip()
    return osal.mic_capture_cmd(RATE, source or None)


def _home_browser_family(proc_root="/proc"):
    """PIDs of ALEX's Home browser and every process under it (Chrome records audio in a child process)."""
    try:
        from . import window
        roots = set(window.home_browser_pids(proc_root))
    except Exception:
        return set()
    if not roots:
        return set()
    parent = {}
    if osal.OS != "linux":
        parent = {p["pid"]: p["ppid"] for p in osal.list_processes(max_age=2.0)}
    for name in (os.listdir(proc_root) if osal.OS == "linux" else ()):
        if name.isdigit():
            try:
                with open(os.path.join(proc_root, name, "stat"), encoding="utf-8", errors="replace") as fh:
                    parent[int(name)] = int(fh.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                pass
    fam = set()
    for pid in parent:
        p, hops = pid, 0
        while p and hops < 12:
            if p in roots:
                fam.add(pid)
                break
            p, hops = parent.get(p), hops + 1
    return fam | roots


def call_active(own_pid=None):
    """Pause ALEX while another app uses the microphone (osal: pactl on Linux, consent store on Windows;
    unknown on macOS = not paused). ALEX's own Home window listening (Chrome speech) is not a call."""
    try:
        ignore = _home_browser_family() if osal.OS == "linux" and shutil.which("pactl") else ()
        return bool(osal.mic_in_use_by_other(own_pid, ignore_pids=ignore))
    except Exception:
        return False


def screen_locked():
    try:
        return bool(osal.screen_locked())
    except Exception:
        return False


def transcribe(pcm, cfg):
    """Transcribe raw PCM locally with Vosk or whisper.cpp; no audio leaves this machine."""
    if cfg.get("stt_engine") == "vosk":
        try:
            vendor = os.path.join(paths.alex_dir(), "vendor")
            if vendor not in sys.path:
                sys.path.insert(0, vendor)
            from vosk import Model, KaldiRecognizer, SetLogLevel
            model_path = cfg["vosk_model"]
            with _vosk_lock:
                if model_path not in _vosk_models:
                    SetLogLevel(-1)
                    _vosk_models[model_path] = Model(model_path)
                model = _vosk_models[model_path]
            if cfg.get("command_mode") == "grammar":
                rec = KaldiRecognizer(model, RATE, json.dumps(COMMAND_GRAMMAR))
            else:                                   # free dictation: the default after wake
                rec = KaldiRecognizer(model, RATE)
            data = bytes(pcm) + b"\0\0" * (RATE // 4)   # 0.25 s of silence closes the last word
            partial = ""
            for i in range(0, len(data), 8000):
                if not rec.AcceptWaveform(data[i:i + 8000]) and hasattr(rec, "PartialResult"):
                    partial = json.loads(rec.PartialResult()).get("partial") or partial
            text = (json.loads(rec.FinalResult()).get("text") or "") or partial
            return " ".join(text.split())
        except Exception:
            return ""
    # whisper.cpp requires a temporary WAV; remove it even if the CLI fails.
    tmp = tempfile.mkdtemp(prefix="alex-ears-")
    try:
        wav = os.path.join(tmp, "cmd.wav")
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(bytes(pcm))
        out = subprocess.run([cfg["whisper_bin"], "-m", cfg["whisper_model"], "-f", wav, "-nt", "-otxt"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        text = out.stdout.strip()
        txt = wav + ".txt"
        if not text and os.path.exists(txt):
            with open(txt, encoding="utf-8") as fh:
                text = fh.read()
        return " ".join(text.split())
    except Exception:
        return ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def make_wake_recognizer(cfg, grammar=None):
    """Keep a tiny Vosk wake grammar on the local microphone stream.

    This uses the same cached model as full transcription. The negative words
    keep common near-sounds from being forced into "alex" by the grammar.
    """
    if cfg.get("stt_engine") != "vosk":
        return None
    try:
        vendor = os.path.join(paths.alex_dir(), "vendor")
        if vendor not in sys.path:
            sys.path.insert(0, vendor)
        from vosk import Model, KaldiRecognizer, SetLogLevel
        model_path = cfg["vosk_model"]
        with _vosk_lock:
            if model_path not in _vosk_models:
                SetLogLevel(-1)
                _vosk_models[model_path] = Model(model_path)
            model = _vosk_models[model_path]
        recognizer = KaldiRecognizer(model, RATE, json.dumps(grammar or WAKE_GRAMMAR))
        recognizer.SetMaxAlternatives(5)
        return recognizer
    except Exception as exc:
        print(f"alex ears: wake recognizer unavailable: {exc}", file=sys.stderr)
        return None


def make_stop_recognizer(cfg):
    """Restricted grammar heard only while ALEX is speaking: "alex wait", "stop", ..."""
    return make_wake_recognizer(cfg, STOP_GRAMMAR)


def stop_text_from_result(result):
    """The stop word in a Vosk result/partial JSON, or ""."""
    try:
        data = json.loads(result)
    except (TypeError, ValueError):
        return ""
    heard = " ".join(str(data.get("text") or data.get("partial") or "").split()).lower()
    return heard if STOP_WORDS.match(heard) else ""


def wake_text_from_result(result):
    """Accept a near-best Alex alternative without forcing hello/Alice to wake."""
    data = json.loads(result)
    alternatives = data.get("alternatives") or []
    if alternatives:
        best = float(alternatives[0].get("confidence") or 0)
        candidates = (a.get("text", "") for a in alternatives
                      if best - float(a.get("confidence") or 0) <= 0.8)
    else:
        candidates = (data.get("text") or "",)
    found = [" ".join(c.split()) for c in candidates]
    # Waking needs the recogniser's best guess to be the whole phrase, never a runner-up.
    if found and WAKE.search(found[0]):
        return found[0]
    if found and found[0] == "wake up":
        return found[0]                   # counts only right after the name, see _on_stream_wake
    found = [c for c in found if re.search(r"\b(?:alex|alec|alix)\b", c, re.I) and not WAKE.search(c)]
    return found[0] if found else ""


def stream_wake_text(recognizer, pcm):
    """Return the wake phrase at a Vosk speech boundary, or an empty string."""
    if recognizer is None or not recognizer.AcceptWaveform(bytes(pcm)):
        return ""
    return wake_text_from_result(recognizer.Result())


def finish_wake_text(recognizer):
    """Flush a short utterance when the loudness detector found its boundary."""
    return wake_text_from_result(recognizer.FinalResult()) if recognizer is not None else ""


def match_wake(text, phrases, bare=True):
    """-> (matched, command_text). Command is what follows the phrase (or the whole text).

    bare=False matches only the configured phrases (no standalone "Alex" fallback)."""
    # Try longer configured phrases first so their trailing words do not become
    # a command. The standalone word Alex always works, even for old settings.
    for ph in sorted(phrases, key=lambda p: len(str(p)), reverse=True):
        words = re.findall(r"[a-z0-9]+", str(ph).lower())
        if not words:
            continue
        match = re.search(r"\b" + r"[\W_]+".join(map(re.escape, words)) + r"\b", text, re.I)
        # The small offline Vosk model often drops or substitutes "Alex" while
        # retaining the other four words. Keep this tolerance limited to the
        # configured full wake phrase, never a general "Alex" match.
        if not match and words == ["good", "morning", "alex", "wake", "up"]:
            match = re.search(
                r"\bgood[\W_]+morning(?:[\W_]+(?:alex|alec|aleks|alix|elect|i|a|and))?[\W_]+wake[\W_]+up\b",
                text, re.I)
        if match:
            return True, text[match.end():].strip(" ,.!?;:-")
    match = re.search(r"\balex\b", text, re.I) if bare else None
    if match:
        return True, text[match.end():].strip(" ,.!?;:-")
    return False, ""


_VOICE_REQUEST = re.compile(
    r"^(?:please\b|can you\b|could you\b|would you\b|"
    r"what\b|who\b|where\b|when\b|why\b|how\b|"
    r"tell\b|explain\b|summari[sz]e\b|write\b|create\b|fix\b|"
    r"check\b|find\b|search\b|read\b|run\b|start\b|stop\b|"
    r"open\b|close\b|show\b|set\b|change\b|switch\b|"
    r"zoom\b|move\b|refresh\b|update\b)", re.I)
_LOCAL_VOICE_SPECIAL = re.compile(
    r"^(?:(?:set|change|switch)\s+(?:the\s+)?(?:weather\s+)?city\s+to\s+.+|"
    r"(?:refresh|update|reload)\s+(?:the\s+)?(?:weather|news))$", re.I)


_CONFIRM_REPLY = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|no|nope|cancel|do it|go ahead|never mind|nevermind)$")


def intentional_voice_command(text, directed=False):
    """Reject clipped wake-word tails before they can become model requests.

    Follow-up speech needs to look like a request or be a local screen command.
    A command spoken with Alex may be freer, but still needs useful content.
    This is a cheap local gate; it never calls a model or service.
    """
    words = re.findall(r"[a-z0-9']+", str(text or "").lower())
    if not words:
        return False
    from . import intents, nav
    if nav.screen_for(text):
        return True                       # "come back" is short on purpose
    if intents.route(text, brain_enabled=False).get("kind") in ("ui", "skill"):
        return True                       # known local intents are never too short
    if _LOCAL_VOICE_SPECIAL.fullmatch(" ".join(words)):
        return True
    if _CONFIRM_REPLY.fullmatch(" ".join(words)):
        return True                       # answer to "I think you want me to ... say yes"
    if len(words) < 2:
        return False
    if directed:
        return len(words) >= 3 or bool(_VOICE_REQUEST.match(" ".join(words)))
    return len(words) >= 3 and bool(_VOICE_REQUEST.match(" ".join(words)))


class Ears:
    def __init__(self, cmd=None, poster=None, say=None, transcriber=None, wake=None, awake=None, home_open=None,
                 order=None, ambient=None):
        self._cmd = cmd                     # override capture command (tests)
        self._post = poster or post_event
        self._say = say or (lambda text: _post(FACE_SAY_URL, {"text": text}))
        self._order = order or say or (lambda text: _post(FACE_SAY_URL, {"text": text, "order": True}))
        self._ambient = ambient or say or (lambda text: _post(FACE_SAY_URL, {"text": text, "ambient": True}))
        self._name_heard_at = 0.0
        self._recent = collections.deque(maxlen=RECENT_FRAMES)
        self._wake_launched_at = 0.0
        self._wake_heard_at = 0.0           # "Alex, wake up" heard by the wake recogniser
        self._screen_sent_at = 0.0
        self._transcribe = transcriber or transcribe
        self._wake = wake or (lambda: None)
        self._prev_named, self._prev_named_at = False, 0.0   # did the last utterance contain "Alex"?
        self._home_open = home_open or home_is_open
        self._awake = awake or session_awake       # is a Face wake-up session running?
        self._cfg = {}
        self._thread = None
        self._proc = None
        self._stop = threading.Event()
        self._muted = False
        self._lock = threading.Lock()
        self.awake_until = 0.0
        self.floor = 0.0
        self.claps = 0
        self.on_frame_rms = None
        self._stream_wake_at = 0.0
        self._handle_wake_at = 0.0
        self._barge_loud = False
        self._barge_at = 0.0
        self.barge_ins = 0

    def _browser_route(self):
        """Home open + stt_route 'browser' (default): offline model = wake word only; Home hears the request."""
        if (self._cfg or {}).get("stt_route", "browser") != "browser":
            return False
        try:
            return bool(self._home_open())
        except Exception:
            return False

    def _home_handles(self):
        """Home is showing and its browser speech is listening: the offline listener stays out."""
        return self._browser_route() and bool((self._cfg or {}).get("home_listens", True))

    def _awake_line(self, text, rec_start):
        """Awake: every sentence is for ALEX, with or without his name."""
        now = time.time()
        self._post("transcript", text=text, final=True)
        named, command = match_wake(text, [])
        command = (command if named else text).strip(" ,.!?;:-")
        if named and not command:
            if not (rec_start and rec_start <= self._stream_wake_at):
                self._handle_wake_at = now
                self._launch_home()
            self.awake_until = now + AWAKE_S
            return
        # The wake recogniser said "Alex" but this reading of the same sentence did not: often a misheard "Alex".
        misheard = not named and rec_start and rec_start <= self._stream_wake_at and not intentional_voice_command(command)
        if not command or FILLER.fullmatch(command) or misheard:
            self._post("alex_state", state="idle", text="")
            return
        from . import intents, nav
        self.awake_until = now + AWAKE_S
        if intents.skill(command) == {"kind": "skill", "skill": "sleep"}:
            self.awake_until = 0.0
        self._post("alex_state", state="thinking", text=command)
        if named and not nav.screen_for(command) and not (rec_start and rec_start <= self._stream_wake_at):
            self._handle_wake_at = now
            self._launch_home()
        (self._say if named else self._ambient)(command)

    def _take_wake(self, text, rec_start, now):
        """"Alex, wake up [task]": wake ALEX, then do the task. True if this sentence was that."""
        started = rec_start or now
        spoken = WAKE.search(text)
        heard = started <= self._wake_heard_at <= now
        if not (spoken or heard):
            return False
        if spoken:
            command = text[spoken.end():]
        else:                                  # heard by the wake recogniser, worded differently here
            parts = re.split(r"(?i)\bup\b", text, maxsplit=1)
            command = parts[1] if len(parts) == 2 else ""
        command = command.strip(" ,.!?;:-")
        self.awake_until = now + AWAKE_S
        self._handle_wake_at = now
        self._prev_named, self._prev_named_at = True, now
        self._post("transcript", text=text or "alex wake up", final=True)
        self._post("alex_state", state="thinking" if command else "listening", text=command)
        from . import intents, nav
        opened = now - self._wake_launched_at <= RECORD_MAX_S + 4        # the wake recogniser already did
        if not opened and not (command and nav.screen_for(command)):    # Face moves the window for screen words
            self._wake_launched_at = now
            self._launch_home()
        if command:
            if intents.skill(command) == {"kind": "skill", "skill": "sleep"}:
                self.awake_until = 0.0
            self._order(command)
        return True

    def _wake_by_claps(self):
        if self._face_awake():
            return
        self.awake_until = time.time() + AWAKE_S
        self._post("alex_state", state="listening", text="")
        self._launch_home()                    # opens ALEX's window and starts the session

    def _launch_home(self):
        try:
            self._wake()
        except Exception as exc:
            print(f"alex ears: could not open Face: {exc}", file=sys.stderr)
            self._post("alex_state", state="idle", text="Could not open Face")

    def is_awake(self):
        """Within 30 s of the last exchange, or Face says the wake-up session is running."""
        if time.time() < self.awake_until:
            return True
        try:
            return bool(self._awake())
        except Exception:
            return False

    def _face_awake(self):
        try:
            return bool(self._awake())
        except Exception:
            return False

    def _wake_backup(self):
        """ALEX's window is open but its browser speech did not wake him: do it from here."""
        if not self._face_awake():
            self._order("alex wake up")

    def _wake_now(self):
        """Wake at once: a soft voice may never be loud enough to be recorded and transcribed. When it is,
        _handle also runs whatever followed the phrase."""
        now = time.time()
        self._wake_heard_at = now
        self.awake_until = now + AWAKE_S
        if self._home_handles():
            threading.Timer(WAKE_BACKUP_S, self._wake_backup).start()     # its browser speech may not hear
            return
        self._post("alex_state", state="listening", text="")
        if now - self._wake_launched_at > WAKE_BACKUP_S:
            self._wake_launched_at = now
            threading.Thread(target=self._launch_home, daemon=True).start()

    def _second_look(self, pcm):
        """Only the name was caught: read the last few seconds again with the full recogniser."""
        text = self._transcribe(pcm, self._cfg)
        woke = bool(WAKE.search(text) or SECOND_LOOK.match(text))
        print(f"alex ears: second look after the name -> {'wake' if woke else 'no wake words'}", flush=True)
        if woke and not self._face_awake():
            self._wake_now()

    def _on_stream_wake(self, heard):
        now = time.time()
        print(f"alex ears: wake recogniser heard '{heard}'", flush=True)      # fixed wake words only
        if heard == "wake up":
            if now - self._name_heard_at > SPLIT_WAKE_S or self.is_awake():
                return False
            heard = "alex wake up"
        from . import nav
        if WAKE.search(heard):
            self._wake_now()
            return False
        if not self.is_awake():
            self._name_heard_at = now
            if self._recent:
                threading.Thread(target=self._second_look, args=(b"".join(self._recent),), daemon=True).start()
            return False                          # asleep: nothing else counts
        if nav.screen_for(heard) and not self._home_handles():
            self._screen_sent_at = self._stream_wake_at = now
            self.awake_until = now + AWAKE_S
            threading.Thread(target=self._order, args=(heard,), daemon=True).start()
            return True
        # The full utterance recognizer may have opened Home first. Keep the
        # two recognizers from launching the same utterance twice.
        if now - max(self._stream_wake_at, self._handle_wake_at) < 3.0:
            return False
        if not match_wake(heard, [])[0]:
            return False
        self._stream_wake_at = now
        self.awake_until = now + AWAKE_S
        if self._browser_route() and self._cfg.get("home_listens", True):
            return False                          # Home's Chrome speech hears the name itself
        if not self._browser_route():
            self._post("transcript", text=heard, final=True, recognition="local_wake")
        self._post("alex_state", state="listening", text="")
        def go():
            self._launch_home()
            if self._browser_route():
                ask_home_to_listen()
        threading.Thread(target=go, daemon=True).start()
        return True

    # -- public --
    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return True
            if self._muted:
                return False
            cmd = self._cmd or capture_command(_settings())
            if not cmd:
                return False
            self._stop.clear()
            try:
                self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                                              **osal.no_window_kwargs())
            except OSError:
                return False
            self._thread = threading.Thread(target=self._loop, args=(self._proc,), daemon=True)
            self._thread.start()
        self._post("alex_state", state="listening", text="")
        return True

    def stop(self):
        with self._lock:
            self._stop.set()
            proc, th = self._proc, self._thread
            self._proc = self._thread = None
        if proc:
            try:
                proc.kill()
                proc.wait(timeout=2)
                proc.stdout.close()
            except Exception:
                pass
        if th and th is not threading.current_thread():
            th.join(timeout=2)

    def mute(self, on=True):
        self._muted = bool(on)
        if on:
            self.stop()
            self._post("alex_state", state="muted", text="")
        else:
            self.start()

    @property
    def muted(self):
        return self._muted

    # -- barge-in: while ALEX speaks only stop words are heard --
    def _barge_frame(self, recognizer, pcm, loud):
        """Feed one frame heard during TTS. Returns the stop word when it interrupted ALEX."""
        if recognizer is None:
            return ""
        self._barge_loud = self._barge_loud or bool(loud)
        try:
            final = recognizer.AcceptWaveform(bytes(pcm))
            heard = stop_text_from_result(recognizer.Result() if final else recognizer.PartialResult())
        except Exception:
            return ""
        if final:
            was_loud, self._barge_loud = self._barge_loud, False
        else:
            was_loud = self._barge_loud
        if not heard or not was_loud or time.time() - self._barge_at < BARGE_HOLD_S:
            return ""
        self._barge_loud = False
        try:
            recognizer.Reset()
        except Exception:
            pass
        self._barge(heard)
        return heard

    def _barge(self, heard):
        self._barge_at = time.time()
        self.barge_ins += 1
        voice.stop()                       # local player (if any) stops at once
        self._say("alex wait")             # Face owns the speaker: it stops and shows "listening"
        self.awake_until = time.time() + AWAKE_S
        self._post("transcript", text=heard, final=True, recognition="barge_in")
        self._post("alex_state", state="listening", text="")

    # -- capture loop --
    def _loop(self, proc):
        cfg = _settings()
        self._cfg = cfg
        det = ClapDetector(cfg.get("clap_count") or 3)
        wake_recognizer = make_wake_recognizer(cfg)
        stop_recognizer = make_stop_recognizer(cfg)
        rms = make_rms()
        cond = Conditioner(cfg.get("mic_highpass_hz", HIGHPASS_HZ), cfg.get("mic_agc", True))
        buf = bytearray(FRAME_BYTES)
        view = memoryview(buf)
        ring = bytearray(FRAME_BYTES * PREROLL_FRAMES)   # ~0.8 s pre-roll
        ring_i = 0
        rec = None                                   # bytearray while recording a command
        rec_start = 0.0
        speech_seen = False
        quiet = 0
        trigger = ""
        stream = proc.stdout
        tts_check = 0.0
        tts_active = False
        while not self._stop.is_set():
            got = 0
            while got < FRAME_BYTES:
                n = stream.readinto(view[got:])
                if not n:
                    return
                got += n
            filt, lev = cond.process(buf)             # filt: detector level; lev: levelled audio for Vosk
            now = time.monotonic()
            if now >= tts_check:
                playing = voice.playback_active()
                tts_check = now + 0.1
                if playing and not tts_active:
                    det.reset_activity()
                    if wake_recognizer is not None:
                        wake_recognizer.Reset()
                    if stop_recognizer is not None:
                        stop_recognizer.Reset()
                    self._barge_loud = False
                if tts_active and not playing:
                    # ALEX just finished speaking: its reply is "the last message", so the user may answer or
                    # follow up without saying "Alex" again (one follow-up per reply; FOLLOW_S window).
                    self._prev_named, self._prev_named_at = True, time.time()
                    if self._browser_route():
                        threading.Thread(target=ask_home_to_listen, daemon=True).start()
                tts_active = playing
            if tts_active:
                # Barge-in: keep reading the mic, but only a loud stop word counts.
                rec = None
                ring_i = 0
                if self._barge_frame(stop_recognizer, lev, rms(filt) >= max(det.floor, MIN_FLOOR) * BARGE_RATIO):
                    tts_check = 0.0                 # re-read playback state on the next frame
                continue
            self._recent.append(bytes(lev))
            if wake_recognizer is not None:
                try:
                    heard = stream_wake_text(wake_recognizer, lev)
                    if heard:
                        self._on_stream_wake(heard)
                except Exception as exc:
                    print(f"alex ears: wake stream failed: {exc}", file=sys.stderr)
                    wake_recognizer = None
            r = rms(filt)
            if self.on_frame_rms:
                self.on_frame_rms(r)
            slot = (ring_i % PREROLL_FRAMES) * FRAME_BYTES
            ring[slot:slot + FRAME_BYTES] = lev
            ring_i += 1
            events = det.feed(r)
            self.floor = det.floor
            started_now = False
            for kind, val in events:
                if kind == "wake_claps":
                    threading.Thread(target=self._wake_by_claps, daemon=True).start()
                if kind == "clap":
                    self.claps += 1
                    self._post("clap", count=val)           # counted only; waking needs "wake_claps"
                if rec is None and self._stt_ready(cfg) and kind == "speech":
                    # pre-roll for speech bursts: start from the oldest ring slot
                    if kind == "speech":
                        k = min(ring_i, PREROLL_FRAMES)
                        order = [(ring_i - k + j) % PREROLL_FRAMES for j in range(k)]
                        rec = bytearray(b"".join(bytes(ring[o * FRAME_BYTES:(o + 1) * FRAME_BYTES]) for o in order))
                    else:
                        rec = bytearray()
                    rec_start, speech_seen, quiet, trigger = time.time(), kind == "speech", 0, kind
                    started_now = kind == "speech"       # pre-roll already holds this frame
                    if time.time() < self.awake_until:
                        self._post("alex_state", state="listening", text="")
            if rec is not None:
                if not started_now:
                    rec += lev
                if len(rec) < FRAME_BYTES * 15 and trigger == "clap":
                    pass                                  # let the clap itself die away first
                elif det.floor and r >= det.floor * SPEECH_RATIO:
                    speech_seen, quiet = True, 0
                else:
                    quiet += 1
                done = time.time() - rec_start >= RECORD_MAX_S or (speech_seen and quiet >= 30)
                if done:
                    pcm, rec = rec, None
                    if wake_recognizer is not None:
                        try:
                            heard = finish_wake_text(wake_recognizer)
                            if heard:
                                self._on_stream_wake(heard)
                        except Exception as exc:
                            print(f"alex ears: wake flush failed: {exc}", file=sys.stderr)
                        wake_recognizer = make_wake_recognizer(cfg)
                    threading.Thread(target=self._handle, args=(bytes(pcm), trigger, cfg, rec_start), daemon=True).start()

    @staticmethod
    def _stt_ready(cfg):
        if cfg.get("stt_engine") == "vosk":
            vendor = os.path.join(paths.alex_dir(), "vendor")
            return bool(cfg.get("vosk_model") and os.path.isdir(cfg["vosk_model"]) and
                        (os.path.isfile(os.path.join(vendor, "vosk", "__init__.py")) or
                         importlib.util.find_spec("vosk")))
        return bool(cfg.get("stt_engine") == "whisper" and cfg.get("whisper_bin") and cfg.get("whisper_model")
                    and os.path.exists(cfg["whisper_bin"]) and os.path.exists(cfg["whisper_model"]))

    def _handle(self, pcm, trigger, cfg, rec_start=None):
        if voice.playback_active():
            return
        if time.time() < self.awake_until and not self._home_handles():
            self._post("alex_state", state="thinking", text="")
        text = self._transcribe(pcm, cfg)
        if voice.playback_active():
            return
        if not text:
            if rec_start and rec_start <= self._wake_heard_at and not self._home_handles():
                self._take_wake("", rec_start, time.time())
                return
            self._post("alex_state", state="waiting" if time.time() < self.awake_until else "idle", text="")
            return
        browser = self._browser_route()
        if browser and (self._cfg or {}).get("home_listens", True):
            # Home is open and its Chrome speech listens all the time (name rule applied there): stay out.
            self._post("alex_state", state="idle", text="")
            return
        if self._take_wake(text, rec_start, time.time()):
            return
        if not self.is_awake():
            self._post("alex_state", state="idle", text="")       # asleep: the rest is just talk in the room
            return
        if rec_start and rec_start <= self._screen_sent_at:
            return                          # a screen command already went out for this sentence
        if not browser:
            self._awake_line(text, rec_start)
            return
        if browser and not re.search(r"\b(?:alex|alec|aleks|alix)\b", text, re.I):
            # Home is open: Chrome's speech hears requests and answers. The small offline model only
            # listens for the name, so its (often wrong) guesses are neither shown nor acted on.
            self._post("alex_state", state="idle", text="")
            return
        if not browser:
            self._post("transcript", text=text, final=True)
        now = time.time()
        matched, command = match_wake(text, [])          # awake: "Alex ..." takes attention
        wake = bool(matched)
        stream_woke_this_utterance = bool(rec_start and rec_start <= self._stream_wake_at <= now)
        if wake:
            self.awake_until = now + AWAKE_S
            from . import nav
            if not stream_woke_this_utterance:
                self._handle_wake_at = now
                if not nav.screen_for(command):          # Face moves the window itself for screen words
                    self._launch_home()
            # Waking already opens Home and runs its one widget pass. Do not
            # forward an extra "open up" to the model or run widgets twice.
            if re.fullmatch(r"(?i)(?:open up|wake up)[.!? ]*", command):
                command = ""
        elif stream_woke_this_utterance:
            # A short "Alex" can become "hello" in the general transcript.
            # Keep a real request that followed Alex, but drop stray syllables.
            if intentional_voice_command(text):
                matched, command = True, text
            else:
                self._post("alex_state", state="idle", text="")
                return
        elif self._prev_named and now - self._prev_named_at <= FOLLOW_S:
            # A new job needs "Alex" in THIS utterance or the one just before it.
            if intentional_voice_command(text):
                matched, command = True, text
            else:
                self._post("alex_state", state="idle", text="")
                self._prev_named = False
                return
        elif ANSWER_WORDS.fullmatch(text.strip(" .,!?").lower()):
            matched, command = True, text.strip(" .,!?")   # yes/no to a question ALEX asked is not a new job
        if (wake or matched) and self._browser_route():
            from . import intents
            res = intents.route(command, brain_enabled=False) if command else {}
            sure = command and res.get("kind") in ("ui", "skill") and float(res.get("confidence", 1.0)) >= 0.8
            if wake and not sure:
                # "Alex" (+ an unclear tail): Home's browser speech takes the actual request.
                self._prev_named, self._prev_named_at = True, now
                self._post("alex_state", state="listening", text="")
                ask_home_to_listen()
                return
            if not wake:
                # A follow-up without the name: Home is already listening with the better recogniser.
                self._post("alex_state", state="idle", text="")
                return
        named = bool(wake or stream_woke_this_utterance)
        self._prev_named, self._prev_named_at = named, (now if named else self._prev_named_at)
        if wake or matched:
            if command and not intentional_voice_command(command, directed=wake):
                self._post("alex_state", state="idle", text="")
                return
            self._post("alex_state", state="listening" if not command else "thinking", text=command)
            if command:
                from . import intents
                if intents.skill(command) == {"kind": "skill", "skill": "sleep"}:
                    self.awake_until = 0.0          # "Alex, sleep": a bare "Alex" no longer takes attention
                self._say(command)
        else:
            self._post("alex_state", state="idle", text="")


def mute_is_stale(cfg):
    """A mute from an earlier local day is stale: muted and muted_at missing or not today."""
    try:
        from troupe.alex import settings
        return bool(settings.mute_is_stale(cfg))
    except (ImportError, AttributeError):       # settings.py without the helper: same rule locally
        pass
    if not cfg.get("muted"):
        return False
    return str(cfg.get("muted_at") or "")[:10] != time.strftime("%Y-%m-%d")


def clear_stale_mute(cfg):
    """Unmute a mute left from a previous day. True when it was cleared."""
    if not mute_is_stale(cfg):
        return False
    try:
        from troupe.alex import settings
        settings.set_value("muted", False)
    except Exception as exc:
        print(f"alex ears: could not clear stale mute: {exc}", file=sys.stderr)
        return False
    post_event("alex_state", state="idle", text="Microphone back on")
    return True


def run(argv=None):
    """`troupe alex ears [--smoke SECONDS]`: run the listener (Ctrl-C to quit)."""
    argv = list(argv or [])
    smoke = None
    if "--smoke" in argv:
        smoke = float(argv[argv.index("--smoke") + 1])
    cfg = _settings()
    if smoke is None and not cfg.get("ears_enabled"):
        print("alex ears: disabled (set ears_enabled in ~/.troupe/alex/settings.json)")
        return 1
    if smoke is None and not Ears._stt_ready(cfg):
        print("alex ears: local speech recogniser is not configured")
        return 1
    if smoke is not None:
        posted = []
        ears = Ears(poster=lambda kind, **f: posted.append(kind), say=lambda t: None)
        t0, c0 = time.process_time(), time.time()
        if not ears.start():
            print("alex ears: no capture device/command - " + osal.mic_capture_hint())
            return 1
        time.sleep(smoke)
        ears.stop()
        cpu = 100.0 * (time.process_time() - t0) / max(1e-9, time.time() - c0)
        print(f"floor={ears.floor:.1f} claps={ears.claps} cpu={cpu:.1f}%")
        return 0
    from . import cli
    ears = Ears(wake=cli.home)
    mute_logged = no_capture_logged = False
    try:
        while True:
            cfg = _settings()
            if clear_stale_mute(cfg):               # service start, and every date change
                cfg = dict(cfg, muted=False)
                mute_logged = False
            if cfg.get("muted") and not mute_logged:
                print("alex ears: microphone muted (stays off until unmuted or the day changes)", file=sys.stderr)
                mute_logged = True
            elif not cfg.get("muted"):
                mute_logged = False
            paused = bool(cfg.get("muted") or call_active(ears._proc.pid if ears._proc else None) or screen_locked())
            if paused:
                if ears.awake_until or ears._thread:        # a call or a locked screen puts ALEX to sleep
                    ears.awake_until = 0.0
                    _post(FACE_DOZE_URL, {})
                if ears._thread:
                    ears.stop()
                    # Not "muted": Home treats that as the user's Mute button. Offline listener only.
                    post_event("alex_state", state="idle", text="Offline listener paused (mic in use or screen locked)")
            elif not ears._thread or not ears._thread.is_alive():
                if not ears.start() and not no_capture_logged and not capture_command(cfg):
                    print("alex ears: no microphone capture tool on this machine; " + osal.mic_capture_hint() +
                          ". Home's browser speech still works.", file=sys.stderr)
                    no_capture_logged = True
            time.sleep(2)
    except KeyboardInterrupt:
        ears.stop()
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
