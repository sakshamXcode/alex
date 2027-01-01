<picture><source media="(max-width: 600px) and (prefers-reduced-motion: reduce)" srcset=".github/film-phone-still.webp"><source media="(prefers-reduced-motion: reduce)" srcset=".github/film-still.webp"><source media="(max-width: 600px)" srcset=".github/film-phone.webp"><img src=".github/film.webp" width="100%" alt="ALEX. What: An assistant on your own computer. It shows all your coding agents on one screen, answers by voice or text, and asks before a risky step. Why: When several AI agents work at once, one of them is always waiting for an answer in a window nobody looks at. How: 1. All your agents on one screen. ALEX reads their logs by itself. Nobody has to report to it. 2. Ask, out loud or typed. This question needs no AI, so the answer is instant and costs nothing. 3. It stops before anything risky. The agent wants to install a package. The exact command is on the card. 4. You click, and it goes on. Once, for this session, or not at all. Without an answer it stays closed."></picture>

# ALEX

[![tests](https://github.com/sakshamXcode/alex/actions/workflows/tests.yml/badge.svg)](https://github.com/sakshamXcode/alex/actions/workflows/tests.yml)

**A local AI desktop assistant for people who work with AI coding agents.** ALEX gives you a calm Home screen
of live widgets (weather, developer news, your agent sessions, token spending, trackers, system load), a Desk to
chat with Claude Code, and a Control Room for the processes on your machine. You can talk to it by voice or type.
It answers with the AI you already use: Claude Code, Gemini CLI, or an API key from Anthropic, OpenAI, Google, or
any OpenAI-compatible endpoint (including local models).

ALEX ships inside **troupe**, a small toolkit for running a self-checking team of AI workers in your repos (see
[troupe: the AI team](#troupe-the-ai-team) below). Everything is plain Python 3.9+ standard library: no pip
packages, no build step, no cloud service of its own.

## Who it is for

<picture><source media="(max-width: 600px)" srcset=".github/use-phone.svg"><img src=".github/use.svg" width="100%" alt="Who it is for. A developer with several coding agents running who wants to see who is working, who is waiting and what it costs. Somebody with busy hands who would rather ask out loud than open another window. A careful person who wants an AI on their computer that asks first."></picture>

## How it works

You talk, ALEX answers, and asks before it touches anything.

<picture><source media="(max-width: 600px)" srcset=".github/flow-phone.svg"><img src=".github/flow.svg" width="100%" alt="How ALEX works: Talk or type, then Home screen, then Easy or hard, then The AI you have, then Asks you first, then Does it, says it, then Remembers, then Watches agents. One example, “Who is waiting on me?”: 1. Three AI agents are at work. ALEX reads their logs, so nobody has to report to it. 2. You ask: “Who is waiting on me?” 3. ALEX knows this question by itself. No AI is asked, so it costs nothing. 4. “3 agent sessions, 1 waiting on you.” 5. The waiting one wants to run: npm install stripe. Nothing happens until you answer. 6. You click “Allow once”. The screen updates by itself, and the agent goes on."></picture>

<details><summary>The same steps in words, with the files that do them</summary>

1. **Talk or type.** Microphone, a clap or the keyboard. <sub>you</sub> [`ears.py`](troupe/alex/ears.py)
2. **Home screen.** A page on your own PC, live updates (SSE). <sub>screen</sub> [`server.py`](troupe/face/server.py)
3. **Easy or hard?** Screen commands need no AI at all. <sub>server</sub> [`intents.py`](troupe/alex/intents.py) → step 6 (easy)
4. **The AI you have.** Claude Code, Gemini CLI or an API key. <sub>AI</sub> [`providers.py`](troupe/alex/providers.py)
5. **Asks you first.** Every risky step waits for your click. <sub>check</sub> [`approvals.py`](troupe/face/approvals.py)
6. **Does it, says it.** On the screen and out loud. <sub>screen</sub> [`voice.py`](troupe/alex/voice.py)
7. **Remembers.** Small files on your PC, no cloud of its own. <sub>data</sub> [`memory.py`](troupe/alex/memory.py)
8. **Watches agents.** Claude Code and Codex, from their own logs. <sub>server</sub> [`watchers.py`](troupe/face/watchers.py) → step 2 (stuck, done, cost)

</details>

<details><summary>Why it is built this way, and what happens when something goes wrong</summary>

**What was chosen, and what it costs**

- **Python with no packages at all** instead of a web framework and the usual libraries: a program that can touch your computer should have as little unknown code in it as possible, and it installs anywhere. *The price:* The web server, the live updates and the tool protocol are written by hand. That is a lot of code to look after.
- **A fixed list for simple requests** instead of sending every sentence to an AI: it answers at once, for free, and the same way every time. *The price:* It only understands the sentences on the list. Everything else goes to the AI.
- **The AI tools you already pay for** instead of its own AI account: there is no extra bill, and ALEX never switches to a paid key by itself. *The price:* It has to follow every change those tools make.
- **A click for every risky step** instead of letting the agent run free: one wrong command can delete a day of work. *The price:* It is slower. “Allow for this session” is the way out.

**When something goes wrong**

- **The list of forbidden folders cannot be read.** ALEX refuses instead of guessing. [`rails.py`](troupe/alex/rails.py)
- **ALEX changes its own code and breaks it.** A small helper notices that it does not start, and puts the last good copy back (Linux). [`reboot.py`](troupe/alex/reboot.py)
- **Two agents want the same job.** Only one of them can take it, because the database hands it out in one step. [`bus.py`](troupe/bus.py)
- **Another program on the computer calls it.** It needs a secret token from a file that only you can read. [`server.py`](troupe/face/server.py)

**Tests.** 467 test functions, run on Linux, Windows and macOS with an old and a new Python, plus a scan that stops private data from being published.

**Limits.** The voice and the microphone are not tested on Windows yet. On macOS only the automatic tests have run, nobody has used it there every day. The guard is a tripwire, not a locked room: it stops mistakes, not an attacker. Pausing a process does not work on Windows.

**One request, followed step by step through the code.** [ALEX with the lid off](https://the-saksham-world.vercel.app/how/#alex)

</details>

## Requirements

| | Linux | macOS | Windows |
|---|---|---|---|
| Python | 3.9+ (`python3`) | 3.9+ (`brew install python` or python.org) | 3.9+ from python.org or `winget install Python.Python.3.12` |
| Browser for Home | Chrome, Chromium, Brave or Edge (any browser works as a tab) | Chrome, Brave or Edge (Safari works as a tab) | Chrome or Edge |
| An AI to answer | one of: [Claude Code](https://docs.claude.com/en/docs/claude-code) (`claude`), Gemini CLI (`gemini`), or an API key | same | same |
| Voice out (optional) | `spd-say` (speech-dispatcher), Piper or Kitten | built-in `say` | built-in SAPI (PowerShell) |
| Microphone listener (optional) | `parecord` (PulseAudio/PipeWire) or `arecord` | `sox` (`brew install sox`) or `ffmpeg` | `ffmpeg` (`winget install ffmpeg`) or `sox` |
| Offline speech recognition (optional) | a Vosk model or whisper.cpp | same | same |

Without the optional parts ALEX still works: you type to it, and while Home is open the browser can listen and
speak.

## Install

```bash
git clone https://github.com/sakshamXcode/alex.git
cd alex
```

**Linux / macOS**

```bash
sh install.sh                 # checks Python, offers to put `alex` on your PATH, then runs `alex setup`
# options: --copy-to ~/.local/share/alex   --no-setup   --yes (yes to the PATH questions only)
```

**Windows (PowerShell)**

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
# options: -CopyTo "$env:LOCALAPPDATA\alex"   -NoSetup   -Yes
```

Both installers work at user level only: no sudo, no administrator rights, nothing outside your home folder.
Before changing your PATH they print the exact change and ask. You can skip that and run `bin/alex`
(`bin\alex.cmd` on Windows; `bin\troupe.cmd` for the troupe commands) from the folder directly.

**From Claude Code, as a plugin**

```
/plugin marketplace add sakshamXcode/alex
/plugin install alex@alex
```

This gives Claude the `alex` and `troupe` commands and a [skill](skills/troupe-agentic-ai/SKILL.md) that knows how to use them; ask it to "set up
ALEX" or "give this repo a troupe". The plugin itself adds no hooks and starts nothing. Its folder is replaced with every update, so the first
`alex setup` or `troupe install` prints the one command that makes a copy that stays. On Windows the plugin needs
[Git for Windows](https://git-scm.com/download/win).

**As a skill only:** copy the folder [`skills/troupe-agentic-ai`](skills/troupe-agentic-ai) to `~/.claude/skills/`. It finds an installed ALEX, or
asks before it gets one.

Any other AI agent can run the installer for you too. Setup still asks *you* every question; an agent should not grant permissions on your behalf.

## Setup: the questions

`alex setup` runs on first install. Run it again at any time; your current answers are shown as the defaults.
For scripted installs use `alex setup --defaults` or `alex setup --answers answers.json` (keys are the
setting names below).

1. **About you** – how ALEX should address you (`name`; blank keeps it neutral), your city and two-letter
   country code for the weather (`city`, `weather_country_code`), the currency for prices it finds (`currency`),
   and whether to show weather and developer news on Home (`weather_enabled`, `news_enabled`).
2. **AI provider** – setup lists what it found on this machine (installed CLIs, which API-key variables are set)
   and asks you to pick: `claude`, `gemini`, `anthropic_api`, `openai_api`, `gemini_api`, `compatible_api`
   (asks for `api_base_url`) or `auto`. Then the model: for Claude Code a fast front-desk model and a model for
   big jobs (`front_model`, `heavy_model`); for API providers an explicit `model` id. Finally, whether to turn on
   the AI brain now (`brain_enabled`).
3. **Limits** – a daily token cap (`daily_token_cap`, 0 = none) and the size above which a single run asks you
   first (`large_run_threshold_tokens`, default 20,000).
4. **Voice** – the speech engine (`tts_engine`: `auto` picks the best installed one; or `spd-say`, `say`,
   `sapi`, `piper`, `kitten`).
5. **Permissions** – one yes/no question each; see below. If you allow the microphone, setup also asks which
   speech recogniser to use (`stt_engine`: browser, vosk or whisper) and where its model is.

At the end setup prints a summary and the next step:

```bash
alex start        # Face server + Home (+ the listener, only if you allowed the microphone)
alex doctor       # Python, OS, providers, mic and voice tools, login start, every permission
alex stop
alex status       # or: alex set <key> <value>, alex home, alex control, alex spending
```

## Permissions

Anything that controls your machine is **off until you say yes** in `alex setup`. The default answer is always
No, and each answer is saved with the time you gave it.

| Permission | What a yes allows |
|---|---|
| `consent_autostart` | start at login: the local Face server, plus the wake listener if the microphone is also allowed. User-level entries only: a systemd user unit or XDG autostart on Linux, a LaunchAgent on macOS, the Startup folder on Windows |
| `consent_mic` | listen to the microphone for "Alex, wake up" or three claps (this listener keeps the audio on this machine and never saves it) |
| `consent_voice` | speak replies out loud (otherwise replies show on screen only) |
| `consent_control_stop` | let the Control Room stop or pause a process **when you tap** it; protected system tasks never get a button |
| `consent_launch_agents` | let ALEX start Claude Code / agent sessions, background jobs, and tracker checks (these use your provider and its tokens; tool Allow prompts still come to you) |
| `consent_self_edit` | let ALEX change its own code when you ask for a new feature (`build_feature`) |
| `consent_mail` | read your mail (read-only; drafts are never sent) |
| `consent_hands_on` | let ALEX itself read files, edit files and run commands without asking each time (Claude Code only). A guard refuses system settings, secrets, your off-limits list, commit and push. It is a tripwire on the obvious routes, **not a sandbox** |
| `consent_sessions` | see every Claude Code session on this machine and pass messages to one. Adds hooks to Claude Code's `settings.json` (your other hooks stay) and keeps recent edits in ALEX's folder for the Live screen; `alex uninstall` or a later No removes the hooks |
| `consent_desktop` | look at, click and type in simple desktop apps (calculator, text editor, LibreOffice, viewers, players). Linux with X11 only; browsers, terminals, mail, sign-in and payment windows are always refused |

When a permission is No, the feature stays off everywhere: the tool answers "off – enable with `alex setup`",
and `alex set` refuses to switch it on. Permissions can only be changed by `alex setup`, never by ALEX itself,
by voice, or from the web page. Some actions always need a tap on screen whatever you allowed: commit, push,
sending mail, paid runs, and every Control Room stop. Agent sessions ALEX starts ask before every shell
command unless you set the guarded `agent_bash_without_tap` option yourself.

### Your off-limits list

To keep ALEX away from work or client material, create `~/.troupe/alex/off_limits.json` (ALEX cannot edit it):

```json
{"folders": ["~/work"], "git_remotes": ["git.example.com"], "hosts": ["example.com"], "windows": ["Payroll"]}
```

Folders and repos listed there are read-only for ALEX and nothing in them is run; hosts and windows are refused.
Databases, private-network addresses and your other connectors are refused already (add `"allow_connectors": true`
to allow connectors). A broken file makes the guard refuse rather than guess.

**macOS:** after allowing the microphone, run `alex ears --smoke 3` once from Terminal so macOS shows its
microphone prompt. Without that, a listener started at login may be silently denied.

## Providers and cost

- **Claude Code / Gemini CLI**: ALEX runs the CLI you already installed and logged into. It never logs in for
  you. Usage counts against that login (a subscription's limits, or the API key behind it).
- **API providers** read their key from your environment only: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
  `GEMINI_API_KEY`, or `ALEX_API_KEY` (compatible endpoints). **Keys are never written to ALEX's settings.**
  Setup tells you the exact line for your OS, for example `export ANTHROPIC_API_KEY=...` in `~/.bashrc` or
  `[Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", "...", "User")` in PowerShell. API calls are
  billed per token by the provider.
- A compatible API needs `api_base_url`; it must be HTTPS, or plain HTTP on `localhost` (for Ollama, LM Studio
  and similar local servers).
- `auto` picks an installed CLI (Claude Code, then Gemini CLI). It never falls back to a paid API key.
- The Spending widget shows token use per provider. Dollar figures are the provider's own estimates, not bills.
  Runs larger than `large_run_threshold_tokens` and big jobs wait for your tap.

## Using ALEX

- `alex start` (or `alex home`) opens Home. Each enabled widget fills once; nothing refreshes on a timer. Ask
  "Alex, refresh the news" when you want new data. "Alex, change city to Lisbon" changes the weather city.
- Say **"Alex, wake up"** or clap three times to wake it; add the order in the same breath if you like ("Alex, wake
  up, refresh the news"). While awake it hears you without its name. "Go to sleep", ten quiet minutes, a call or a
  locked screen end that. A bare "Alex" does not wake it, so ordinary talk is left alone.
- Give an order by voice or in the bar: move or zoom widgets, read the news, ask about your agents
  ("what is my API agent doing?"), ask about a repo, or start a tracker ("I'm trying to buy a road bike").
- ALEX's window keeps a small **controller** on top of every screen. "Come back" returns to Home from anywhere;
  "open my desk", "open the control room" and "open live" switch screens.
- The **Live** screen shows the conversation, file changes as they happen, and (if allowed) your sessions. "Tell the
  backend session to add a test" leaves a message that session reads when its current step ends.
- ALEX **remembers its conversation across restarts**. After it changes its own code (only if allowed) it tests the
  new code, restarts, and puts the last working copy back if the new one does not start; "undo your last change"
  goes back one step. The self-restart needs the Linux login service; elsewhere it asks you to restart it.
- The **Desk** is a full Claude Code chat with every past session, a live flow board of workers, and
  Allow/Deny cards.
- The **Control Room** (`alex control`) shows CPU, memory and every process; Stop and Pause buttons appear only
  for your own non-system processes and only if you allowed it.
- The **Guide** (`/guide` on the Face server) explains the architecture and opens each source file.

## Uninstall

```bash
alex uninstall    # asks first; removes the login entries, the listener and ~/.troupe/alex settings
```

Then delete the folder you cloned and the PATH change the installer made (`~/.local/bin/alex` and the
`export PATH=...` line in your shell rc on Linux/macOS; the `bin` entry in your user PATH on Windows).

## Privacy

- Everything runs on your machine. The Face server listens on `127.0.0.1` only and every request needs a
  random token stored in your troupe folder (`~/.troupe/face.token`).
- No telemetry, no analytics, no account. The pages load nothing from other servers; their fonts are included. The only network calls are the
  ones you turn on: weather (Open-Meteo), news feeds, your chosen AI provider, and an optional one-time IP lookup to guess your city when none
  is set. If you let the *browser* do the speech recognition (`stt_engine` browser), Chrome sends that audio to Google; Vosk and whisper.cpp
  stay on your machine.
- ALEX's own microphone listener works locally and never saves audio. Settings, memory notes and history stay in your troupe
  folder.

## Limitations

- Developed and used daily on Linux (GNOME/X11). On Windows 11 the setup, pages, bus, guards, tests and a Claude chat were run for
  real; voice and microphone were not. macOS support is **checked by tests only**, not by daily use.
- On Windows the Control Room can stop processes but has no Pause/Resume.
- On Windows the Claude Code hooks run in Git Bash, or in PowerShell when Git Bash is missing.
- The guards are a tripwire for the usual commands, not a sandbox: a script that runs git itself is not seen.
- Use troupe's guard or the one from [Troupe Lite](https://github.com/sakshamXcode/troupe-lite), not both: every check would run twice.
- The offline microphone listener needs a capture tool (sox or ffmpeg on macOS/Windows) and a Vosk or
  whisper.cpp model. Without them, type to ALEX or use the browser's speech while Home is open.
- Desktop control is Linux/X11 only and needs `libXtst` and ImageMagick (`import`).
- Mail routes (`m365_connector`, `graph`) are read-only placeholders until you connect one.
- ALEX starts new chats only with Claude Code; existing Codex sessions are shown but never started.

---

## troupe: the AI team

The rest of this package is **troupe**: a self-improving team of AI workers for Claude Code, Codex and Gemini
CLI. Every order becomes a checklist the agent cannot skip, workers are graded on what they *claimed* versus
what was *true*, the team learns your repo over time, and different AIs on one machine can hand work to each
other over a local bus.

```bash
cd /path/to/your/project
/path/to/alex/bin/troupe init        # setup wizard (or: init --defaults)
/path/to/alex/bin/troupe install     # hooks + bus for the AI tools you picked
```

| | What it does |
|---|---|
| **Ledger the agent can't skip** | A Stop hook refuses to end the turn while any checklist line is open (`- [ ]`); a line closes only with evidence or as waiting on you. |
| **Claimed vs. actual ratings** | A judge checks each worker's claims against evidence; scores feed a per-worker lessons file. |
| **Adaptive learning** | Learns every turn while new to a repo, then less often; near-zero overhead once it knows the code. |
| **Model by need** | Small model for lookups, medium for most work, large only for cross-system judgement. |
| **Safety gates** | Commit/push only when your latest message says so. Commands that may spend money pause for your yes. |
| **Cross-AI bus** | A local MCP server backed by SQLite: Claude, Codex and Gemini can message each other and claim tasks. |

Profiles (`lite` default, `standard`, `full`) set how many workers and hooks run. Themes name the cast:
`kingdom`, `starship`, `studio`, `guild`, `plain`, `ogat`, or your own JSON in `.troupe/themes/`.
`troupe explain` prints every role, challenger and task force. `install` writes Claude hooks to
`.claude/settings.local.json` (not committed) and registers the bus in `.mcp.json` / `.gemini/settings.json`.

```bash
troupe bus send Claude_Captain Codex_Engineer "Please implement R3 from ledger X"
troupe bus tasks --status open
troupe face open            # the live board (same server ALEX uses)
troupe scrub                # scan for IPs, emails, secrets, home paths and your own terms before publishing
```

More: [architecture](docs/ARCHITECTURE.md), [how Face connects to the CLIs](docs/HOW_FACE_CONNECTS.md),
[local voice](docs/ALEX_VOICE.md), and the [troupe agent skill](skills/troupe-agentic-ai/SKILL.md).

## Layout

```
bin/alex, bin/alex.cmd, bin/alex.py   ALEX launcher (Linux/macOS, Windows, any OS)
bin/troupe, bin/troupe.cmd            troupe launcher
install.sh, install.ps1               user-level installers
troupe/setup.py                       alex setup | start | stop | doctor | uninstall
troupe/alex/                          ALEX: settings, brain, ears, voice, MCP tools, workers
troupe/face/                          Face server + web app (Home, Desk, Control Room, Guide)
troupe/alex/rails.py                  the guard on every chat ALEX runs
troupe/osal.py                        OS layer (Linux, macOS, Windows)
.claude-plugin/                       makes this repository a Claude Code plugin and its own marketplace
tests/                                offline tests: python3 -m unittest discover -t . -s tests
```

See [CHANGELOG.md](CHANGELOG.md) for what changed.

## License

MIT, see [LICENSE](LICENSE). The bundled fonts are under the [SIL Open Font License](troupe/face/web/fonts/OFL.txt).
