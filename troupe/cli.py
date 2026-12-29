"""`troupe` command line. Each command lives in its own module exposing run(argv) -> int."""
import importlib
import sys

from troupe.stdio import utf8

# command -> (module, argv prefix passed to module.run)
COMMANDS = {
    "init":    ("wizard",  [],          "Interactive setup: pick roles, name workers, choose AI tools"),
    "explain": ("catalog", [],          "Show what every role, challenger and task force does"),
    "render":  ("render",  [],          "Write agent files for Claude Code / Codex / Gemini from roster.json"),
    "install": ("install", [],          "Register hooks and the team MCP server (project-level, with backups)"),
    "hook":    ("guard",   [],          "Hook entry: hook prompt|pretool|posttool|stop (reads JSON on stdin)"),
    "learn":   ("learning", [],         "Adaptive learning: learn status|surprise|pull|reset"),
    "rate":    ("ratings", ["rate"],    "Rate a worker: rate <worker> <score> --claimed .. --actual .. --lesson .."),
    "ratings": ("ratings", ["refresh"], "Recompute rating averages into RATINGS.md and ROSTER.md"),
    "scrub":   ("scrub",   [],          "Scan files for private data before publishing (exit 1 on hits)"),
    "face":    ("face.launch", [],       "Live board: face open|stop|status|serve (your own installed CLIs, never logs in)"),
    "alex":    ("alex.cli", [],         "A.L.E.X: alex status|set|home|control|ears|brain|questions (all features start off)"),
    "bus":     ("bus",     [],          "Message bus: bus serve (MCP stdio) | send | inbox | tasks | post | claim | done"),
    "setup":   ("setup",   ["setup"],   "ALEX first-run wizard: configuration + permissions (--defaults | --answers FILE)"),
    "start":   ("setup",   ["start"],   "Start ALEX: Face server + Home (+ listener if the microphone was allowed)"),
    "stop":    ("setup",   ["stop"],    "Stop ALEX's listener and the Face server"),
    "doctor":  ("setup",   ["doctor"],  "Check Python, OS, providers, mic/voice tools, login start and permissions"),
    "uninstall": ("setup", ["uninstall"], "Remove ALEX's login start, listener and local settings (asks first)"),
}

# `alex <cmd>`: these go to troupe.setup; everything else to `troupe alex <cmd>`.
ALEX_SETUP_CMDS = ("setup", "start", "stop", "doctor", "uninstall")


def usage():
    lines = ["usage: troupe <command> [args]", ""]
    for name, (_, _, help_text) in COMMANDS.items():
        lines.append(f"  {name:<9} {help_text}")
    return "\n".join(lines)


def alex_usage():
    return "\n".join([
        "usage: alex <command> [args]", "",
        "  setup      first-run wizard: configuration + permissions (re-run any time to change answers)",
        "  start      Face server + Home (+ listener only if you allowed the microphone)",
        "  stop       stop the listener and the Face server",
        "  doctor     check this machine: Python, OS, providers, mic/voice tools, login start, permissions",
        "  uninstall  remove login start, listener and local settings (asks first)",
        "  status | set <key> <value> | home | control | spending | locate   (see README)",
    ])


def alex_main(argv=None):
    """Entry for the `alex` launcher (bin/alex, bin/alex.cmd)."""
    utf8()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "alex":            # `alex alex ears` == `alex ears` (self_cmd may add the prefix)
        argv.pop(0)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(alex_usage())
        return 0
    if argv[0] in ALEX_SETUP_CMDS:
        from troupe import setup
        return int(setup.run(argv) or 0)
    from troupe.alex import cli as alex_cli
    return int(alex_cli.run(argv) or 0)


def main(argv=None):
    utf8()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(usage())
        return 0
    cmd = argv.pop(0)
    if cmd not in COMMANDS:
        print(f"unknown command: {cmd}\n\n{usage()}", file=sys.stderr)
        return 2
    module_name, prefix, _ = COMMANDS[cmd]
    module = importlib.import_module(f"troupe.{module_name}")
    return int(module.run(prefix + argv) or 0)


if __name__ == "__main__":
    sys.exit(main())
