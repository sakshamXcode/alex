"""`troupe install` - register hooks and the `troupe` MCP server in project config files.

Merges into existing JSON (never clobbers, idempotent), backs the original up to
`<file>.bak-<timestamp>` before writing, refuses to touch invalid JSON.
Every registered command is `<python> -m troupe` with PYTHONPATH set to the package root.
"""
import difflib
import json
import os
import re
import shlex
import shutil
import sys
import time

from . import osal, paths

ALL_TARGETS = ("claude", "codex", "gemini")
HOOKS = (  # (event, matcher, subcommand)
    ("UserPromptSubmit", None, "prompt"),
    ("PreToolUse", "Bash|PowerShell", "pretool"),
    ("PostToolUse", "Bash|PowerShell", "posttool"),
    ("Stop", None, "stop"),
)
MCP_ARGS = ["-m", "troupe", "bus", "serve"]


class InvalidConfig(Exception):
    pass


def package_root():
    return os.path.dirname(paths.PACKAGE_DIR)


def hook_command(sub):
    if osal.OS == "windows":    # no `VAR=value cmd` prefix in cmd.exe: run the launcher, which fixes sys.path
        return osal.hook_shell_join([sys.executable, troupe_bin(), "hook", sub])
    return (f"PYTHONPATH={shlex.quote(package_root())} "
            f"{shlex.quote(sys.executable)} -m troupe hook {sub}")


def mcp_entry():
    return {"command": sys.executable, "args": list(MCP_ARGS), "env": {"PYTHONPATH": package_root()}}


def _load(path):
    """Return (data, original_text). Missing/empty file -> ({}, ''). Invalid -> InvalidConfig."""
    if not os.path.exists(path):
        return {}, ""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if not text.strip():
        return {}, text
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise InvalidConfig(f"invalid JSON ({exc})")
    if not isinstance(data, dict):
        raise InvalidConfig("top level is not a JSON object")
    return data, text


def _dict_child(parent, key):
    child = parent.setdefault(key, {})
    if not isinstance(child, dict):
        raise InvalidConfig(f"'{key}' is not an object")
    return child


def merge_claude_hooks(data, wanted=None):
    """`wanted` = hook subcommands to register (None = all). Hooks already present are never removed."""
    hooks = _dict_child(data, "hooks")
    for event, matcher, sub in HOOKS:
        if wanted is not None and sub not in wanted:
            continue
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise InvalidConfig(f"hooks.{event} is not a list")
        # matches `-m troupe hook x`, `bin/troupe hook x` and a quoted `".../bin/troupe" hook x` (Windows)
        marker = re.compile(r"troupe['\"]? hook " + re.escape(sub) + r"(?!\w)")
        present = [e for e in entries if isinstance(e, dict) and isinstance(e.get("hooks"), list)
                   and any(isinstance(h, dict) and marker.search(str(h.get("command", ""))) for h in e["hooks"])]
        if present:
            for e in present:       # an older install guarded only Bash
                if matcher and e.get("matcher") == "Bash" and len(e["hooks"]) == 1:
                    e["matcher"] = matcher
            continue
        entry = {"hooks": [{"type": "command", "command": hook_command(sub)}]}
        if matcher:
            entry = {"matcher": matcher, **entry}
        entries.append(entry)
    return data


def merge_mcp(data):
    servers = _dict_child(data, "mcpServers")
    servers.setdefault("troupe", mcp_entry())  # an existing `troupe` entry is left alone
    return data


def _backup(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest, n = f"{path}.bak-{stamp}", 1
    while os.path.exists(dest):
        dest, n = f"{path}.bak-{stamp}-{n}", n + 1
    shutil.copy2(path, dest)
    return dest


def _apply(path, merge, dry_run, out):
    try:
        data, old = _load(path)
        merge(data)
    except InvalidConfig as exc:
        print(f"REFUSED {path}: {exc}; fix or remove it and re-run", file=out)
        return False
    new = json.dumps(data, indent=2) + "\n"
    if new.strip() == old.strip() and old:
        print(f"unchanged {path}", file=out)
        return True
    if dry_run:
        print(f"would update {path}", file=out)
        diff = difflib.unified_diff(old.splitlines(), new.splitlines(), "current", "planned", lineterm="")
        print("\n".join(diff), file=out)
        return True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if old:
        print(f"backup {_backup(path)}", file=out)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(new)
    print(f"updated {path}", file=out)
    return True


def codex_snippet():
    return ("[mcp_servers.troupe]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps(MCP_ARGS)}\n"
            f"env = {{ PYTHONPATH = {json.dumps(package_root())} }}\n")


def codex_config_path():
    return os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "config.toml")


def _codex(dry_run, global_codex, out):
    snippet = codex_snippet()
    print("Codex: add this to ~/.codex/config.toml:\n" + snippet, file=out)
    if not global_codex:
        return True
    path = codex_config_path()
    old = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
    if re.search(r"^\s*\[mcp_servers\.troupe\]", old, re.M):
        print(f"unchanged {path} (troupe already present)", file=out)
        return True
    if dry_run:
        print(f"would append [mcp_servers.troupe] to {path}", file=out)
        return True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if old:
        print(f"backup {_backup(path)}", file=out)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(old + ("" if not old or old.endswith("\n") else "\n") + ("\n" if old else "") + snippet)
    print(f"updated {path}", file=out)
    return True


def roster_targets(repo):
    """Targets picked in `troupe init`, or [] when there is no roster yet."""
    try:
        with open(os.path.join(repo, ".troupe", "roster.json"), encoding="utf-8") as fh:
            picked = (json.load(fh) or {}).get("targets") or []
    except Exception:
        return []
    return [t for t in picked if t in ALL_TARGETS]


def roster_hooks(repo):
    """Hook subcommands the roster's profile wants (lite skips posttool), or None = all."""
    try:
        with open(os.path.join(repo, ".troupe", "roster.json"), encoding="utf-8") as fh:
            picked = (json.load(fh) or {}).get("hooks")
    except Exception:
        return None
    if not isinstance(picked, list):
        return None
    return [h for h in picked if h in {sub for _, _, sub in HOOKS}] or None


def install(repo, targets=ALL_TARGETS, dry_run=False, global_codex=False, out=None):
    """Install for the given targets under `repo`. Returns True when nothing was refused."""
    out = out or sys.stdout
    ok = True
    wanted = roster_hooks(repo)
    if "claude" in targets:
        # settings.local.json: hooks carry absolute machine paths, so keep them out of the shared, committed settings.
        ok &= _apply(os.path.join(repo, ".claude", "settings.local.json"),
                  lambda data: merge_claude_hooks(data, wanted), dry_run, out)
        ok &= _apply(os.path.join(repo, ".mcp.json"), merge_mcp, dry_run, out)
    if "gemini" in targets:
        ok &= _apply(os.path.join(repo, ".gemini", "settings.json"), merge_mcp, dry_run, out)
    if "codex" in targets:
        ok &= _codex(dry_run, global_codex, out)
    return bool(ok)


FACE_EVENTS = ("UserPromptSubmit", "SubagentStart", "SubagentStop", "PreToolUse", "PostToolUse",
               "PostToolUseFailure", "Notification", "Stop")
FACE_MARKER = " hook event"
ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <radialGradient id="orb" cx="35%" cy="30%" r="75%">
      <stop offset="0" stop-color="#fff0fa"/>
      <stop offset="0.35" stop-color="#ff8fd0"/>
      <stop offset="1" stop-color="#b13fe0"/>
    </radialGradient>
  </defs>
  <rect width="128" height="128" rx="28" fill="#2a1240"/>
  <circle cx="64" cy="64" r="44" fill="url(#orb)" stroke="#fff" stroke-width="5"/>
  <ellipse cx="48" cy="46" rx="14" ry="8" fill="#fff" opacity="0.7" transform="rotate(-30 48 46)"/>
</svg>
"""


def troupe_bin():
    return os.path.join(package_root(), "bin", "troupe")


def face_hook_command():
    if osal.OS != "linux":      # never rely on the shebang (Windows has none; macOS may lack python3 on PATH)
        return osal.hook_shell_join([sys.executable, troupe_bin(), "hook", "event"])
    return f"{shlex.quote(troupe_bin())} hook event"


def merge_face_hooks(data):
    """Append an async `troupe hook event` command hook to each Face event; never touches other hooks."""
    hooks = _dict_child(data, "hooks")
    for event in FACE_EVENTS:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise InvalidConfig(f"hooks.{event} is not a list")
        present = any(
            isinstance(e, dict) and isinstance(e.get("hooks"), list)
            and any(isinstance(h, dict) and str(h.get("command", "")).rstrip().endswith(FACE_MARKER)
                    and "troupe" in str(h.get("command", "")) for h in e["hooks"])
            for e in entries)
        if not present:
            entries.append({"hooks": [{"type": "command", "command": face_hook_command(),
                                       "async": True, "timeout": 5}]})
    return data


def _write_file(path, text, dry_run, out, only_if_missing=False):
    old = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
    if old == text or (old is not None and only_if_missing):
        print(f"unchanged {path}", file=out)
        return True
    if dry_run:
        print(f"would {'create' if old is None else 'update'} {path}", file=out)
        return True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if old is not None:
        print(f"backup {_backup(path)}", file=out)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"{'created' if old is None else 'updated'} {path}", file=out)
    return True


def face_files(home):
    """{path: text} for the slash command, Codex skill, systemd unit, autostart and dock entries.
    macOS/Windows get only the slash command and Codex skill; login start there is `troupe face autostart on`."""
    tb = troupe_bin() if osal.OS == "linux" else osal.hook_shell_join([sys.executable, troupe_bin()])
    q = shlex.quote(troupe_bin())
    icon = os.path.join(paths.PACKAGE_DIR, "face", "web", "icon.svg")
    if osal.OS != "linux":
        return {
            os.path.join(home, ".claude", "commands", "face.md"):
                "---\ndescription: Open the troupe Face live board\n---\n"
                f"Run `{tb} face open` with the Bash tool, then reply with one line: that Face is open.\n",
            os.path.join(home, ".codex", "skills", "face", "SKILL.md"):
                "---\nname: face\ndescription: Open the troupe Face live board in an app window.\n---\n"
                f"Run `{tb} face open` in the shell, then reply with one line: that Face is open.\n",
        }
    return {
        os.path.join(home, ".claude", "commands", "face.md"):
            "---\ndescription: Open the troupe Face live board\n---\n"
            f"Run `{tb} face open` with the Bash tool, then reply with one line: that Face is open.\n",
        os.path.join(home, ".codex", "skills", "face", "SKILL.md"):
            "---\nname: face\ndescription: Open the troupe Face live board in an app window.\n---\n"
            f"Run `{tb} face open` in the shell, then reply with one line: that Face is open.\n",
        os.path.join(home, ".config", "systemd", "user", "troupe-face.service"):
            "[Unit]\nDescription=troupe Face live board server\n\n[Service]\n"
            f"ExecStart={sys.executable} -m troupe face serve --no-open\n"
            f"Environment=PYTHONPATH={package_root()}\n"
            "Restart=on-failure\n\n[Install]\nWantedBy=default.target\n",
        os.path.join(home, ".config", "autostart", "troupe-face.desktop"):
            "[Desktop Entry]\nType=Application\nName=troupe Face\n"
            f"Exec={q} face pill\nIcon={icon}\nX-GNOME-Autostart-enabled=false\n",
        os.path.join(home, ".local", "share", "applications", "troupe-face.desktop"):
            "[Desktop Entry]\nType=Application\nName=troupe Face\nComment=Live board for your AI team\n"
            f"Exec={q} face open\nIcon={icon}\nTerminal=false\nCategories=Development;\n"
            "StartupWMClass=troupe-face\n",
    }


def _link_vscode(home, dry_run, out):
    """Symlink the unpacked VS Code extension into ~/.vscode/extensions (skip if present)."""
    src = os.path.join(paths.PACKAGE_DIR, "face", "vscode")
    dest = os.path.join(home, ".vscode", "extensions", "troupe-face-0.1.0")
    if os.path.lexists(dest):
        print(f"unchanged {dest}", file=out)
        return True
    if dry_run:
        print(f"would link {dest} -> {src}", file=out)
        return True
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        os.symlink(src, dest, target_is_directory=True)
    except (OSError, NotImplementedError):      # Windows without Developer Mode cannot symlink: copy instead
        shutil.copytree(src, dest)
        with open(os.path.join(dest, "root.txt"), "w", encoding="utf-8") as fh:    # a copy cannot find bin/troupe by itself
            fh.write(package_root())
        print(f"copied {src} -> {dest}\nreload VS Code to see the Face button", file=out)
        return True
    print(f"linked {dest} -> {src}\nreload VS Code to see the Face button", file=out)
    return True


def install_face(repo, dry_run=False, global_settings=False, out=None, home=None):
    """Register Face hooks and write the launcher files. Never runs systemctl."""
    out = out or sys.stdout
    home = home or os.path.expanduser("~")
    settings = (os.path.join(home, ".claude", "settings.json") if global_settings
                else os.path.join(repo, ".claude", "settings.local.json"))
    ok = _apply(settings, merge_face_hooks, dry_run, out)
    for path, text in face_files(home).items():
        ok &= _write_file(path, text, dry_run, out)
    ok &= _write_file(os.path.join(paths.PACKAGE_DIR, "face", "web", "icon.svg"), ICON_SVG,
                      dry_run, out, only_if_missing=True)
    ok &= _link_vscode(home, dry_run, out)
    if osal.OS == "linux":
        print("Autostart (run yourself):\n  systemctl --user daemon-reload\n"
              "  systemctl --user enable --now troupe-face.service", file=out)
    else:
        print("Start Face at login (optional, asks first):\n  troupe face autostart on", file=out)
    return bool(ok)


def alex_files(home):
    """Only the listener may start at login; Face, brain and Home wait for an opening command.
    Linux only: on macOS/Windows the login entry is made by `troupe alex autostart on` (osal), after a yes."""
    if osal.OS != "linux":
        return {}
    q = shlex.quote(troupe_bin())
    icon = os.path.join(paths.PACKAGE_DIR, "face", "web", "icon.svg")
    unit = ("[Unit]\nDescription=A.L.E.X {what}\n\n[Service]\n"
            "ExecStart={exe} -m troupe alex {sub}\nEnvironment=PYTHONPATH={root}\n"
            "Restart=on-failure\n\n[Install]\nWantedBy=default.target\n")
    return {
        os.path.join(home, ".config", "systemd", "user", f"alex-{sub}.service"):
            unit.format(what=what, exe=sys.executable, sub=sub, root=package_root())
        for sub, what in (("ears", "local wake listener"),)
    } | {
        os.path.join(home, ".config", "autostart", "troupe-home.desktop"):
            "[Desktop Entry]\nType=Application\nName=troupe Home\n"
            f"Exec={q} alex home\nIcon={icon}\nX-GNOME-Autostart-enabled=false\n",
    }


def install_alex(dry_run=False, out=None, home=None):
    """Write a disabled listener unit and disabled Home entry. Never enables anything."""
    out = out or sys.stdout
    home = home or os.path.expanduser("~")
    ok = True
    for path, text in alex_files(home).items():
        ok &= _write_file(path, text, dry_run, out)
    if osal.OS != "linux":
        print("Nothing was enabled. When a local speech recogniser is configured, run:\n"
              "  troupe alex autostart on      (asks before it adds the login entry)\n"
              "Face, Home and model sessions start on ALEX open-up only.\n"
              "Answer the open decisions with: troupe alex questions", file=out)
        return bool(ok)
    print("Nothing was enabled. When a local speech recogniser is configured, run:\n"
          "  systemctl --user daemon-reload\n"
          "  systemctl --user enable --now alex-ears.service\n"
          "Face, Home and model sessions start on ALEX open-up only.\n"
          "Answer the open decisions with: troupe alex questions", file=out)
    return bool(ok)


def run(argv):
    args = list(argv)
    problem = paths.plugin_copy_problem()
    if problem and "--dry-run" not in args:
        print(f"install: {problem}", file=sys.stderr)
        return 1
    if "--alex" in args:
        return 0 if install_alex("--dry-run" in args) else 1
    if "--face" in args:
        return 0 if install_face(paths.repo_root(), "--dry-run" in args,
                                 "--global" in args) else 1
    dry_run = "--dry-run" in args
    global_codex = "--global-codex" in args
    targets = roster_targets(paths.repo_root()) or list(ALL_TARGETS)
    for i, a in enumerate(args):
        if a == "--target" and i + 1 < len(args):
            targets = [t.strip() for t in args[i + 1].split(",") if t.strip()]
        elif a.startswith("--target="):
            targets = [t.strip() for t in a.split("=", 1)[1].split(",") if t.strip()]
    bad = [t for t in targets if t not in ALL_TARGETS]
    if bad:
        print(f"install: unknown target(s): {', '.join(bad)}", file=sys.stderr)
        return 2
    return 0 if install(paths.repo_root(), targets, dry_run, global_codex) else 1
