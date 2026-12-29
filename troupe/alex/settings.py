"""A.L.E.X switches in ~/.troupe/alex/settings.json. Everything defaults OFF / empty. Stdlib only.

API: load() -> dict, save(dict), get(key), is_on(feature) -> bool. Unknown keys in the file are preserved.

Consent: anything that controls the machine (start at login, microphone, voice output, stopping processes,
launching agent sessions, editing ALEX's own code, mail) has a `consent_*` key that defaults to False and is set
only by `alex setup` (troupe/setup.py), with a timestamp in `consent_log`. `consented(cfg, what)` is the one check;
features whose consent is No stay off and tools answer OFF_HINT.
"""
import copy
import json
import os
import tempfile
import time

from .. import osal, paths

DEFAULTS = {
    "name": "", "user_title": "", "currency": "", "city": "", "lat": None, "lon": None, "weather_country_code": "",
    "stt_engine": "browser", "whisper_bin": "", "whisper_model": "", "vosk_model": "",
    "tts_engine": "auto", "piper_bin": "", "piper_voice": "", "piper_speaker": 0,
    "piper_length_scale": 0.82,
    "kitten_python": "", "kitten_model_dir": "", "kitten_voice": "bruno", "kitten_speed": 1.1,
    "speech_rate": 0, "speech_pitch": 0, "speech_voice_type": "",
    "ears_enabled": False, "brain_enabled": False, "weather_enabled": False, "news_enabled": False,
    "muted": False, "muted_at": "",
    "mail_route": "off", "daily_token_cap": 0, "max_ai_workers": 3, "troupe_ram_cap_mb": 3072,
    "voice_engine": "browser", "provider": "auto", "model": "", "front_model": "haiku", "heavy_model": "opus", "api_base_url": "", "large_run_threshold_tokens": 20000,
    "big_work_tokens": 100000, "agent_bash_without_tap": False,
    "wake_phrases": ["alex", "good morning alex wake up"], "clap_count": 3,
    "clap_requires_alex": True,
    "news_feeds": ["hn"], "greet_on": ["boot", "new_day", "open_up"],
    # consent (all default No; only `alex setup` changes them)
    "consent_autostart": False, "consent_mic": False, "consent_voice": False, "consent_control_stop": False,
    "consent_launch_agents": False, "consent_self_edit": False, "consent_mail": False,
    "consent_hands_on": False, "consent_sessions": False, "consent_desktop": False,
    "consent_log": {}, "setup_done_at": "",
}
# what -> consent key. `consented(cfg, what)` is the single gate every feature checks.
CONSENTS = {
    "autostart": "consent_autostart",          # start ALEX at login
    "mic": "consent_mic",                      # microphone listening (ears)
    "voice": "consent_voice",                  # ALEX speaks out loud
    "control_stop": "consent_control_stop",    # Control Room may stop/pause processes
    "launch_agents": "consent_launch_agents",  # ALEX may start Claude Code / agent sessions, jobs, trackers
    "self_edit": "consent_self_edit",          # build_feature: ALEX edits its own code
    "mail": "consent_mail",                    # read-only mail access
    "hands_on": "consent_hands_on",            # ALEX reads/edits files and runs commands itself (rails.py guards it)
    "sessions": "consent_sessions",            # hooks in Claude Code: see every session, leave messages for one
    "desktop": "consent_desktop",              # look at, click and type in simple desktop apps (Linux X11)
}
OFF_HINT = "off \u2014 enable with `alex setup`"
CHOICES = {
    "stt_engine": ("browser", "whisper", "vosk"),
    "tts_engine": ("auto", "spd-say", "say", "sapi", "piper", "kitten"),
    "kitten_voice": ("bella", "jasper", "luna", "bruno", "rosie", "hugo", "kiki", "leo"),
    "speech_voice_type": ("", "male1", "male2", "male3", "female1", "female2", "female3", "child_male", "child_female"),
    "mail_route": ("off", "m365_connector", "graph"),
    "provider": ("auto", "claude", "gemini", "codex", "openai_api", "anthropic_api", "gemini_api", "compatible_api"),
}
FEATURES = ("ears", "brain", "weather", "news")


class InvalidSetting(ValueError):
    pass


def settings_path():
    return os.path.join(paths.alex_dir(), "settings.json")


def _read_raw():
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load():
    """Defaults overlaid with the file; unknown keys kept. Values of the wrong type fall back to the default."""
    data = copy.deepcopy(DEFAULTS)
    for key, val in _read_raw().items():
        if key in DEFAULTS:
            try:
                val = coerce(key, val)
            except InvalidSetting:
                continue
        data[key] = val
    return _apply_consent(data)


def _apply_consent(data):
    """Effective values: a feature whose permission is No reads as off everywhere (ears, mail)."""
    if data.get("consent_mic") is not True:
        data["ears_enabled"] = False
    if data.get("consent_mail") is not True:
        data["mail_route"] = "off"
    return data


def save(data):
    """Atomic write (temp file + rename)."""
    path = settings_path()
    fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        osal.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get(key):
    return load().get(key)


def consented(cfg, what):
    """True only when the user said yes to `what` (a CONSENTS name or a consent_* key) in `alex setup`."""
    cfg = load() if cfg is None else cfg
    key = CONSENTS.get(what, what)
    return cfg.get(key) is True


def off_reason(what, cfg=None):
    """None when `what` is consented, else the standard answer a tool gives."""
    return None if consented(cfg, what) else f"{what.replace('_', ' ')} is {OFF_HINT}"


def is_on(feature):
    """is_on('ears') -> ears_enabled and mic consent; mail -> route chosen and mail consent."""
    data = load()
    if feature == "mail":
        return data.get("mail_route", "off") != "off" and consented(data, "mail")
    if feature == "ears" and not consented(data, "mic"):
        return False
    return bool(data.get(feature + "_enabled", data.get(feature, False)) is True)


def address(cfg=None):
    """How ALEX addresses the user: '<title> <name>' (e.g. 'Dr. Rao'), or '' when not set (neutral)."""
    cfg = load() if cfg is None else cfg
    return " ".join(p for p in (str(cfg.get("user_title") or "").strip(), str(cfg.get("name") or "").strip()) if p)


def addressed(text, cfg=None):
    """'Sam, <text>' when a name is set, else the text with a capital first letter."""
    who = address(cfg)
    text = str(text or "")
    if who:
        return f"{who}, {text[:1].lower() + text[1:] if text[:2] != text[:2].upper() else text}"
    return text[:1].upper() + text[1:]


def who(cfg=None):
    """Third-person name for prompts: the configured address, else 'the user'."""
    return address(cfg) or "the user"


def _bool(val):
    if isinstance(val, bool):
        return val
    low = str(val).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise InvalidSetting(f"expected on/off, got {val!r}")


def _list(val):
    if isinstance(val, (list, tuple)):
        items = [str(v).strip() for v in val]
    else:
        text = str(val).strip()
        if text.startswith("["):
            try:
                items = [str(v).strip() for v in json.loads(text)]
            except ValueError:
                raise InvalidSetting(f"bad list {val!r}")
        else:
            items = [v.strip() for v in text.split(",")]
    return [v for v in items if v]


def coerce(key, val):
    """Validate and convert `val` for a known key; raises InvalidSetting."""
    if key not in DEFAULTS:
        raise InvalidSetting(f"unknown key {key!r}; known: {', '.join(DEFAULTS)}")
    default = DEFAULTS[key]
    if key in CHOICES:
        val = str(val).strip().lower()
        if val not in CHOICES[key]:
            raise InvalidSetting(f"{key} must be one of {', '.join(CHOICES[key])}")
        return val
    if key in ("lat", "lon"):
        if val is None or str(val).strip().lower() in ("", "null", "none"):
            return None
        try:
            num = float(val)
        except (TypeError, ValueError):
            raise InvalidSetting(f"{key} must be a number")
        if abs(num) > (90 if key == "lat" else 180):
            raise InvalidSetting(f"{key} out of range")
        return num
    if key in ("piper_length_scale", "kitten_speed"):
        try:
            num = float(val)
        except (TypeError, ValueError):
            raise InvalidSetting(f"{key} must be a number")
        low = 0.6 if key == "piper_length_scale" else 0.8
        if not low <= num <= 1.4:
            raise InvalidSetting(f"{key} must be between {low} and 1.4")
        return num
    if key == "currency":
        code = str(val).strip().upper()
        if code and (len(code) != 3 or not code.isalpha()):
            raise InvalidSetting("currency must be a three-letter code such as USD, EUR, INR, or blank")
        return code
    if key == "weather_country_code":
        code = str(val).strip().upper()
        if code and (len(code) != 2 or not code.isalpha()):
            raise InvalidSetting("weather_country_code must be a two-letter country code or blank")
        return code
    if isinstance(default, bool):
        return _bool(val)
    if isinstance(default, int):
        if isinstance(val, bool):
            raise InvalidSetting(f"{key} must be an integer")
        try:
            num = int(str(val).strip())
        except ValueError:
            raise InvalidSetting(f"{key} must be an integer")
        if key in ("speech_rate", "speech_pitch"):
            if not -100 <= num <= 100:
                raise InvalidSetting(f"{key} must be between -100 and 100")
            return num
        if num < 0 or (key in ("max_ai_workers", "clap_count", "troupe_ram_cap_mb") and num < 1):
            raise InvalidSetting(f"{key} is too small")
        return num
    if isinstance(default, dict):
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except ValueError:
                raise InvalidSetting(f"{key} must be a JSON object")
        if not isinstance(val, dict):
            raise InvalidSetting(f"{key} must be an object")
        return dict(val)
    if isinstance(default, list):
        items = _list(val)
        if key in ("wake_phrases", "greet_on") and not items:
            raise InvalidSetting(f"{key} needs at least one value")
        return items
    return str(val).strip()


def stamp_mute(data):
    """Keep muted_at in step with muted: local date when muted, cleared otherwise (mutates and returns `data`)."""
    if data.get("muted") is True:
        if not data.get("muted_at"):
            data["muted_at"] = time.strftime("%Y-%m-%d")
    else:
        data["muted_at"] = ""
    return data


def mute_is_stale(cfg, today=None):
    """True when the mic is muted but the mute was not set today (or has no date): safe to auto-clear."""
    cfg = cfg or {}
    if cfg.get("muted") is not True:
        return False
    return str(cfg.get("muted_at") or "") != (today or time.strftime("%Y-%m-%d"))


CONSENT_GATED = {"ears_enabled": "mic", "mail_route": "mail"}


def set_value(key, val):
    """Validate, write one key (other keys, including unknown ones, preserved). Returns the stored value.
    Consent keys can only be changed by `alex setup`; switching on a consent-gated feature without consent fails."""
    if key.startswith("consent_") or key in ("setup_done_at",):
        raise InvalidSetting(f"{key} is a permission; change it with `alex setup`")
    new = coerce(key, val)
    gate = CONSENT_GATED.get(key)
    if gate and new not in (False, "off") and not consented(None, gate):
        raise InvalidSetting(f"{key} needs your permission first ({gate}): run `alex setup`")
    data = _read_raw()
    data[key] = new
    if key == "muted":
        data["muted_at"] = ""
        stamp_mute(data)
    save(data)
    return new
