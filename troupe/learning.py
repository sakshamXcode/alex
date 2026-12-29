"""Adaptive learning cadence (ARCHITECTURE section 3). Stdlib only.

Learn every turn in warmup, every Nth turn in steady, and only on a trigger when mature.
State lives in <repo>/.troupe/learning.json.
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

from troupe import paths

DEFAULTS = {"warmup_turns": 15, "steady_every": 5, "rich_lessons": 40}
REPO_LESSON_LIMIT = 120
MOVE_RE = re.compile(r"^(pull|merge|rebase|reset|checkout)\b", re.I)


def _blank_state():
    return {"turns": 0, "learn_turns": 0, "lessons_count": 0, "last_head": "",
            "last_upstream": "", "pending_surprises": [], "phase": "warmup"}


def config(cwd=None):
    cfg = dict(DEFAULTS)
    try:
        with open(os.path.join(paths.repo_dir(cwd), "roster.json"), encoding="utf-8") as fh:
            learning = (json.load(fh) or {}).get("learning") or {}
        for key in DEFAULTS:
            if isinstance(learning.get(key), int) and learning[key] > 0:
                cfg[key] = learning[key]
    except Exception:
        pass
    return cfg


def _state_path(cwd=None):
    return os.path.join(paths.repo_dir(cwd), "learning.json")


def load_state(cwd=None):
    state = _blank_state()
    try:
        with open(_state_path(cwd), encoding="utf-8") as fh:
            state.update(json.load(fh))
    except Exception:
        pass
    return state


def save_state(state, cwd=None):
    try:
        with open(_state_path(cwd), "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
    except Exception:
        pass


def count_lessons(cwd=None):
    total = 0
    for path in glob.glob(os.path.join(paths.repo_dir(cwd), "lessons", "*.md")):
        try:
            with open(path, errors="ignore", encoding="utf-8") as fh:
                total += sum(1 for line in fh if line.startswith("- "))
        except Exception:
            pass
    return total


def repo_lesson_lines(cwd=None):
    try:
        with open(os.path.join(paths.repo_dir(cwd), "lessons", "_repo.md"), errors="ignore", encoding="utf-8") as fh:
            return sum(1 for _ in fh)
    except Exception:
        return 0


def _git(args, cwd):
    try:
        out = subprocess.run(["git"] + args, cwd=paths.repo_root(cwd), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def _upstream_moved(state, cwd):
    """True when HEAD or @{u} moved since last turn because of a pull/merge/rebase/checkout."""
    head = _git(["rev-parse", "HEAD"], cwd)
    upstream = _git(["rev-parse", "@{u}"], cwd)
    moved = False
    if state.get("last_head") and head and head != state["last_head"]:
        if MOVE_RE.match(_git(["reflog", "-1", "--format=%gs"], cwd)):
            moved = True
    if state.get("last_upstream") and upstream and upstream != state["last_upstream"]:
        moved = True
    state["last_head"] = head or state.get("last_head", "")
    state["last_upstream"] = upstream or state.get("last_upstream", "")
    return moved


def phase_for(state, cfg, lessons):
    if lessons >= cfg["rich_lessons"]:
        return "mature"
    if state["turns"] >= cfg["warmup_turns"] or lessons >= cfg["rich_lessons"] / 2:
        return "steady"
    return "warmup"


def decide(cwd=None):
    """Called once per UserPromptSubmit; increments counters. Returns {learn, reason, phase}."""
    cfg = config(cwd)
    state = load_state(cwd)
    lessons = count_lessons(cwd)
    phase = phase_for(state, cfg, lessons)
    state["turns"] += 1
    state["lessons_count"] = lessons
    pulled = _upstream_moved(state, cwd)
    surprises = list(state.get("pending_surprises") or [])
    learn, reason = False, f"{phase}: no trigger"
    if pulled or surprises:
        learn = True
        reason = "new upstream commits" if pulled else "recorded surprise: " + surprises[0]
        state["pending_surprises"] = []
    elif phase == "warmup":
        learn, reason = True, "warmup: learn every turn"
    elif phase == "steady":
        every = cfg["steady_every"]
        if state["turns"] % every == 0:
            learn, reason = True, f"steady: every {every} turns"
        else:
            reason = f"steady: next learn turn at a multiple of {every}"
    if learn:
        state["learn_turns"] += 1
    state["phase"] = phase
    save_state(state, cwd)
    return {"learn": learn, "reason": reason, "phase": phase}


def record_surprise(cwd=None, text=""):
    state = load_state(cwd)
    items = state.setdefault("pending_surprises", [])
    items.append((text or "surprise").strip()[:300])
    state["pending_surprises"] = items[-20:]
    save_state(state, cwd)


def status(cwd=None):
    cfg = config(cwd)
    state = load_state(cwd)
    lessons = count_lessons(cwd)
    return {"phase": phase_for(state, cfg, lessons), "turns": state["turns"],
            "learn_turns": state["learn_turns"], "lessons": lessons,
            "pending_surprises": state.get("pending_surprises", []),
            "repo_lessons_lines": repo_lesson_lines(cwd), "config": cfg}


def instruction(cwd=None):
    """Text the prompt hook adds when decide() says learn."""
    today = time.strftime("%Y-%m-%d")
    if repo_lesson_lines(cwd) > REPO_LESSON_LIMIT:
        return (f"Learning turn: .troupe/lessons/_repo.md exceeds {REPO_LESSON_LIMIT} lines. "
                "Consolidate it (merge duplicates, drop stale lines) instead of adding new ones.")
    return ("Learning turn: read .troupe/lessons/_repo.md first. At the end of the task append at most "
            "3 new, non-duplicate one-line lessons (repo facts to lessons/_repo.md, worker lessons to "
            f"lessons/<Base>.md), each a '- ' line ending with ({today}).")


def run(argv):
    argv = list(argv)
    cmd = argv.pop(0) if argv else "status"
    cwd = os.getcwd()
    if cmd == "status":
        print(json.dumps(status(cwd), indent=2))
    elif cmd == "surprise":
        if not argv:
            print("usage: troupe learn surprise <text>", file=sys.stderr)
            return 2
        record_surprise(cwd, " ".join(argv))
        print("surprise recorded; the next turn will be a learning turn")
    elif cmd == "pull":
        record_surprise(cwd, "upstream pull recorded manually")
        print("pull recorded; the next turn will be a learning turn")
    elif cmd == "reset":
        save_state(_blank_state(), cwd)
        print("learning state reset")
    else:
        print("usage: troupe learn status|surprise <text>|pull|reset", file=sys.stderr)
        return 2
    return 0
