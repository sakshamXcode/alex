# troupe architecture (build contract)

Stdlib-only Python 3.9+. No network calls anywhere. Every module exposes `run(argv: list[str]) -> int`
and is dispatched by `troupe/cli.py`. File locations come from `troupe/paths.py` only — never hard-code
`~/.claude/...` or any user-specific path. Tests use `TROUPE_HOME` and a temp git repo.

## 1. roster.json (`<repo>/.troupe/roster.json`)
```json
{
  "version": 1,
  "profile": "lite",              // lite (default) | standard | full, see section 6
  "theme": "kingdom",            // any theme name from themes.py or a user JSON file, see section 7
  "morale": true,                 // reward / penalty / emotion board on or off
  "morale_words": {"reward": "gold", "penalty": "lashes"},   // copied from the theme
  "hooks": ["prompt", "pretool", "posttool", "stop"],         // hooks `troupe install` registers
  "targets": ["claude", "codex", "gemini"],
  "models": {
    "claude": {"small": "haiku", "medium": "sonnet", "large": "opus"},
    "codex":  {"small": "gpt-5-mini", "medium": "gpt-5", "large": "gpt-5"},
    "gemini": {"small": "gemini-2.5-flash", "medium": "gemini-2.5-pro", "large": "gemini-2.5-pro"}
  },
  "workers": [
    {"rank": 1, "role": "orchestrator", "base": "Diwan_Birbal", "name": "Diwan_Birbal_1",
     "title": "Diwan", "tier": "large", "effort": "high", "max_turns": null,
     "tools": ["*"], "duty": "...", "task_force": null, "lane": null}
  ],
  "task_forces": [
    {"id": "plan_task_force", "lanes": ["wording", "wiring"],
     "members": ["Sahayak_Gopal_Das_9", "..."], "flow": ["helpers", "planners", "verifier", "challenger"]}
  ],
  "paid_patterns": ["\\bopenai\\b", "\\banthropic\\b"],
  "learning": {"warmup_turns": 15, "steady_every": 5, "rich_lessons": 40}
}
```
`name` = `<base>_<rank>`. Rank = power order (1 strongest). Ratings and lessons are keyed by `base`,
so renumbering never loses history.

## 2. Modules and owners
| Module | Commands | Purpose |
|---|---|---|
| paths.py, cli.py | — | shared (done) |
| catalog.py | `explain [role|themes|profiles]` | role catalog, task forces, challengers, profiles |
| themes.py | — | built-in themes as data, user theme loader (`~/.troupe/themes`, `<repo>/.troupe/themes`) |
| wizard.py | `init [--defaults] [--config f.json] [--profile p] [--theme t] [--targets a,b]` | interactive setup → roster.json, then render |
| render.py | `render [--target t]` | roster.json → Claude `.claude/agents/*.md` + `CLAUDE.md` block; Codex `AGENTS.md` block; Gemini `GEMINI.md` block; `.troupe/roles/*.md` (portable role cards); `.troupe/ROSTER.md`; `.troupe/GUIDE.md` (long-form orders the block links to) |
| install.py | `install [--target t] [--dry-run]` | merge hooks + MCP registration into project config files, backup first, never clobber |
| scrub.py | `scrub [paths] [--terms f]` | private-data scanner |
| guard.py | `hook prompt|pretool|posttool|stop` | hooks: decree gate, paid gate, ledger gate, learning trigger |
| learning.py | `learn status|surprise <text>|pull|reset` | adaptive learning cadence |
| ratings.py | `rate ...`, `ratings` | claimed-vs-actual ratings, averages, morale board |
| bus.py, mcp_server.py | `bus serve|send|inbox|post|claim|done|tasks|who` | cross-AI message bus |

Marker blocks written into user files (CLAUDE.md / AGENTS.md / GEMINI.md) are wrapped in
`<!-- troupe:start -->` … `<!-- troupe:end -->` and replaced in place; text outside is never touched.

## 3. Adaptive learning (learning.py, called by guard.py)
State `<repo>/.troupe/learning.json`: `turns`, `learn_turns`, `lessons_count`, `last_head`, `last_upstream`,
`pending_surprises[]`, `phase`.
Phases:
- **warmup** — learn EVERY turn until `turns >= warmup_turns` OR lessons ≥ `rich_lessons/2`.
- **steady** — learn every `steady_every` turns until lessons ≥ `rich_lessons`.
- **mature** — learn ONLY on a trigger: (a) git HEAD moved because of a pull/merge/rebase/checkout of new
  upstream commits (reflog top entry matches `pull|merge|rebase|reset|checkout`, or `@{u}` moved),
  (b) a surprise was recorded (failing command, test failure, Judge rejected a claim, rating ≤ 6,
  or `troupe learn surprise "<text>"`).
`decide(cwd) -> {"learn": bool, "reason": str, "phase": str}` is called once per UserPromptSubmit and
increments counters. When `learn` is true the prompt hook adds an instruction to the context:
read `.troupe/lessons/_repo.md`, and at the end of the task append ≤3 new, non-duplicate one-line
lessons (repo facts to `_repo.md`, worker lessons to `lessons/<Base>.md`), each ending with `(YYYY-MM-DD)`.
Every turn (learning or not) the prompt hook still tells workers to READ their lessons file.
When `_repo.md` exceeds 120 lines, the instruction says to consolidate (merge duplicates, drop stale) instead of adding.

## 4. Hooks (guard.py) — Claude Code hook JSON on stdin, JSON out
- `prompt`: write decree `{allow_commit, allow_push}` from the user's latest message (negation-aware),
  call learning.decide, emit `additionalContext` with ledger path, decree, lessons paths, learning instruction.
- `pretool` (Bash): deny `git commit`/`git push` unless the decree allows; `ask` when the command matches
  `paid_patterns` or runs a script that imports a known LLM SDK.
- `posttool` (Bash): a non-zero exit code or a "FAILED"/"Traceback" in output → learning.record_surprise.
- `stop`: block while the session ledger has `- [ ]` lines (only warn when `stop_hook_active`).
A broken hook must never wedge the session: catch everything, exit 0.

## 5. Court bus (bus.py + mcp_server.py)
SQLite at `paths.bus_db()`, WAL mode. Tables: `agents(name, kind, repo, last_seen)`,
`messages(id, ts, sender, recipient, thread, body, read_at)`, `broadcast_reads(message_id, name)` (per-reader read marks for `*`), `tasks(id, ts, title, body, repo, status, poster, assignee, result)`.
Recipient `*` = broadcast. MCP server = JSON-RPC 2.0 over stdio, newline-delimited, protocolVersion "2024-11-05";
methods `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`.
Tools: `troupe_register(name, kind)`, `troupe_send(sender, to, body, thread?)`, `troupe_inbox(name, unread_only=true)`,
`troupe_post_task(poster, title, body, assignee?)`, `troupe_claim(task_id, name)`, `troupe_done(task_id, name, result)`,
`troupe_tasks(status?)`, `troupe_who()`. Claim is atomic (UPDATE … WHERE status='open').

## 6. Profiles (lighter by default)
`troupe init --profile lite|standard|full`, default **lite**; the wizard asks first, then lets the user adjust.
- lite: orchestrator + scout + builder + judge, morale off, no task forces, no `posttool` hook.
- standard: every `[core]` role, morale on.
- full: every role, morale on, both task forces enabled.
Output is compact: the marker block stays near 1.5 KB in lite (detail lives in `.troupe/GUIDE.md`), Claude agent files
near 1 KB, and the prompt hook adds about 200 bytes on a non-learning turn (repo-relative paths). Every law is kept, only shortened.

## 7. Themes (themes.py)
A theme = label, one-line description, `titles` (role key -> title), optional `names` per role or one `name_pool`, and
`morale` words (`reward`, `penalty`). Built in: kingdom, starship, studio, guild, plain, custom. Users add JSON files in
`~/.troupe/themes/` or `<repo>/.troupe/themes/` (repo wins); invalid files are skipped and reported by `troupe explain themes`;
roles without a title fall back to their plain role title. `troupe init` can also create a theme interactively.
`ogat` theme (`"numbering": "build"`): the orchestrator is `ALEX`; every other worker is `<suit_prefix><N>` (`OGAT-3`), numbered in creation order. Each worker stores `spec` and `suit`; roster.json stores `next_suit`. Numbers are kept across `troupe init` re-runs, never renumbered, and a removed suit's number is retired. Name = base (no rank suffix).
