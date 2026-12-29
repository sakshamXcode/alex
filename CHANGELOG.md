# Changelog

## 0.2.0 - 2026-12-30
First public version.

### New
- Installs as a Claude Code plugin: the `alex` and `troupe` commands plus a skill that knows how to use them.
- The web pages carry their own fonts, so opening them contacts no other server.
- The tests run by themselves on Linux, macOS and Windows for every push.

### Safety
- The guard reads commands the way the shell does. A comment, a `#` in a web address, an apostrophe or a here-document no longer hides what
  comes after it, and `rm -rf ~`, a folder that contains guarded things, package installs and `osascript` are refused.
- The guard also holds when the home folder is reached through a link or a Windows short name (`/home` as a link, `C:/Users/ADMINI~1`). Before,
  reading `~/.ssh` and running code in an off-limits folder went through there.
- PowerShell and cmd commands, `git.exe`, full program paths and Windows paths to off-limits folders are checked like the Bash ones.
- "Yes" to "Shall I push it?" is an order; "add a push notification button" and "please don’t push" (also with a curly apostrophe) are not.
- The web pages run only their own scripts, open only web addresses from news and mail, and cannot be shown inside another website.
- The optional offline voice is installed only if its package has the tested checksum.
- Text for Gemini and Codex no longer passes through `cmd.exe` on Windows, where a part of it could run as a command.

### Windows
- The AI brain starts, and Claude is found in the VS Code extension when no `claude` command is installed.
- Text goes in and out as UTF-8: an emoji no longer stops a command.
- The hooks also run without Git Bash. Before, Claude refused every tool call there.
- ALEX hears again right after it has spoken, and "stop" also stops an answer that was just starting.
- `troupe scrub` also checks a folder on another drive.
- Settings can be saved while another ALEX process reads them, and the message bus lets go of its database.
- `alex.cmd` and `troupe.cmd` report failures, and `troupe` starts from Git Bash without a `python3`.
