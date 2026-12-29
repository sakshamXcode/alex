---
name: troupe-agentic-ai
description: Set up or use the local troupe agent team and cross-AI bus for Claude Code, Codex, or Gemini CLI. Use for worker ledgers, role setup, agent handoffs, and verified completion; not for unrelated AI tasks.
---

# troupe agentic AI

Use the `troupe` launcher from this repository. Follow the active project's `AGENTS.md` and the user's authorization before running any command. This skill does not authorize commits, pushes, paid model calls, production writes, or stopping processes.

## Start or inspect

- If a repo has `.troupe/roster.json`, inspect it and `.troupe/GUIDE.md` before choosing workers. Use `troupe explain` for roles and profiles.
- If the user asks to set up troupe, run `troupe init` in that repo (or `troupe init --defaults` when they want the lite defaults). Then run `troupe install --dry-run`, review changes, and install only the AI tools they use.
- `troupe bus who`, `troupe bus tasks`, and `troupe bus inbox <agent>` inspect coordination without a model call.

## Work with the team

Write a small checklist of the user's requested outcomes in the repo ledger. Give each worker a bounded independent task. Send handoffs through `troupe bus send` or `troupe bus post`; include the expected artifact, acceptance check, and relevant files. Use the smallest model that can handle the step. Run the judge only on a finished candidate and resolve its concrete findings before closing ledger lines.

Before launching paid or lengthy work, show the user what will run and its likely scope. The user chooses whether to start it. Keep per-user token usage visible through ALEX Spending when ALEX is installed. Treat a subscription as usage-limited even when it has no per-token bill.

## Publish safely

Run `troupe scrub` before preparing a public package. Inspect every finding and ensure the package contains no company data, personal paths, credentials, agent memories, or local `.troupe` state. Prepare a reviewable diff or archive. Ask for approval before a GitHub push or release when it has not already been authorized.
