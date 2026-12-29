"""Find and read git repos for ALEX, even when the user names one loosely ("the web app",
"~/code/WebApp", "troupe repo"). Read-only: only `git` read commands run here. Stdlib only.
"""
import difflib
import os
import re
import subprocess
import threading
import time

SKIP = {"node_modules", ".cache", "venv", ".venv", "site-packages", "__pycache__", ".git", "dist", "build",
        ".npm", ".local", ".config", "snap", ".mozilla", ".vscode", ".cursor", "go", ".cargo", ".rustup"}
CACHE_S = 600
_cache = {"at": 0.0, "repos": []}
_mu = threading.Lock()


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def scan(roots=None, extra=(), max_depth=4, limit=400):
    """Directories that hold a .git (folder or worktree file) under the roots, depth-limited, cached 10 min."""
    home = os.path.expanduser("~")
    roots = roots or [(os.path.join(home, "Desktop"), max_depth), (home, 2), (os.path.join(home, "projects"), 3),
                      (os.path.join(home, "code"), 3), (os.path.join(home, "src"), 3)]
    with _mu:
        fresh = _cache["repos"] and time.time() - _cache["at"] < CACHE_S
        cached = list(_cache["repos"])
    if fresh:
        add = [t for t in (toplevel(p) for p in (extra or ())) if t and t not in cached]
        if add:
            with _mu:
                _cache["repos"] = sorted(set(cached) | set(add))
        return sorted(set(cached) | set(add))
    found = set()
    for root, depth in roots:
        if not os.path.isdir(root):
            continue
        base = root.rstrip(os.sep).count(os.sep)
        for path, dirs, files in os.walk(root):
            if (".git" in dirs and os.path.exists(os.path.join(path, ".git", "HEAD"))) or ".git" in files:
                found.add(path)   # a .git folder without HEAD is broken/empty, not a repo
                dirs[:] = []      # don't walk inside a repo
                continue
            if path.count(os.sep) - base >= depth or len(found) >= limit:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
    for path in extra or ():
        top = toplevel(path)
        if top:
            found.add(top)
    repos = sorted(found)
    with _mu:
        _cache.update(at=time.time(), repos=repos)
    return repos


def places(repos=None):
    """Repos plus the workspace folders that hold them (e.g. Work_Projects holds web_api, web_ui, ...):
    Claude Code can work in either, and the user often names the workspace."""
    repos = repos if repos is not None else scan()
    home = os.path.expanduser("~")
    stop = {home, os.path.join(home, "Desktop"), os.path.dirname(home), "/"}
    out = set(repos)
    for r in repos:
        parent = os.path.dirname(r)
        if parent not in stop:
            out.add(parent)
    return sorted(out)


def toplevel(path):
    path = os.path.expanduser(str(path or ""))
    if not os.path.isdir(path):
        return None
    out = git(path, "rev-parse", "--show-toplevel")
    return out.strip() or None if out is not None else None


def resolve(query, repos=None, n=5):
    """Best matches for a loose name or path: [(score 0..1, path)]. An existing path wins outright."""
    q = str(query or "").strip()
    if not q:
        return []
    exp = os.path.expanduser(q)
    if os.path.isdir(exp):
        top = toplevel(exp)
        if top:
            return [(1.0, top)]
    repos = repos if repos is not None else places()
    nq = _norm(q)
    tail = _norm(os.path.basename(exp.rstrip("/")))   # "~/code/Web_App" -> "webapp"
    words = [w for w in re.split(r"[^a-z0-9]+", q.lower()) if len(w) > 1 and w not in ("repo", "the", "my", "for", "in", "of")]
    scored = []
    for path in repos:
        name = _norm(os.path.basename(path))
        full = _norm(path)
        s = max(difflib.SequenceMatcher(None, nq, name).ratio(),
                difflib.SequenceMatcher(None, tail, name).ratio() if tail else 0,
                1.0 if nq and nq == name else 0)
        if words:
            hit = sum(1 for w in words if _norm(w) in full) / len(words)
            s = max(s, 0.55 + 0.4 * hit if hit >= 0.5 else s)
        if nq and nq in name:
            s = max(s, 0.9)
        closeness = max(difflib.SequenceMatcher(None, nq, name).ratio(),
                        difflib.SequenceMatcher(None, tail, name).ratio() if tail else 0)
        scored.append((round(s * 0.94 + closeness * 0.06, 3), path))   # closeness breaks ties between word hits
    scored.sort(key=lambda x: (-x[0], len(x[1])))
    return scored[:n]


def git(cwd, *args, timeout=8):
    try:
        p = subprocess.run(["git", "-C", cwd, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None


def info(path, commits=5):
    """Branch, upstream gap, changed files and the last commits. Never fetches (no network).
    A workspace folder (not a repo itself) lists the repos inside it instead."""
    if not toplevel(path):
        kids = [r for r in scan() if os.path.dirname(r) == path.rstrip("/")]
        return {"path": path, "name": os.path.basename(path), "kind": "folder",
                "repos": [dict(info(k, 1), kind="repo") for k in kids[:15]]}
    branch = (git(path, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    status = git(path, "status", "--porcelain=v1", "-b") or ""
    lines = status.splitlines()
    head = lines[0] if lines and lines[0].startswith("##") else ""
    files = [ln for ln in lines if not ln.startswith("##")]
    ahead = re.search(r"ahead (\d+)", head)
    behind = re.search(r"behind (\d+)", head)
    log = git(path, "log", f"-{commits}", "--pretty=format:%h|%cr|%an|%s") or ""
    return {"path": path, "name": os.path.basename(path), "branch": branch or "(no commits yet)",
            "upstream": head[3:].split("...")[1].split(" ")[0] if "..." in head else "",
            "ahead": int(ahead.group(1)) if ahead else 0, "behind": int(behind.group(1)) if behind else 0,
            "changed": len(files), "staged": sum(1 for f in files if f[:1] not in (" ", "?")),
            "untracked": sum(1 for f in files if f.startswith("??")), "files": [f[3:] for f in files[:40]],
            "commits": [dict(zip(("hash", "when", "author", "subject"), c.split("|", 3))) for c in log.splitlines() if c]}
