"""Git watcher: per repo, watch .git/HEAD, refs and index mtimes and turn changes into `repo_change` events.

Called from the watchers thread (`tick`). Git is run read-only (`--no-optional-locks`) so looking never touches the
index. Stdlib only.
"""
import os
import subprocess

MAX_REPOS = 40
INIT_PER_TICK = 5
MAX_FILES = 20


def git_root(path):
    """Nearest ancestor directory that holds a .git entry, or None."""
    path = os.path.abspath(os.path.expanduser(str(path or "")))
    while path and os.path.isdir(path):
        if os.path.exists(os.path.join(path, ".git")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return None


def git_dir(repo):
    dot = os.path.join(repo, ".git")
    if os.path.isdir(dot):
        return dot
    try:  # worktree / submodule: ".git" is a file "gitdir: <path>"
        with open(dot, encoding="utf-8") as fh:
            line = fh.read().strip()
        if line.startswith("gitdir:"):
            target = line[len("gitdir:"):].strip()
            return target if os.path.isabs(target) else os.path.normpath(os.path.join(repo, target))
    except OSError:
        pass
    return None


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def signature(gdir):
    sig = [_mtime(os.path.join(gdir, n)) for n in ("HEAD", "index", "packed-refs", "FETCH_HEAD")]
    seen = 0
    for base, _dirs, files in os.walk(os.path.join(gdir, "refs")):
        for f in files:
            sig.append(_mtime(os.path.join(base, f)))
            seen += 1
            if seen > 300:
                return tuple(sig)
    return tuple(sig)


def _git(repo, *args):
    env = dict(os.environ, LC_ALL="C", GIT_OPTIONAL_LOCKS="0")
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-C", repo] + list(args), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
                             timeout=5, env=env)
        return out.stdout if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


class GitWatch:
    def __init__(self, hub, repos_fn, max_repos=MAX_REPOS):
        self.hub = hub
        self.repos_fn = repos_fn
        self.max_repos = max_repos
        self.state = {}   # repo -> {"sig", "branch", "head", "dirty"}

    def repos(self):
        out, seen = [], set()
        for p in self.repos_fn() or []:
            root = git_root(p)
            if root and root not in seen:
                seen.add(root)
                out.append(root)
            if len(out) >= self.max_repos:
                break
        return out

    def snapshot(self, repo):
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
        head, _, subject = _git(repo, "log", "-1", "--format=%h%x09%s").strip().partition("\t")
        files = [ln for ln in _git(repo, "status", "--porcelain").splitlines() if ln.strip()]
        return {"branch": branch, "head": head, "subject": subject, "files": files}

    def tick(self, prime=False):
        """Check every repo; returns the number of events emitted."""
        emitted, inits = 0, 0
        for repo in self.repos():
            gdir = git_dir(repo)
            if not gdir:
                continue
            prev = self.state.get(repo)
            sig = signature(gdir)
            if prev is not None and prev["sig"] == sig:
                continue
            if prev is None:
                if inits >= INIT_PER_TICK:
                    continue
                inits += 1
            snap = self.snapshot(repo)
            snap_key = (snap["branch"], snap["head"], tuple(snap["files"]))
            if prev is not None and prev["key"] == snap_key:
                prev["sig"] = sig   # only mtimes moved (e.g. an index refresh): nothing to tell
                continue
            if prev is None:
                change = "init"
            elif prev["branch"] != snap["branch"]:
                change = "branch_switch"
            elif prev["head"] != snap["head"]:
                change = "commit"
            else:
                change = "files"
            self.state[repo] = {"sig": sig, "key": snap_key, "branch": snap["branch"], "head": snap["head"]}
            name = os.path.basename(repo)
            summary = f"{name}: {snap['branch']} · {len(snap['files'])} changed"
            if change in ("commit", "init") and snap["subject"]:
                summary += f" · {snap['head']} {snap['subject']}"
            try:
                self.hub.emit({"source": "git", "kind": "repo_change", "summary": summary,
                               "data": {"repo": repo, "name": name, "branch": snap["branch"], "head": snap["head"],
                                        "subject": snap["subject"], "dirty": len(snap["files"]),
                                        "files": snap["files"][:MAX_FILES], "change": change}},
                              **({"persist": False} if prime or change == "init" else {}))
                emitted += 1
            except Exception:
                pass
        return emitted
