"""A.L.E.X voice out: speak() and the greeting rules. Stdlib only.

speak() never blocks: one utterance at a time, the newest wins (the old one is cut off).
Synthesized audio is never written to disk. Kitten and Piper stream PCM to the local player.
"""
import datetime
import json
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import wave

from troupe import osal, paths

_lock = threading.Lock()
_procs = []
_active_token = None
_active_engine = None
_kitten_daemon = None


def _marker_path():
    return os.path.join(paths.alex_dir(), "voice_playing.json")


def _mark_playing(token, text):
    """Tell the separate ears process to ignore ALEX's own speaker output."""
    path = _marker_path()
    timeout = max(8.0, min(45.0, len(text) / 8.0 + 8.0))
    fd, tmp = tempfile.mkstemp(prefix=".voice-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"token": token, "until": time.time() + timeout}, fh)
        osal.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def playback_active():
    """A stale marker expires even if the Face process exits during speech."""
    try:
        with open(_marker_path(), encoding="utf-8") as fh:
            return float(json.load(fh).get("until") or 0) > time.time()
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _clear_playing(token):
    path = _marker_path()
    try:
        with open(path, encoding="utf-8") as fh:
            ours = json.load(fh).get("token") == token
        if ours:                        # closed first: Windows will not delete an open file
            os.unlink(path)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _watch_playback(proc, token, text="", synth=None, fallback=None):
    global _active_token, _active_engine
    try:
        while proc.poll() is None:
            # Long guide readings can outlast the initial echo-suppression marker.
            with _lock:
                if _active_token == token:
                    _mark_playing(token, text)
            time.sleep(2.0)
        proc.wait()
        synth_code = synth.wait() if synth else 0
    except Exception:
        synth_code = 1
    if synth_code and fallback:
        with _lock:
            if _active_token == token:
                _stop_current()
                try:
                    _start_pipeline(fallback, text, token)
                    return
                except (OSError, ValueError, BrokenPipeError):
                    pass
    time.sleep(1.0)  # speaker echo can trail the player process
    with _lock:
        if _active_token == token:
            _active_token = None
            _active_engine = None
            _clear_playing(token)


def _settings():
    try:
        from troupe.alex import settings  # lazy: owned by another module
        return settings.load() or {}
    except Exception:
        return {}


def _stop_current():
    for p in _procs:
        try:
            if p.poll() is None:
                p.terminate()
        except Exception:
            pass
    del _procs[:]


def _piper_cmds(cfg):
    binary = cfg.get("piper_bin") or shutil.which("piper") or ""
    voice = cfg.get("piper_voice") or ""
    if cfg.get("tts_engine") in ("piper", "auto") and binary and voice \
            and os.path.exists(binary) and os.path.exists(voice):
        rate = 22050
        try:
            with open(voice + ".json", encoding="utf-8") as fh:
                rate = int((json.load(fh).get("audio") or {}).get("sample_rate") or rate)
            if not 8000 <= rate <= 48000:
                rate = 22050
        except (OSError, ValueError, TypeError):
            pass
        player = osal.pcm_player_cmd(rate)      # paplay/aplay (Linux), sox play / ffplay (macOS, Windows)
        if not player:
            return None
        cmd = [binary, "-m", voice, "--output-raw"]
        try:
            length_scale = float(cfg.get("piper_length_scale", 0.82))
        except (TypeError, ValueError):
            length_scale = 0.82
        cmd += ["--length-scale", str(min(1.4, max(0.6, length_scale))),
                "--sentence-silence", "0.05"]
        if cfg.get("piper_speaker"):
            cmd += ["--speaker", str(cfg["piper_speaker"])]
        return cmd, player
    return None


def _kitten_cmds(cfg):
    if cfg.get("tts_engine") not in ("kitten", "auto"):
        return None
    python = cfg.get("kitten_python") or ""
    model_dir = cfg.get("kitten_model_dir") or ""
    if not (os.path.isfile(python) and os.path.isfile(os.path.join(model_dir, "config.json"))
            and os.path.isfile(os.path.join(model_dir, "kitten_tts_micro_v0_8.onnx"))
            and os.path.isfile(os.path.join(model_dir, "voices.npz"))):
        return None
    player = osal.pcm_player_cmd(24000)
    if not player:
        return None
    voice = str(cfg.get("kitten_voice") or "bruno").title()
    speed = str(cfg.get("kitten_speed") or 1.1)
    worker = os.path.join(os.path.dirname(__file__), "kitten_worker.py")
    return [python, worker, model_dir, voice, speed], player


def _system_cmd(cfg, text):
    """OS speech engine argv: the configured spd-say | say | sapi, else the best one this OS has (osal)."""
    engine = cfg.get("tts_engine")
    kw = dict(voice_type=cfg.get("speech_voice_type"), pitch=cfg.get("speech_pitch"))
    rate = cfg.get("speech_rate") or 0
    cmd = osal.speak_cmd(text, rate, engine, **kw) if engine in ("spd-say", "say", "sapi") else None
    return cmd or osal.speak_cmd(text, rate, None, **kw)


_kitten_spare = None          # a second warm model: a stop/interrupt swaps it in instead of a 2 s cold start
_kitten_cmd = None


def _kill_kitten():
    global _kitten_daemon
    daemon = _kitten_daemon
    _kitten_daemon = None
    if daemon:
        proc = daemon["proc"]
        if proc.poll() is None:
            proc.terminate()
        threading.Thread(target=proc.wait, daemon=True).start()
    if _kitten_cmd and not shutting_down:
        _spawn_spare()


def _spawn_spare():
    global _kitten_spare
    if _kitten_spare and _kitten_spare["proc"].poll() is None:
        return
    try:
        _kitten_spare = _start_daemon(_kitten_cmd)
    except OSError:
        _kitten_spare = None


def _ensure_kitten(commands):
    """Keep one local model process warm (plus a warm spare); only Face uses these processes."""
    global _kitten_daemon, _kitten_spare, _kitten_cmd
    _kitten_cmd = commands[0]
    if _kitten_daemon and _kitten_daemon["proc"].poll() is None:
        return _kitten_daemon
    _kill_kitten()
    spare, _kitten_spare = _kitten_spare, None
    if spare and spare["proc"].poll() is None:
        _kitten_daemon = spare
    else:
        _kitten_daemon = _start_daemon(_kitten_cmd)
    _spawn_spare()
    return _kitten_daemon


def _start_daemon(cmd):
    proc = subprocess.Popen(cmd[:2] + ["--serve"] + cmd[2:],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            **osal.no_window_kwargs())
    daemon = {"proc": proc, "ready": threading.Event(), "ok": False}

    def wait_ready():
        try:
            daemon["ok"] = proc.stdout.readline() == b"READY\n"
        except (OSError, ValueError):
            daemon["ok"] = False
        daemon["ready"].set()

    threading.Thread(target=wait_ready, daemon=True).start()
    return daemon


shutting_down = False


def warmup():
    """Load the selected offline model in the background when Face starts."""
    cfg = _settings()
    commands = _kitten_cmds(cfg)
    if not commands:
        return False
    with _lock:
        try:
            _ensure_kitten(commands)
            return True
        except OSError:
            return False


def _read_exact(stream, count):
    data = bytearray()
    while len(data) < count:
        block = stream.read(count - len(data))
        if not block:
            raise EOFError("Kitten worker stopped during speech")
        data.extend(block)
    return data


def _relay_kitten(daemon, player, token, text, fallback):
    global _active_token, _active_engine
    sent = 0
    try:
        if not daemon["ready"].wait(12) or not daemon["ok"]:
            raise RuntimeError("Kitten worker did not become ready")
        proc = daemon["proc"]
        with _lock:
            if _active_token != token:
                return
            proc.stdin.write((json.dumps({"text": text}) + "\n").encode("utf-8"))
            proc.stdin.flush()
        while True:
            size = struct.unpack("<I", _read_exact(proc.stdout, 4))[0]
            if size == 0:
                break
            if size > 20_000_000:
                raise ValueError("Kitten worker sent an invalid audio frame")
            block = _read_exact(proc.stdout, size)
            player.stdin.write(block)
            sent += len(block)
            with _lock:
                if _active_token == token:
                    _mark_playing(token, text)
        player.stdin.close()
        player.wait()
    except (OSError, ValueError, EOFError, RuntimeError, BrokenPipeError):
        with _lock:
            if _active_token == token:
                _stop_current()
                _kill_kitten()
                if sent == 0 and fallback:
                    try:
                        _start_pipeline(fallback, text, token)
                        return
                    except (OSError, ValueError, BrokenPipeError):
                        pass
                _active_token = None
                _active_engine = None
                _clear_playing(token)
        return
    time.sleep(1.0)  # speaker echo can trail the player process
    with _lock:
        if _active_token == token:
            _active_token = None
            _active_engine = None
            _clear_playing(token)


def _start_kitten(commands, text, token, fallback):
    global _active_token, _active_engine
    daemon = _ensure_kitten(commands)
    player = subprocess.Popen(commands[1], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              **osal.no_window_kwargs())
    _procs.append(player)
    _active_token = token
    _active_engine = "kitten"
    _mark_playing(token, text)
    threading.Thread(target=_relay_kitten,
                     args=(daemon, player, token, text, fallback), daemon=True).start()


def available():
    cfg = _settings()
    return bool(_kitten_cmds(cfg) or _piper_cmds(cfg) or osal.speech_engines())


def _start_pipeline(commands, text, token, fallback=None):
    global _active_token, _active_engine
    _mark_playing(token, text)
    p1 = subprocess.Popen(commands[0], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, **osal.no_window_kwargs())
    try:
        p2 = subprocess.Popen(commands[1], stdin=p1.stdout, stderr=subprocess.DEVNULL,
                              **osal.no_window_kwargs())
    except Exception:
        p1.terminate()
        raise
    p1.stdout.close()
    _procs.extend([p1, p2])
    _active_token = token
    _active_engine = "piper"
    try:
        p1.stdin.write(text.encode("utf-8"))
        p1.stdin.close()
    except Exception:
        _stop_current()
        _active_token = None
        _active_engine = None
        _clear_playing(token)
        raise
    threading.Thread(target=_watch_playback,
                     args=(p2, token, text, p1, fallback), daemon=True).start()


def _fallback_piper(cfg):
    return _piper_cmds({**cfg, "tts_engine": "piper"})


def synthesize(text, timeout=20.0):
    """Text -> raw 24 kHz mono s16 PCM from the warm Kitten model (no speaker). Home plays it in the browser,
    where Chrome's echo cancellation can remove ALEX's own voice from the mic. Returns b"" if unavailable."""
    text = (text or "").strip()
    cfg = _settings()
    cmds = _kitten_cmds(cfg)
    if not text or not cmds:
        return b""
    with _synth_lock:
        with _lock:
            daemon = _ensure_kitten(cmds)
        if not daemon["ready"].wait(12) or not daemon["ok"]:
            return b""
        proc = daemon["proc"]
        out = bytearray()
        try:
            proc.stdin.write((json.dumps({"text": text}) + "\n").encode("utf-8"))
            proc.stdin.flush()
            deadline = time.time() + timeout
            while time.time() < deadline:
                size = struct.unpack("<I", _read_exact(proc.stdout, 4))[0]
                if size == 0:
                    break
                if size > 20_000_000:
                    raise ValueError("bad frame")
                out += _read_exact(proc.stdout, size)
        except (OSError, ValueError, EOFError, BrokenPipeError):
            with _lock:
                _kill_kitten()
            return b""
        return bytes(out)


_synth_lock = threading.Lock()


def wav_bytes(pcm, rate=24000):
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def split_for_speech(text):
    """Same pieces the local worker speaks: a short first piece, then sentences."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_kw", os.path.join(os.path.dirname(__file__), "kitten_worker.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [c for c in mod.chunks(text) if c.strip()]


def stop():
    """Stop the current local utterance, including guide read-aloud."""
    global _active_token, _active_engine
    with _lock:
        _stop_current()
        if _active_engine == "kitten":
            _kill_kitten()
        if _active_token:
            _clear_playing(_active_token)
            _active_token = None
        _active_engine = None


def shutdown():
    """Release the warm models when Face stops."""
    global shutting_down, _kitten_spare
    shutting_down = True
    stop()
    with _lock:
        _kill_kitten()
        if _kitten_spare and _kitten_spare["proc"].poll() is None:
            _kitten_spare["proc"].terminate()
        _kitten_spare = None


def speak(text):
    """Say `text` aloud without blocking. Silent no-op if no engine is installed."""
    global _active_token, _active_engine
    text = (text or "").strip()
    if not text:
        return False
    cfg = _settings()
    with _lock:
        _stop_current()
        if _active_engine == "kitten":
            _kill_kitten()
        if _active_token:
            _clear_playing(_active_token)
            _active_token = None
        _active_engine = None
        token = uuid.uuid4().hex
        try:
            kitten = _kitten_cmds(cfg)
            if kitten:
                try:
                    _start_kitten(kitten, text, token, fallback=_fallback_piper(cfg))
                    return True
                except (OSError, ValueError, BrokenPipeError):
                    _stop_current()
                    _clear_playing(token)
            piper = _piper_cmds(cfg) or (_fallback_piper(cfg) if cfg.get("tts_engine") == "kitten" else None)
            if piper:
                _start_pipeline(piper, text, token)
                return True
            cmd = _system_cmd(cfg, text)
            if cmd:
                _mark_playing(token, text)
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        **osal.no_window_kwargs())
                _procs.append(proc)
                _active_token = token
                _active_engine = os.path.basename(cmd[0]).lower()
                threading.Thread(target=_watch_playback, args=(proc, token, text), daemon=True).start()
                return True
        except Exception:
            _clear_playing(token)
            _stop_current()
            _active_token = None
            _active_engine = None
    return False


# ---------- greeting rules (blueprint 3.4) ----------
def state_path():
    d = os.path.join(paths.troupe_home(), "alex")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "greet_state.json")


def _load_state():
    try:
        with open(state_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _day_key(now):
    """A day starts at 5 am: 02:00 still belongs to yesterday."""
    return (now - datetime.timedelta(hours=5)).date().isoformat()


def _full(now, data):
    name = (data.get("name") or "").strip()
    hour = now.hour
    part = "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening"
    head = f"Good {part}, {name}." if name else f"Good {part}."
    bits = []
    mails = data.get("mails")
    if isinstance(mails, int):
        bits.append(f"{mails} mail{'s' if mails != 1 else ''} need{'' if mails != 1 else 's'} you")
    temp, sky = data.get("temp"), (data.get("sky") or "").strip()
    if temp is not None and sky:
        bits.append(f"{temp}° and {sky}")
    elif temp is not None:
        bits.append(f"{temp}°")
    elif sky:
        bits.append(sky)
    agents = data.get("agents")
    if isinstance(agents, int):
        bits.append(f"{agents} agent{'s' if agents != 1 else ''} waiting on you")
    middle = (" " + ", ".join(bits) + ".") if bits else ""
    return f"{head}{middle} Briefing's up. Let's roll."


def greeting(kind, data=None):
    """Greeting text for kind boot | new_day | open_up | wake ('' when switched off in greet_on).

    boot and open_up always get the full greeting. new_day/wake get the full one only on the
    first wake of the day (after 5 am); later same-day wakes get one short line.
    data: name, mails, temp, sky, agents, now (datetime, tests), greet_on (list).
    """
    data = dict(data or {})
    now = data.get("now") or datetime.datetime.now()
    greet_on = data.get("greet_on")
    if greet_on is None:
        greet_on = _settings().get("greet_on") or ["boot", "new_day", "open_up"]
    state = _load_state()
    today = _day_key(now)
    first_today = state.get("day") != today
    if kind in ("boot", "open_up"):
        full = True
    elif kind in ("new_day", "wake"):
        full = first_today and now.hour >= 5
        if full and "new_day" not in greet_on:
            return ""
    else:
        return ""
    if kind in ("boot", "open_up") and kind not in greet_on:
        return ""
    if full:
        try:
            with open(state_path(), "w", encoding="utf-8") as fh:
                json.dump({"day": today, "kind": kind, "at": now.isoformat(timespec="seconds")}, fh)
        except OSError:
            pass
        return _full(now, data)
    name = (data.get("name") or "").strip()
    return f"Yes, {name}?" if name else "Yes?"
