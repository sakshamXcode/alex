"""`alex setup | start | stop | doctor | uninstall` - first-run wizard, login start, health check. Stdlib only.

Setup asks configuration questions (name, city, provider, model, limits, voice) and, separately, one yes/no
PERMISSION per thing that controls the machine. Every permission defaults to No, is stored as a `consent_*` key with
a timestamp in `consent_log`, and a feature whose permission is No stays off. API keys are never stored: setup only
says which environment variable to set. Re-running setup shows the current values as defaults.

Non-interactive: `--defaults` (accept every default; permissions stay as they are, No on a first run) or
`--answers file.json` ({"name": "Sam", "consent_mic": true, ...}; anything missing takes its default).
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time

from . import paths
from .alex import settings

AUTOSTART_NAME = "alex"                 # legacy combined entry; removed when setup runs
FACE_AUTOSTART_NAME = "troupe-face"     # login entry for the Face server (names shared with osal/install/uninstall)
EARS_AUTOSTART_NAME = "alex-ears"       # login entry for the wake listener (also `alex autostart on|off`)
PROVIDERS = ("claude", "gemini", "anthropic_api", "openai_api", "gemini_api", "compatible_api", "auto")
PROVIDER_HELP = {
    "claude": "Claude Code CLI (`claude`), uses your Claude login/subscription",
    "gemini": "Gemini CLI (`gemini`), uses your Gemini login",
    "anthropic_api": "Anthropic API, key in ANTHROPIC_API_KEY (pay per token)",
    "openai_api": "OpenAI API, key in OPENAI_API_KEY (pay per token)",
    "gemini_api": "Google Gemini API, key in GEMINI_API_KEY (pay per token)",
    "compatible_api": "any OpenAI-compatible endpoint (local Ollama/LM Studio or hosted), key in ALEX_API_KEY",
    "auto": "pick an installed CLI at run time (Claude Code, then Gemini CLI); never an API key",
}
# Suggested model per provider ("" = the provider's own default, or you must type one).
MODEL_SUGGEST = {"anthropic_api": "claude-sonnet-5-5"}
API_ENV = {"openai_api": "OPENAI_API_KEY", "anthropic_api": "ANTHROPIC_API_KEY",
           "gemini_api": "GEMINI_API_KEY", "compatible_api": "ALEX_API_KEY"}
SECRET_WORDS = ("key", "secret", "token_value", "password", "api_token")

# (consent key, question, what a yes switches on)
PERMISSIONS = (
    ("consent_autostart", "Start ALEX automatically when you log in (the local Face server; the wake listener too "
                          "only if you also allow the microphone)?"),
    ("consent_mic", "Let ALEX listen to your microphone for \"Alex, wake up\" (or three claps)? Audio stays on this machine."),
    ("consent_voice", "Let ALEX speak replies out loud through your speakers?"),
    ("consent_control_stop", "Let the Control Room stop or pause processes when you tap Stop/Pause (protected "
                             "system tasks are never offered)?"),
    ("consent_launch_agents", "Let ALEX start Claude Code / agent sessions, background jobs and tracker checks for "
                              "you? (They use your AI provider and its tokens; Allow prompts still reach you.)"),
    ("consent_self_edit", "Let ALEX edit its own code when you ask it for a new feature (build_feature)?"),
    ("consent_mail", "Let ALEX read your mail (read-only; drafts are never sent)?"),
    ("consent_hands_on", "Let ALEX itself read files, edit files and run commands without asking each time (Claude "
                         "Code only)? A guard refuses system settings, secrets, your off-limits folders, commit and "
                         "push, but it is a tripwire, not a sandbox."),
    ("consent_sessions", "Let ALEX see all your Claude Code sessions and pass them messages? (Adds hooks to Claude "
                         "Code's settings.json and keeps recent edits in ALEX's folder for the Live screen.)"),
    ("consent_desktop", "Let ALEX look at, click and type in simple desktop apps such as the calculator or a text "
                        "editor (Linux with X11 only; never browsers, terminals, mail or sign-in windows)?"),
)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _osal():
    from . import osal
    return osal


def _os_name():
    try:
        return _osal().OS
    except Exception:
        return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


# ---------------------------------------------------------------- detection
def detect_providers(env=None):
    """{provider: (available, how)} without revealing any key."""
    env = os.environ if env is None else env
    try:
        from .face.claude_chat import find_claude
        claude = bool(find_claude())
    except Exception:
        claude = bool(shutil.which("claude"))
    found = {"claude": (claude, "found `claude`" if claude else "`claude` not found (install Claude Code, then run "
                                                                   "`claude` once to log in)"),
             "gemini": (bool(shutil.which("gemini")), "found `gemini`" if shutil.which("gemini") else
                        "`gemini` not found")}
    for prov, var in API_ENV.items():
        ok = bool(env.get(var))
        found[prov] = (ok, f"{var} is set" if ok else f"{var} is not set")
    found["auto"] = (found["claude"][0] or found["gemini"][0], "uses whichever CLI is installed")
    return found


def env_hint(var, os_name=None):
    """How to set an environment variable for your user on this OS (the value never goes into ALEX settings)."""
    os_name = os_name or _os_name()
    if os_name == "windows":
        return (f'PowerShell: [Environment]::SetEnvironmentVariable("{var}", "<your key>", "User")   '
                f'(or cmd: setx {var} "<your key>"), then open a new terminal')
    rc = "~/.zshrc" if os_name == "macos" else "~/.bashrc (or ~/.zshrc)"
    extra = ""
    if os_name == "linux":
        extra = (f"; for start-at-login also add `{var}=<your key>` to ~/.config/environment.d/alex.conf "
                 "(login services do not read your shell rc)")
    elif os_name == "macos":
        extra = f"; for start-at-login also run: launchctl setenv {var} <your key>"
    return f"add `export {var}=<your key>` to {rc}, then open a new terminal{extra}"


# ---------------------------------------------------------------- asking
class Asker:
    """Interactive prompts with defaults; `answers` (dict) short-circuits a question by setting key."""

    def __init__(self, answers=None, interactive=True, inp=None, out=None):
        self.answers = dict(answers or {})
        self.interactive = interactive
        self.inp = inp or input
        self.out = out or sys.stdout
        self.used = set()

    def say(self, text=""):
        print(text, file=self.out)

    def _raw(self, prompt):
        if not self.interactive:
            return ""
        try:
            return self.inp(prompt)
        except EOFError:
            self.interactive = False
            return ""

    def text(self, key, question, default="", validate=None):
        if key in self.answers:
            self.used.add(key)
            val = self.answers[key]
            return validate(val) if validate else val
        shown = f" [{default}]" if default not in ("", None) else ""
        while True:
            raw = self._raw(f"{question}{shown}: ").strip()
            if raw == "":
                return default
            if raw == "-":                        # '-' clears a value
                return ""
            if not validate:
                return raw
            try:
                return validate(raw)
            except (ValueError, settings.InvalidSetting) as exc:
                self.say(f"  {exc}")
                if not self.interactive:
                    return default

    def choice(self, key, question, options, default):
        def check(val):
            val = str(val).strip().lower()
            if val.isdigit() and 1 <= int(val) <= len(options):
                return options[int(val) - 1]
            if val not in options:
                raise ValueError(f"choose one of: {', '.join(options)}")
            return val
        return self.text(key, question, default, check)

    def yes_no(self, key, question, default=False):
        if key in self.answers:
            self.used.add(key)
            return _truthy(self.answers[key])
        hint = "Y/n" if default else "y/N"
        while True:
            raw = self._raw(f"{question} [{hint}]: ").strip().lower()
            if raw == "":
                return bool(default)
            if raw in ("y", "yes"):
                return True
            if raw in ("n", "no"):
                return False
            self.say("  please answer y or n")


def _truthy(val):
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "y", "on")


def _int(key):
    return lambda v: settings.coerce(key, v)


def _set(cfg, key, val):
    cfg[key] = settings.coerce(key, val) if key in settings.DEFAULTS else val


# ---------------------------------------------------------------- the wizard
def wizard(ask, cfg, env=None, os_name=None):
    """Ask everything; returns (new cfg, notes list). Pure apart from asking: nothing is written here."""
    cfg = dict(cfg)
    os_name = os_name or _os_name()
    notes = []
    ask.say("ALEX setup. Press Enter to keep the value in [brackets]; type - to clear a value.\n")

    ask.say("1. About you")
    _set(cfg, "name", ask.text("name", "  How should ALEX address you? (e.g. Sam, Dr. Rao; blank = no name)",
                               cfg.get("name", "")))
    old_city = cfg.get("city", "")
    _set(cfg, "city", ask.text("city", "  Your city, for the weather (blank = no weather)", old_city))
    if cfg["city"] != old_city:
        cfg["lat"] = cfg["lon"] = None            # a new city is geocoded again on the next weather check
    if cfg["city"]:
        _set(cfg, "weather_country_code", ask.text("weather_country_code",
             "  Two-letter country code for that city (e.g. US, GB, IN; blank = any)",
             cfg.get("weather_country_code", ""), _int("weather_country_code")))
    _set(cfg, "currency", ask.text("currency", "  Currency for prices ALEX finds (e.g. USD, EUR, GBP, INR; blank = local)",
                                   cfg.get("currency", ""), _int("currency")))
    _set(cfg, "weather_enabled", ask.yes_no("weather_enabled", "  Show the weather on Home (one network call when "
                                            "you open ALEX)?", bool(cfg.get("weather_enabled") or cfg.get("city"))))
    _set(cfg, "news_enabled", ask.yes_no("news_enabled", "  Show developer news headlines on Home (one network call "
                                         "when you open ALEX)?", bool(cfg.get("news_enabled"))))

    ask.say("\n2. AI provider")
    found = detect_providers(env)
    for i, prov in enumerate(PROVIDERS, 1):
        ok, how = found[prov]
        ask.say(f"  {i}. {prov:<15} {'ready  ' if ok else 'missing'}  {PROVIDER_HELP[prov]} ({how})")
    current = cfg.get("provider") or "auto"
    if current == "auto" or current not in PROVIDERS:
        current = next((p for p in ("claude", "gemini") if found[p][0]), current if current in PROVIDERS else "auto")
    provider = ask.choice("provider", "  Provider (name or number)", PROVIDERS, current)
    _set(cfg, "provider", provider)
    if provider == "compatible_api":
        _set(cfg, "api_base_url", ask.text("api_base_url", "  Base URL (https://..., or http://localhost:PORT/v1)",
                                           cfg.get("api_base_url", "")))
    if provider in API_ENV and not found[provider][0]:
        notes.append(f"{provider} needs {API_ENV[provider]} in your environment: {env_hint(API_ENV[provider], os_name)}. "
                     "ALEX never stores keys.")
    if not found.get(provider, (True,))[0] and provider not in API_ENV:
        notes.append("No AI command-line tool found: install Claude Code (`claude`) or Gemini CLI (`gemini`), or run "
                     "`alex setup` again and pick an API provider." if provider == "auto" else
                     f"{provider} is not installed yet: {found[provider][1]}.")
    if provider in ("claude", "auto"):
        _set(cfg, "front_model", ask.text("front_model", "  Fast front-desk model (haiku, sonnet, opus or a full id)",
                                          cfg.get("front_model") or "haiku"))
        _set(cfg, "heavy_model", ask.text("heavy_model", "  Model for big background jobs",
                                          cfg.get("heavy_model") or "opus"))
    else:
        suggested = cfg.get("model") or MODEL_SUGGEST.get(provider, "")
        need = provider in API_ENV
        _set(cfg, "model", ask.text("model", f"  Model id for {provider}" + (" (required for API providers)" if need
                                    else " (blank = the CLI's default)"), suggested))
        if need and not cfg["model"]:
            notes.append(f"API provider {provider} needs a model: run `alex set model <model-id>` (see your "
                         "provider's model list).")
    _set(cfg, "brain_enabled", ask.yes_no("brain_enabled", "  Turn on ALEX's AI brain now (answers questions with "
                                          "this provider; may use tokens)?",
                                          bool(cfg.get("brain_enabled")) or bool(found.get(provider, (False,))[0])))

    ask.say("\n3. Limits")
    _set(cfg, "daily_token_cap", ask.text("daily_token_cap", "  Daily token cap (0 = no cap)",
                                          cfg.get("daily_token_cap", 0), _int("daily_token_cap")))
    _set(cfg, "large_run_threshold_tokens", ask.text("large_run_threshold_tokens",
         "  Ask before any single run larger than this many input tokens",
         cfg.get("large_run_threshold_tokens", 20000), _int("large_run_threshold_tokens")))

    ask.say("\n4. Voice")
    engines = []
    try:
        engines = _osal().speech_engines()
    except Exception:
        pass
    ask.say(f"  Speech engines found here: {', '.join(engines) or 'none (Home can still use the browser voice)'}")
    _set(cfg, "tts_engine", ask.choice("tts_engine", "  Voice engine (auto picks the best one installed)",
                                       settings.CHOICES["tts_engine"], cfg.get("tts_engine") or "auto"))

    ask.say("\n5. Permissions - ALEX does none of these unless you say yes (Enter = keep the shown default)")
    for key, question in PERMISSIONS:
        old = cfg.get(key) is True
        val = ask.yes_no(key, "  " + question, old)
        cfg[key] = bool(val)
        log = dict(cfg.get("consent_log") or {})
        log[key] = {"value": bool(val), "at": _now()}
        cfg["consent_log"] = log
    # what a permission switches
    cfg["ears_enabled"] = bool(cfg["consent_mic"]) and bool(cfg.get("ears_enabled") or cfg["consent_mic"])
    if cfg["consent_mic"]:
        _set(cfg, "stt_engine", ask.choice("stt_engine", "  Speech recognition: browser (while Home is open), vosk "
                                           "or whisper (offline, need a model)", settings.CHOICES["stt_engine"],
                                           cfg.get("stt_engine") or "browser"))
        if cfg["stt_engine"] == "vosk":
            _set(cfg, "vosk_model", ask.text("vosk_model", "  Path to the Vosk model folder", cfg.get("vosk_model", "")))
        elif cfg["stt_engine"] == "whisper":
            _set(cfg, "whisper_bin", ask.text("whisper_bin", "  Path to the whisper.cpp binary", cfg.get("whisper_bin", "")))
            _set(cfg, "whisper_model", ask.text("whisper_model", "  Path to the whisper model file",
                                                cfg.get("whisper_model", "")))
        if os_name == "macos":
            notes.append("macOS: run `alex ears --smoke 3` once from Terminal so macOS asks for microphone access; "
                         "otherwise the login listener may be silently denied.")
        try:
            if not _osal().mic_capture_cmd():
                notes.append("No microphone capture tool found: " + _osal().mic_capture_hint() + ".")
        except Exception:
            pass
    if cfg["consent_mail"]:
        route = cfg.get("mail_route") if cfg.get("mail_route") not in (None, "", "off") else "m365_connector"
        _set(cfg, "mail_route", ask.choice("mail_route", "  Mail route (m365_connector, graph, or off)",
                                           settings.CHOICES["mail_route"], route))
    else:
        cfg["mail_route"] = "off"
    if not cfg["consent_voice"]:
        notes.append("Voice output is off: replies show on screen only.")
    cfg["setup_done_at"] = _now()
    return _strip_secrets(cfg), notes


def _strip_secrets(cfg):
    """Settings never hold API keys: drop any key-like entry and any value equal to a provider key in the env."""
    secrets_ = {os.environ.get(v) for v in API_ENV.values() if os.environ.get(v)}
    out = {}
    for k, v in cfg.items():
        low = k.lower()
        if k not in settings.DEFAULTS and any(w in low for w in SECRET_WORDS):
            continue
        if isinstance(v, str) and v and v in secrets_:
            continue
        out[k] = v
    return out


def apply_autostart(cfg, out=None):
    """Login start, only on a yes: the Face server ("troupe-face"), plus the wake listener ("alex-ears") when the
    microphone was also allowed. A no removes them (and any older "alex" entry). Returns one status line."""
    try:
        osal = _osal()
    except Exception as exc:
        return f"start at login: unavailable ({exc})"
    done = []
    try:
        if cfg.get("consent_autostart") is True:
            osal.autostart_install(FACE_AUTOSTART_NAME, osal.self_cmd("face", "serve", "--no-open", windowless=True),
                                   "troupe Face server for ALEX (Home, Desk, Control Room)")
            done.append("Face server on")
            if cfg.get("consent_mic") is True:
                osal.autostart_install(EARS_AUTOSTART_NAME, osal.self_cmd("alex", "ears", windowless=True),
                                       "A.L.E.X local wake listener")
                done.append("wake listener on")
            elif osal.autostart_remove(EARS_AUTOSTART_NAME):
                done.append("wake listener removed (microphone not allowed)")
            if osal.autostart_remove(AUTOSTART_NAME):
                done.append("old entry removed")
            return "start at login: " + ", ".join(done)
        for name in (FACE_AUTOSTART_NAME, EARS_AUTOSTART_NAME, AUTOSTART_NAME):
            if osal.autostart_remove(name):
                done.append(name)
    except Exception as exc:
        return f"start at login: could not change ({exc})"
    return "start at login: off" + (f" (removed {', '.join(done)})" if done else "")


def apply_sessions(cfg):
    """Add or remove ALEX's Claude Code hooks to match consent_sessions. Returns one status line."""
    from .alex import peers
    try:
        if cfg.get("consent_sessions") is True:
            peers.install()
            return "Claude Code sessions: hooks on (sessions started from now on)"
        if peers.installed():
            peers.install(remove=True)
            return "Claude Code sessions: hooks removed"
    except (OSError, ValueError) as exc:
        return f"Claude Code sessions: could not change settings.json ({exc})"
    return "Claude Code sessions: off"


def summary(cfg):
    who = settings.address(cfg) or "(neutral)"
    place = ", ".join(p for p in (cfg.get("city"), cfg.get("weather_country_code")) if p) or "-"
    lines = [f"  address      {who}", f"  city         {place}   currency {cfg.get('currency') or '-'}",
             f"  provider     {cfg.get('provider')}   model {cfg.get('model') or cfg.get('front_model') or '-'}"
             f"   brain {'on' if cfg.get('brain_enabled') else 'off'}",
             f"  limits       daily cap {cfg.get('daily_token_cap') or 'none'}, ask above "
             f"{cfg.get('large_run_threshold_tokens')} tokens",
             f"  voice        {cfg.get('tts_engine')}   weather {'on' if cfg.get('weather_enabled') else 'off'}"
             f"   news {'on' if cfg.get('news_enabled') else 'off'}", "  permissions"]
    for key, _ in PERMISSIONS:
        lines.append(f"    {key[len('consent_'):]:<14} {'YES' if cfg.get(key) else 'no'}")
    return "\n".join(lines)


def setup(argv, inp=None, out=None, env=None):
    p = argparse.ArgumentParser(prog="alex setup", description="Configure ALEX and grant (or refuse) permissions.")
    p.add_argument("--defaults", action="store_true", help="accept every default without asking")
    p.add_argument("--answers", help="JSON file of answers keyed by setting name")
    p.add_argument("--no-autostart-apply", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    out = out or sys.stdout
    problem = paths.plugin_copy_problem()
    if problem:
        print(f"alex setup: {problem}", file=sys.stderr)
        return 1
    answers = {}
    if a.answers:
        with open(a.answers, encoding="utf-8") as fh:
            answers = json.load(fh)
        if not isinstance(answers, dict):
            print("alex setup: --answers must hold a JSON object", file=sys.stderr)
            return 2
        bad = [k for k in answers if any(w in k.lower() for w in SECRET_WORDS) and k not in settings.DEFAULTS]
        for k in bad:
            print(f"alex setup: ignoring {k!r}: keys are never stored; set the environment variable instead",
                  file=out)
            answers.pop(k)
    interactive = not (a.defaults or a.answers) and (inp is not None or sys.stdin.isatty())
    ask = Asker(answers, interactive=interactive, inp=inp, out=out)
    try:
        cfg, notes = wizard(ask, settings.load(), env=env)
    except (ValueError, settings.InvalidSetting) as exc:
        print(f"alex setup: bad answer: {exc}", file=sys.stderr)
        return 2
    unknown = sorted(set(answers) - ask.used)
    if unknown:
        notes.append("Unused answers (not asked in this flow): " + ", ".join(unknown))
    settings.save(cfg)
    status = "start at login: not changed" if a.no_autostart_apply else apply_autostart(cfg, out)
    print("\nSaved " + settings.settings_path(), file=out)
    print(summary(cfg), file=out)
    print("  " + status, file=out)
    print("  " + apply_sessions(cfg), file=out)
    for n in notes:
        print("  note: " + n, file=out)
    print("\nNext: `alex start` (or `alex doctor` to check this machine). Change any answer by running "
          "`alex setup` again.", file=out)
    return 0


# ---------------------------------------------------------------- start / stop
def _ears_pid_path():
    return os.path.join(paths.alex_dir(), "ears.pid")


def _read_pid():
    try:
        with open(_ears_pid_path(), encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _ears_has_own_autostart(osal):
    """`alex autostart on` installs a separate listener login entry; never run a second listener next to it."""
    try:
        return bool(osal.autostart_status(EARS_AUTOSTART_NAME))
    except Exception:
        return False


def start(argv, out=None):
    """Face server + Home, and the listener only when the microphone was allowed. Nothing else starts."""
    out = out or sys.stdout
    login = "--login" in argv
    cfg = settings.load()
    if not cfg.get("setup_done_at"):
        print("ALEX is not set up yet: run `alex setup` first.", file=out)
        return 1
    if login and not settings.consented(cfg, "autostart"):
        print("start at login is off - enable with `alex setup`", file=out)
        return 0
    from .face import launch
    up = launch.ensure_server()
    print("Face server: " + ("running" if up else "did not answer in time"), file=out)
    if "--no-home" not in argv:
        try:
            from .alex import cli as alex_cli
            alex_cli.run(["home"])
        except Exception as exc:
            print(f"Home: could not open ({exc}); open it with `alex home`", file=out)
    if settings.is_on("ears"):
        pid = _read_pid()
        osal = _osal()
        if pid and osal.pid_alive(pid):
            print(f"listener: already running (pid {pid})", file=out)
        elif _ears_has_own_autostart(osal):
            print("listener: started by its own login entry (`alex autostart status`)", file=out)
        else:
            proc = subprocess.Popen(osal.self_cmd("alex", "ears", windowless=True), env=osal.self_env(),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    close_fds=True, **osal.detach_kwargs())
            with open(_ears_pid_path(), "w", encoding="utf-8") as fh:
                fh.write(str(proc.pid))
            print(f"listener: started (pid {proc.pid})", file=out)
    else:
        print("listener: off (microphone not allowed or ears disabled)", file=out)
    return 0 if up else 1


def stop(argv, out=None):
    out = out or sys.stdout
    pid = _read_pid()
    if pid:
        try:
            osal = _osal()
            if osal.pid_alive(pid):
                osal.terminate(pid)
                print(f"listener: stopped (pid {pid})", file=out)
        except Exception as exc:
            print(f"listener: could not stop ({exc})", file=out)
        try:
            os.unlink(_ears_pid_path())
        except OSError:
            pass
    from .face import launch
    return int(launch.stop() or 0)


# ---------------------------------------------------------------- doctor
def doctor(argv, out=None, env=None):
    out = out or sys.stdout
    cfg = settings.load()
    ok = sys.version_info >= (3, 9)
    rows = [("python", f"{platform.python_version()} ({sys.executable})" + ("" if ok else "  NEEDS 3.9+")),
            ("os", f"{_os_name()} ({platform.platform()})"),
            ("settings", settings.settings_path()),
            ("setup", cfg.get("setup_done_at") or "not run yet: `alex setup`")]
    for prov, (avail, how) in detect_providers(env).items():
        chosen = "  <- selected" if prov == cfg.get("provider") else ""
        rows.append((f"provider {prov}", ("ready   " if avail else "missing ") + how + chosen))
    try:
        osal = _osal()
        mic = osal.mic_capture_cmd()
        rows.append(("microphone", ("capture via " + os.path.basename(mic[0])) if mic else
                     "no capture tool: " + osal.mic_capture_hint()))
        rows.append(("voice", ", ".join(osal.speech_engines()) or "no OS speech engine (browser voice still works)"))
        rows.append(("start at login", f"face {'on' if osal.autostart_status(FACE_AUTOSTART_NAME) else 'off'}, "
                     f"listener {'on' if osal.autostart_status(EARS_AUTOSTART_NAME) else 'off'}"))
        try:
            browsers = osal.find_app_browsers() if osal.OS != "linux" else []
            if osal.OS != "linux":
                rows.append(("app browser", browsers[0] if browsers else "none found (Home opens in your default browser)"))
        except Exception:
            pass
    except Exception as exc:
        rows.append(("os layer", f"unavailable: {exc}"))
    try:
        from .face import launch
        rows.append(("face server", "running" if launch.is_running() else "stopped"))
    except Exception:
        pass
    for key, _ in PERMISSIONS:
        at = ((cfg.get("consent_log") or {}).get(key) or {}).get("at", "")
        rows.append((key, ("YES" if cfg.get(key) is True else "no") + (f"  (answered {at})" if at else "")))
    width = max(len(k) for k, _ in rows)
    for k, v in rows:
        print(f"  {k:<{width}}  {v}", file=out)
    return 0 if ok else 1


# ---------------------------------------------------------------- uninstall
def uninstall(argv, inp=None, out=None):
    out = out or sys.stdout
    yes = "--yes" in argv or "-y" in argv
    if not yes:
        ask = Asker(interactive=inp is not None or sys.stdin.isatty(), inp=inp, out=out)
        yes = ask.yes_no("_confirm", "Remove ALEX's login start, listener and local settings? (Face and your "
                                     "projects are untouched)", False)
    if not yes:
        print("Nothing removed.", file=out)
        return 0
    try:
        stop([], out=out)
    except Exception:
        pass
    try:
        osal = _osal()
        gone = [n for n in (FACE_AUTOSTART_NAME, EARS_AUTOSTART_NAME, AUTOSTART_NAME) if osal.autostart_remove(n)]
        print("start at login: " + (("removed " + ", ".join(gone)) if gone else "was off"), file=out)
    except Exception as exc:
        print(f"start at login: could not check ({exc})", file=out)
    print(apply_sessions({}), file=out)
    try:
        from .alex import cli as alex_cli
        alex_cli.uninstall()
    except Exception as exc:
        print(f"ALEX files: {exc}", file=out)
    print("To remove the command itself, delete the line the installer added to your PATH and this folder.", file=out)
    return 0


COMMANDS = {"setup": setup, "start": start, "stop": stop, "doctor": doctor, "uninstall": uninstall}


def run(argv):
    args = list(argv)
    sub = args.pop(0) if args else "setup"
    fn = COMMANDS.get(sub)
    if not fn:
        print("usage: alex setup [--defaults|--answers FILE] | start | stop | doctor | uninstall [--yes]",
              file=sys.stderr)
        return 2
    return int(fn(args) or 0)
