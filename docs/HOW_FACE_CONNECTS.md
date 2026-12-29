# How troupe face connects to Claude Code, Codex and your phone

A learning guide. It explains every connection Face uses, why each one was chosen, and how to try each
piece yourself with free, safe commands.

---

## 1. The big picture

```
            ┌────────────── your computer ─────────────────────────────────────────────┐
            │                                                                          │
  you ───▶  │  Face web app (browser window)                                           │
            │      │  ▲                                                                 │
            │ REST │  │ SSE (live push)                                                 │
            │      ▼  │                                                                 │
            │  Face server (python3 -m troupe face serve, 127.0.0.1:7377)               │
            │      │        │             │                │                │           │
            │   ① spawns  ② spawns     ③ receives      ④ watches         ⑤ polls        │
            │      ▼        ▼             │ hook events     │ files           │            │
            │  claude -p   codex          │                 │                 │            │
            │  (stream-    app-server     │                 ▼                 ▼            │
            │   json)      (JSON-RPC)     │   ~/.claude/projects/…   claude agents --json  │
            │      │                      │   <repo>/.troupe/…                             │
            │      └─── your real Claude Code session ──┘   ~/.codex/sessions/…            │
            └──────────────────────────────────────────────────────────────────────────┘
  phone ───▶ Claude app ──(Anthropic's Remote Control)──▶ any session started with --remote-control
```

Face never talks to Anthropic or OpenAI directly. It drives the **CLIs you already have installed and
logged in**, and it reads the files those CLIs already write. That keeps it light, keeps your login in
the CLI, and means nothing new leaves your machine.

Five connections do all the work:

| # | Connection | Direction | Used for |
|---|---|---|---|
| ① | `claude -p` stream-json | Face ⇄ Claude | chatting with Claude from Face |
| ② | `codex app-server` JSON-RPC | Face ⇄ Codex | chatting with Codex from Face |
| ③ | Claude Code hooks → `troupe hook …` → Face | Claude → Face | live worker events, approvals, questions |
| ④ | File watchers | files → Face | all past chats, workers, ledger, ratings, repo changes |
| ⑤ | `claude agents --json` | Face → Claude | sessions running in the background |

---

## 2. Connection ① — chatting with Claude through its headless mode

**The idea.** Claude Code has a "print" mode (`-p`) built for programs. With stream-json on both
sides, a program can keep one Claude process open, send it messages line by line, and read every event
back as it happens.

**The command Face runs** (found with `claude --help` on version 2.1.322):
```bash
claude -p \
  --input-format stream-json --output-format stream-json \
  --include-partial-messages --verbose \
  --include-hook-events --forward-subagent-text \
  --resume <session-id>            # or --session-id <new-uuid> for a new chat
  --model <model> --permission-mode <mode> --add-dir <dir>
```

**Sending a message.** Face writes one JSON line to the process's stdin:
```json
{"type":"user","message":{"role":"user","content":[{"type":"text","text":"fix the bug"}]}}
```

**Reading the reply.** Claude writes one JSON line per event to stdout:

| Line `type` | What it means | Face turns it into |
|---|---|---|
| `system` (subtype `init`) | session id, model, tools, slash commands, agents | the `/` command palette, model badge |
| `stream_event` | a few words of the reply as they are generated | text appearing word by word |
| `assistant` | a finished message: text, thinking, tool calls | chat bubbles and tool cards |
| `user` | tool results coming back | output inside the tool card |
| `result` | turn finished: session id, token usage, cost | spend meter, "done" state |

Messages from a worker (subagent) carry `parent_tool_use_id`, which links them to the step that
launched the worker. That is how a worker's chat nests under its parent card.

**Stopping and changing settings.** The low-level control protocol of `-p` is not documented, so Face
does not use it:
- **Stop** = send the process an interrupt signal (SIGINT), like pressing Ctrl-C.
- **Change model or mode** = close the process and start it again with `--resume <id>` and the new flags.
  The conversation continues because the session is saved on disk.

**Continuing an old chat.** `--resume <id>` reopens any saved session. If that session is still being
used somewhere else (changed in the last 2 minutes), Face adds `--fork-session`. That makes a copy, so
two programs never write to the same conversation.

**Login.** Face runs your own `claude` binary, so it uses the login that binary already has. Face never
reads or stores credentials. Anthropic's docs say third-party products may not *offer* claude.ai login
to their users; Face doesn't, it only drives your own CLI on your own machine.

**Try it yourself (free, no prompt sent):**
```bash
claude --help | grep -E "stream-json|resume|permission-mode"
```

---

## 3. Connection ② — chatting with Codex through its app-server

**The idea.** Codex CLI (open source) ships an `app-server`: a long-running process that speaks
JSON-RPC 2.0 over stdin/stdout. It is the same engine the Codex apps use.

**The conversation, step by step:**
```
Face → codex: {"method":"initialize", ...}                       handshake
Face → codex: {"method":"initialized"}                            notification
Face → codex: {"method":"thread/list"}                            all past Codex chats
Face → codex: {"method":"thread/start"} or "thread/resume"        open a chat
Face → codex: {"method":"turn/start", "params":{...your text...}} send a message
codex → Face: item/agentMessage/delta      words of the reply
codex → Face: item/started, item/completed commands run, files changed
codex → Face: turn/diff/updated, turn/plan/updated, thread/tokenUsage/updated
codex → Face: item/commandExecution/requestApproval   ← Codex asks permission
Face → codex: {"result":{"decision":"accept" | "acceptForSession" | "decline" | "cancel"}}
```
Codex asks permission by sending a *request to Face*. Face shows the Allow / Deny card and answers
that request with your decision.

**Exact field names.** We did not guess them. We generated the protocol schema from your installed
version (39 files, 104 request types, 83 notification types):
```bash
codex app-server generate-json-schema --out ./codex_schema      # free, no prompt sent
```
The app-server is marked "experimental", so Face is pinned to that schema and falls back to
`codex exec --json` for one-shot runs.

**Where past Codex chats live:** `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`, indexed in
`~/.codex/session_index.jsonl` and a local SQLite database.

---

## 4. Connection ③ — hooks: Claude tells Face what is happening, live

**The idea.** Claude Code can run a command of yours at fixed moments ("hooks"). Each time, it passes a
small JSON description of the moment on stdin. We use this as Face's live event feed.

**Hooks Face registers** (with `troupe install --face`):

| Hook | Fires when | Face shows |
|---|---|---|
| `UserPromptSubmit` | you send an order | a new flow with a START node |
| `SubagentStart` / `SubagentStop` | a worker starts / finishes | a card pops in / turns done |
| `PreToolUse` / `PostToolUse` / `PostToolUseFailure` | any tool call | the card's "now doing" line, failures |
| `Notification` | Claude is waiting for you | the card glows "waiting on you" |
| `Stop` | the reply is finished | the END node |

Every hook input has `session_id`, `transcript_path`, `cwd` and `hook_event_name`. Inside a worker it
also has `agent_id` and `agent_type`, which is how Face knows *which* worker did something.
`SubagentStop` also gives `agent_transcript_path`, the worker's own chat file.

**The command each hook runs:** `troupe hook event`. It forwards the JSON to Face
(`POST /api/hook`, 1-second limit). If Face is closed, it saves the event to
`~/.troupe/events/inbox.jsonl` for later. These hooks are marked **async**, so Claude never waits for
them and your sessions are never slowed.

**Approvals and questions use two more hooks, which do wait:**
- `troupe hook approve`: when Claude needs permission, this waits up to 10 minutes for you to click
  Allow or Deny in Face, then gives Claude the answer. *(Fallback route; see §8.)*
- `troupe hook ask`: when Claude asks you a multiple-choice question, Face shows the options as
  buttons and returns your choice to Claude.

If Face isn't running, both exit at once without an answer, and Claude falls back to asking you the
normal way.

---

## 5. Connection ④ — file watchers: all past chats and the court files

Hooks only see what happens after they are installed. For history, and for sessions started anywhere
(terminal, VS Code, background), Face reads the files Claude Code already writes. We inspected the real
layout of Claude Code's files; only key names were printed, not anyone's content.

| File | What it holds | Face uses it for |
|---|---|---|
| `~/.claude/projects/<folder>/<session>.jsonl` | one line per event: `user`, `assistant` (text, thinking, tool_use), `system`, plus `ai-title` and `last-prompt` | the session list, titles, the read-only chat viewer |
| `<session>/subagents/agent-<id>.jsonl` | each worker's own conversation | the worker side sheet |
| `<session>/subagents/agent-<id>.meta.json` | `agentType` (worker name), `description` (its task), `toolUseId` (link to the step that launched it), model | building the flow board from history |
| `bridge-session` lines in a transcript | the session is connected to Remote Control | the phone badge |
| `<repo>/.troupe/runs/<session>.md` (and `~/.claude/kingdom/runs/` if you keep a user-wide court there) | the ledger checklist | ledger node ticks |
| `RATINGS.md`, `MORALE.md`, `lessons/`, `ROSTER.md`, `~/.claude/agents/*.md` | ratings, gold, lashes, lessons, worker definitions | court panel; "worker logic changed" notices |
| `.git/HEAD`, `.git/refs`, `.git/index` | commits, pulls, branch switches | repo chips under the board |

**How it stays light:** one background thread checks file modification times about once a second and
reads only the **new bytes** added since the last check. The transcript format is internal to Claude
Code and can change between versions, so the reader skips anything it doesn't recognise and never
crashes. Tests use made-up sample files, never your real chats.

---

## 6. Connection ⑤ — background sessions

Sessions started with `claude --bg` are managed by a small supervisor process. Its documented interface
is a command:
```bash
claude agents --json --all      # free: lists id, name, state, waitingFor, cwd, startedAt
```
Face runs this every 3 seconds while it is open and offers the documented actions:
`claude attach | logs | stop | respawn <id>`.

---

## 7. Your phone

Face itself listens only on `127.0.0.1` (this computer), so it can't be reached from the phone. The phone
uses Anthropic's own **Remote Control** instead:

- Optional Claude Code settings: `remoteControlAtStartup`, `inputNeededNotifEnabled`, `agentPushNotifEnabled` in
  `~/.claude/settings.json` (Face never changes them for you).
- Pair once: type `/mobile` in a session and scan the QR code with the Claude app.
- Every connected session appears in the app's Code tab, and push notifications tell you when one needs
  you.
- `--remote-control` works only for interactive sessions. So Face offers "Open in terminal with
  `--remote-control`" for any session you want on the phone.
- Computer off: only Anthropic cloud sessions (`claude --cloud`) keep running, and only for work that
  doesn't need your private network.

---

## 8. Decisions we changed after review, and why

A review cross-examined the first design against the real CLI:

| First idea | Problem found | Now |
|---|---|---|
| `--rc` flag for phone access | the flag doesn't exist (`claude --help` shows `--remote-control`, interactive only) | "Open in terminal with `--remote-control`" |
| Approvals only through the `PermissionRequest` hook | in `-p` mode, prompts go to "the SDK host or `--permission-prompt-tool`", so the hook may never fire | main route: `--permission-prompt-tool` pointing at a tiny local MCP tool (`approve_mcp.py`) that waits for your click; the hook stays as fallback. Its exact reply format is unconfirmed until one live test (needs your yes, uses normal usage) |
| Interrupt via the control protocol | undocumented | SIGINT |
| Change model mid-chat | same | restart with `--resume` |
| "Continue" on a live session | two writers on one conversation | fork it instead |
| Buttons were really typed commands | not a button | VS Code status-bar **Face** button + a launcher bubble at login |

**The lesson:** check the installed tool's `--help` before trusting a flag on paper.

---

## 9. How Face opens

| Way | What runs |
|---|---|
| **VS Code status bar "Face" button** | a tiny unpacked extension (`troupe/face/vscode/`, no build), linked into `~/.vscode/extensions/` |
| Login (only if you said yes in `alex setup`, or ran `troupe install --face`) | `alex start` at login, via your OS's user-level autostart |
| Dock icon (Linux, `troupe install --face`) | `~/.local/share/applications/troupe-face.desktop` opens the full app |
| In Claude Code | `/face` (`~/.claude/commands/face.md`) |
| In Codex | the `face` skill (`~/.codex/skills/face/SKILL.md`) |
| Terminal | `troupe face open` / `pill` / `status` / `stop` |

`troupe face open` starts the server if it isn't running, then opens
`http://127.0.0.1:7377/?t=<token>` as an app window. The token lives in `~/.troupe/face.token`
(readable only by you), and every request must carry it.
