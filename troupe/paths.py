"""Where troupe keeps its files. Stdlib only.

Machine-wide (shared by every AI tool on this machine):
    $TROUPE_HOME or ~/.troupe/   (Windows: %APPDATA%\\troupe unless ~/.troupe already exists)
        bus.db              SQLite message bus used by the `troupe` MCP server
        themes/*.json       your own themes (see themes.py)

Per repository (the system learns *this* repo over time):
    <repo>/.troupe/
        roster.json           workers, theme, models, task forces (written by `troupe init`)
        ROSTER.md             human-readable roster (rendered)
        lessons/<Base>.md     one lessons file per worker base name (no rank number)
        lessons/_repo.md      facts about this repo every worker should know
        RATINGS.md            claimed-vs-actual ratings log + averages
        GUIDE.md              long-form orders the CLAUDE.md block links to
        themes/*.json         repo-level themes
        MORALE.md             optional reward/penalty board (profile standard/full turns it on)
        learning.json         adaptive learning cadence state
        runs/<session>.md     ledger per session (checklist the Stop hook enforces)
        state/<session>.json  per-session decree (commit/push allowed this turn?)
        scrub_terms.txt       private words that must never be published (gitignored)
"""
import os
import subprocess

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


def plugin_copy_problem():
    """Claude Code keeps an installed plugin in a folder that is replaced with every update. Hooks and login entries
    written from there would point at nothing one day, so they are only written from a copy that stays. "" when fine."""
    if "/plugins/cache/" not in PACKAGE_DIR.replace("\\", "/"):
        return ""
    root = os.path.dirname(PACKAGE_DIR)
    how = (f'powershell -ExecutionPolicy Bypass -File "{os.path.join(root, "install.ps1")}" -CopyTo "$env:LOCALAPPDATA\\alex"'
           if os.name == "nt" else f'sh "{os.path.join(root, "install.sh")}" --copy-to ~/.local/share/alex')
    return ("this copy belongs to a Claude Code plugin and is replaced with every plugin update. "
            f"Make a copy that stays, and run the command from there:\n  {how}")


def troupe_home():
    path = os.environ.get("TROUPE_HOME") or os.path.expanduser("~/.troupe")
    if not os.environ.get("TROUPE_HOME") and os.name == "nt" and os.environ.get("APPDATA") \
            and not os.path.isdir(path):
        path = os.path.join(os.environ["APPDATA"], "troupe")    # Windows: %APPDATA%\troupe (an existing ~/.troupe wins)
    os.makedirs(path, exist_ok=True)
    return path


def bus_db():
    return os.path.join(troupe_home(), "bus.db")


def face_dir():
    path = os.path.join(troupe_home(), "face")
    os.makedirs(path, exist_ok=True)
    return path


def alex_dir():
    path = os.path.join(troupe_home(), "alex")
    os.makedirs(path, exist_ok=True)
    return path


def events_dir():
    path = os.path.join(troupe_home(), "events")
    os.makedirs(path, exist_ok=True)
    return path


def repo_root(cwd=None):
    cwd = cwd or os.getcwd()
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=cwd,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return os.path.abspath(cwd)


def repo_dir(cwd=None, create=True):
    path = os.path.join(repo_root(cwd), ".troupe")
    if create:
        for sub in ("lessons", "runs", "state"):
            os.makedirs(os.path.join(path, sub), exist_ok=True)
    return path


def repo_file(name, cwd=None):
    return os.path.join(repo_dir(cwd), name)


def base_name(worker):
    """Strip the rank number: 'Mistri_Kallu_Ram_6' -> 'Mistri_Kallu_Ram'."""
    import re
    return re.sub(r"_\d+$", "", (worker or "").strip())
