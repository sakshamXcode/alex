"""Restart ALEX safely after it changes its own code. Stdlib only.

request() leaves a note and starts a supervisor outside the Face service (systemd-run), running from the last copy
of the code known to work, so a broken edit cannot stop the supervisor itself. The supervisor tests the new code,
restarts, checks health, and puts the good copy back if the new one does not come up. Nothing is deleted: replaced
code is moved into the snapshots folder. No git is involved. Needs the Face running as a systemd user service (Linux,
start at login allowed); anywhere else request() says how to restart by hand.
"""
import glob
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from .. import paths
from ..face import claude_chat
from . import continuity, rails

PARTS = ("troupe", "bin", "tests")
KEEP = 12
SERVICE = "troupe-face"
UNIT = "alex-reboot"
BY_HAND = "ALEX cannot restart itself here; please run `alex stop`, then `alex start`"


def repo_root():
    return os.path.dirname(paths.PACKAGE_DIR)


def snapshots_dir():
    path = os.path.join(paths.alex_dir(), "snapshots")
    os.makedirs(path, exist_ok=True)
    return path


def snapshot(label, repo=None):
    """Copy the code as it is now; returns the folder."""
    repo = repo or repo_root()
    dest = tempfile.mkdtemp(prefix=f"{time.strftime('%Y%m%d-%H%M%S')}-{label}-", dir=snapshots_dir())
    for part in PARTS:
        src = os.path.join(repo, part)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dest, part), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    _prune()
    return dest


def _prune():
    good = good_path()
    old = sorted(glob.glob(os.path.join(snapshots_dir(), "2*")))[:-KEEP]
    for path in old:
        if path != good:
            shutil.rmtree(path, ignore_errors=True)


def good_path():
    try:
        with open(os.path.join(paths.alex_dir(), "good.json"), encoding="utf-8") as fh:
            path = json.load(fh)["path"]
        return path if os.path.isdir(os.path.join(path, "troupe")) else None
    except (OSError, ValueError, KeyError):
        return None


def mark_good(path):
    with open(os.path.join(paths.alex_dir(), "good.json"), "w", encoding="utf-8") as fh:
        json.dump({"path": path, "at": time.time()}, fh)


def fingerprint(root, parts=PARTS, suffix=""):
    digest = hashlib.sha1()
    for part in parts:
        for folder, dirs, files in os.walk(os.path.join(root, part)):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for name in sorted(f for f in files if f.endswith(suffix) and not f.endswith(".pyc")):
                path = os.path.join(folder, name)
                digest.update(os.path.relpath(path, root).encode() + b"\0")
                with open(path, "rb") as fh:
                    digest.update(fh.read() + b"\0")
    return digest.hexdigest()


def python_code(repo=None):
    """Changes only when Python changed, the one kind of edit that needs a restart."""
    return fingerprint(repo or repo_root(), ("troupe",), ".py")


def _snapshots():
    """Newest first."""
    return sorted(glob.glob(os.path.join(snapshots_dir(), "2*")), key=os.path.getmtime, reverse=True)


def checkpoint(repo=None):
    """Called before ALEX works: keep a copy whenever the code has moved on since the last one."""
    repo = repo or repo_root()
    hits = _snapshots()
    if hits and fingerprint(hits[0]) == fingerprint(repo):
        return hits[0]
    return snapshot("pre-edit", repo)


def previous(repo=None):
    """The newest copy that differs from the code now: what "undo" goes back to."""
    now = fingerprint(repo or repo_root())
    return next((p for p in _snapshots() if fingerprint(p) != now), None)


def keep_locked(repo, source):
    """Put the locked files from the good copy over whatever is in the repo."""
    for rel in rails.LOCKED:
        src = os.path.join(source, rel)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(repo, rel))


def locked_changes(repo, source):
    def read(path):
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            return None
    return [rel for rel in rails.LOCKED if read(os.path.join(repo, rel)) != read(os.path.join(source, rel))]


def restore(source, repo=None):
    """Put the code from `source` back. What was there is kept beside the snapshots. Returns that folder."""
    repo = repo or repo_root()
    aside = tempfile.mkdtemp(prefix=f"replaced-{time.strftime('%Y%m%d-%H%M%S')}-", dir=snapshots_dir())
    for part in PARTS:
        src, dst = os.path.join(source, part), os.path.join(repo, part)
        if not os.path.isdir(src):
            continue
        if os.path.isdir(dst):
            shutil.move(dst, os.path.join(aside, part))
        shutil.copytree(src, dst)
    return aside


def preflight(repo=None, run_tests=True):
    """(ok, detail): does the code compile, import, and pass its tests?"""
    repo = repo or repo_root()
    good = good_path()
    changed = locked_changes(repo, good) if good else []
    if changed:
        return False, (f"locked files changed: {', '.join(changed)}. Only the user can apply that, with: "
                       "python3 -m troupe.alex.reboot --accept")
    for path in glob.glob(os.path.join(repo, "troupe", "**", "*.py"), recursive=True):
        try:
            with open(path, encoding="utf-8") as fh:
                compile(fh.read(), path, "exec")
        except (SyntaxError, ValueError, OSError) as exc:
            return False, f"{os.path.relpath(path, repo)}: {exc}"
    # The system Node is too old for modern JS, and a background unit has only that one on PATH: use the user's.
    node = shutil.which("node", path=claude_chat.user_path())
    if node:
        web = os.path.join(repo, "troupe", "face", "web")
        for path in glob.glob(os.path.join(web, "**", "*.js"), recursive=True):
            if os.sep + "vendor" + os.sep in path:
                continue
            done = subprocess.run([node, "--check", path], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30)
            if done.returncode:
                return False, f"{os.path.relpath(path, repo)}: {done.stderr.strip()[-300:]}"
    with tempfile.TemporaryDirectory() as home:     # tests never see the real ~/.troupe, ~/.claude or the screen
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home, "PYTHONPATH": repo,
               "TROUPE_HOME": os.path.join(home, ".troupe"), "TROUPE_FACE_URL": "http://127.0.0.1:1",
               "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        smoke = "import troupe.face.server, troupe.alex.brain, troupe.alex.tools_mcp, troupe.alex.ears"
        cmds = [[sys.executable, "-c", smoke]]
        if run_tests and os.path.isdir(os.path.join(repo, "tests")):
            cmds.append([sys.executable, "-m", "unittest", "discover", "-s", "tests"])
        for cmd in cmds:
            try:
                done = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=300)
            except subprocess.TimeoutExpired:
                return False, "the tests took more than 5 minutes"
            if done.returncode:
                return False, done.stderr.strip()[-600:]
    return True, ""


def request(reason, next_step="", was_running=None, undo=False, delay=12):
    """Ask for a restart. Returns at once; the supervisor does the work after `delay` seconds."""
    systemd_run = shutil.which("systemd-run")
    if not systemd_run or not _service_active():
        return {"ok": False, "manual": True, "error": BY_HAND}
    source = good_path() or repo_root()
    cmd = [systemd_run, "--user", "--collect", f"--unit={UNIT}", f"--setenv=PYTHONPATH={source}",
           "--setenv=PYTHONDONTWRITEBYTECODE=1"]
    if os.environ.get("TROUPE_HOME"):
        cmd.append(f"--setenv=TROUPE_HOME={os.environ['TROUPE_HOME']}")
    cmd += [sys.executable, "-m", "troupe.alex.reboot", "--repo", repo_root(), "--delay", str(int(delay))]
    if undo:
        cmd.append("--undo")
    continuity.note_restart(reason=str(reason)[:1000], next_step=str(next_step or "")[:1000], status="pending",
                            was_running=was_running or [], requested_at=time.time())
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
    if done.returncode:
        return {"ok": False, "error": "a restart is already under way" if "already" in done.stderr
                else done.stderr.strip()[-300:]}
    return {"ok": True, "text": f"Restart starts in {int(delay)} seconds. Say one short line now; "
            "you will be told the result when you are back."}


# ---------- the supervisor ----------
def _face(method, path, payload=None, timeout=5):
    from .tools_mcp import face_request
    return face_request(method, path, payload, timeout) or {}


def _systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=40)


def _service_active():
    from ..face import launch
    try:
        return bool(launch._has_service()) and _systemctl("is-active", SERVICE).stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def healthy(wait=25):
    end = time.time() + wait
    while time.time() < end:
        time.sleep(1)
        res = _face("GET", "/api/alex/live")
        if res.get("ok") is True:
            return True
    return False


def restart_services():
    from . import brain                  # a brain started outside the service would otherwise keep the old code
    try:
        with open(brain._pid_path(), encoding="utf-8") as fh:
            pid = fh.read().strip()
        if brain._is_brain_pid(pid):
            os.kill(int(pid), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    _systemctl("reset-failed", SERVICE)
    _systemctl("restart", SERVICE)
    if _systemctl("is-active", "alex-ears").stdout.strip() == "active":
        _systemctl("restart", "alex-ears")


def supervise(repo, delay=12, undo=False):
    time.sleep(max(0, delay))
    end = time.time() + 120           # let builds that are mid-turn finish first
    while time.time() < end and any(c.get("busy") for c in _face("GET", "/api/alex/agents").get("live_chats", [])):
        time.sleep(3)
    status, detail = "ok", ""
    if undo:
        source = previous(repo)
        if source:
            restore(source, repo)
            if good_path():
                keep_locked(repo, good_path())       # an undo never loosens the locks
            status, detail = "undone", "the code from before your last self-edit is back"
        else:
            status, detail = "failed", "there is no earlier copy to go back to"
    ok, why = preflight(repo)
    if not ok:
        # Do not restart into code that fails its own checks: the running ALEX stays up and hears why.
        continuity.note_restart(status="refused, the new code failed its checks", detail=why)
        _face("POST", "/api/alex/system_note", {"text": continuity.restart_prompt(continuity.take_restart_note())}, 30)
        return 1
    restart_services()
    if not healthy():
        good = good_path()
        if good:
            restore(good, repo)
            restart_services()
            status = "rolled back, the new code did not start"
            detail = "the last working code is back; yours is kept in the snapshots folder"
        else:
            status, detail = "failed", "the new code did not start and there is no good copy"
    if healthy(5):
        mark_good(snapshot("good", repo))
    continuity.note_restart(status=status, detail=detail, finished_at=time.time())
    _face("POST", "/api/alex/brain_start", {}, 30)      # the Face spawns the brain, so it outlives this unit
    return 0


def run(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=repo_root())
    ap.add_argument("--delay", type=int, default=12)
    ap.add_argument("--undo", action="store_true")
    ap.add_argument("--accept", action="store_true", help="trust the code as it is now, locked files included")
    opts = ap.parse_args(argv)
    if opts.accept:
        mark_good(snapshot("good", opts.repo))
        print("accepted: this code is now the good copy")
        return 0
    return supervise(opts.repo, opts.delay, opts.undo)


if __name__ == "__main__":
    sys.exit(run())
