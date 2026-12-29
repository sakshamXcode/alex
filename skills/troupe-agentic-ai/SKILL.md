---
name: troupe-agentic-ai
description: Set up, check or use ALEX (the local desktop assistant) and troupe (the agent team and cross-AI message bus) for Claude Code, Codex or Gemini CLI. Use when the user wants to install or start ALEX, give a repo a team of workers with ledgers and lessons, or pass work between AI tools on this machine. Not for unrelated AI questions.
---

# ALEX and troupe

Follow the project's `CLAUDE.md` or `AGENTS.md` and what the user has allowed. This skill does not authorize commits, pushes, paid model calls,
production writes or stopping processes.

## Find the commands first

Run `command -v troupe` in the Bash tool. The plugin puts `troupe` and `alex` there; so does an installed copy.

If they are missing, look for `bin/troupe` two folders above this skill (the skill sits in `skills/troupe-agentic-ai` of the ALEX repository) and
use that path. In PowerShell use `bin\troupe.cmd` and `bin\alex.cmd`. If there is no copy at all, ask the user before getting one:
`git clone https://github.com/sakshamXcode/alex.git`. Python 3.9 or newer is needed, nothing else.

**A copy that stays.** A plugin's folder is replaced with every update, so `troupe install` and `alex setup` refuse to run from it and print the
command that makes a permanent copy (`install.sh --copy-to` or `install.ps1 -CopyTo`). Run that once the user agrees, then use the new copy.

## ALEX, the assistant

- `alex setup` asks the user what ALEX may do. Those answers are theirs: let them run it in their own terminal. Never answer for them, and do not
  use `--defaults` or `--answers` to grant a permission they did not name.
- `alex doctor` shows what works on this machine and what is missing. `alex start` opens Home in the browser, `alex stop` ends it.

## troupe, the team in a repo

- If the repo has `.troupe/roster.json`, read it and `.troupe/GUIDE.md` before choosing workers. `troupe explain` lists roles and profiles.
- To set it up, run `troupe init` in that repo (`troupe init --defaults` for the small default team). Then `troupe install --dry-run`, show the
  user what would change, and install only for the AI tools they use.
- `troupe install` adds a commit/push guard. If the Troupe Lite plugin or its installer is active too, choose one: with both, every guard runs twice.
- `troupe bus who`, `troupe bus tasks` and `troupe bus inbox <agent>` show the coordination without a model call.

Write a short checklist of the outcomes the user asked for in the ledger. Give each worker one bounded, independent task. Hand work over with
`troupe bus send <from> <to> "<text>"` or `troupe bus post`, with the expected result, how it is checked and the files that matter. Use the smallest
model that can do the step. Let the judge look at a finished candidate, and settle its findings before closing ledger lines.

Before long or paid work, tell the user what will run and roughly how much; they decide.

## Before publishing

Run `troupe scrub` and look at every finding: no company data, personal paths, credentials, agent memories or local `.troupe` state belongs in a
public package. Show the user the diff. Ask before a push or a release unless they have already ordered it.
