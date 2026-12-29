"""Hooks: decree gate for repo writes, paid-call gate, ledger gate on stop, learning trigger.
Claude Code hook JSON on stdin. Stdlib only. A broken hook must never wedge the session: exit 0.
"""
import json
import os
import re
import shlex
import sys
import time

from troupe import learning, paths

try:  # Face hook commands live in troupe.face; a broken Face must never break the other guard modes
    from troupe.face import hookcmd
except Exception:
    hookcmd = None

NEGATION = r"\b(?:don'?t|do\s+not|never|no|without|not|skip)\b(?:\s+\w+){0,3}?\s+"
GIT_ACTION = re.compile(r"\bgit\b(?:\s+-\S+(?:\s+\S+)?)*\s+(commit|push)\b")
LLM_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+(?:openai|anthropic|google\.genai|google\.generativeai|"
    r"tavily|perplexity|litellm|langchain\w*|cohere|mistralai|groq|together)\b"
    r"|\b(?:Async)?(?:OpenAI|Anthropic)\s*\(",
    re.M,
)
LOCAL_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.M)
PY_RUNNER = re.compile(r"(?:^|[\s;&|(])(?:\S*/)?(?:python3?(?:\.\d+)?|uv\s+run|poetry\s+run)\b")
FAIL_TEXT = re.compile(r"\bFAILED\b|Traceback \(most recent call last\)")


def read_input():
    try:
        data = json.load(sys.stdin)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def emit(obj):
    print(json.dumps(obj))


def _cwd(data):
    return data.get("cwd") or os.getcwd()


def _sid(data):
    return re.sub(r"[^\w.-]", "_", str(data.get("session_id") or "unknown"))


def state_path(data):
    return os.path.join(paths.repo_dir(_cwd(data)), "state", f"{_sid(data)}.json")


def ledger_path(data):
    return os.path.join(paths.repo_dir(_cwd(data)), "runs", f"{_sid(data)}.md")


def load_decree(data):
    path = state_path(data)
    if not os.path.exists(path):
        # Subagent calls may carry a different id: fall back to the most recent decree.
        folder = os.path.dirname(path)
        files = [os.path.join(folder, f) for f in os.listdir(folder)] if os.path.isdir(folder) else []
        if not files:
            return {}
        path = max(files, key=os.path.getmtime)
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return {}


MACHINE_PROMPT = re.compile(
    r"<agent-message\b|<task-notification\b|\[SYSTEM NOTIFICATION|^Stop hook feedback|"
    r"Another Claude session sent a message", re.I | re.M)


def is_machine_prompt(prompt):
    """Subagent hand-backs, task notifications and hook feedback arrive as 'prompts' but carry no user authority."""
    return bool(MACHINE_PROMPT.search(prompt or ""))


def decree_allows(prompt, word):
    """True when the human's message orders the action; "don't push" / "no commit" does not.
    Machine-generated prompts never grant a decree, whatever words they contain."""
    if is_machine_prompt(prompt):
        return False
    # A sentence orders the action when it names the exact verb ("commit", not "committed"),
    # is not a question ("what was the last commit?") and is not negated ("don't push").
    for sentence in re.split(r"(?<=[.!?\n])\s*", (prompt or "").lower()):
        if not re.search(rf"\b{word}\b", sentence) or sentence.rstrip().endswith("?"):
            continue
        if not re.search(NEGATION + rf"{word}\b", sentence):
            return True
    return False


def paid_patterns(cwd):
    try:
        with open(os.path.join(paths.repo_dir(cwd), "roster.json")) as fh:
            raw = (json.load(fh) or {}).get("paid_patterns") or []
    except Exception:
        raw = []
    out = []
    for pat in raw:
        try:
            out.append(re.compile(pat, re.I))
        except Exception:
            continue
    return out


# ---------- UserPromptSubmit ----------
def on_prompt(data):
    cwd = _cwd(data)
    prompt = data.get("prompt", "") or ""
    machine = is_machine_prompt(prompt)
    if machine:
        # Hand-backs and notifications neither grant nor revoke: keep the human's last decree.
        old = load_decree(data)
        decree = {"ts": old.get("ts", time.time()), "allow_commit": bool(old.get("allow_commit")),
                  "allow_push": bool(old.get("allow_push"))}
    else:
        decree = {"ts": time.time(), "allow_commit": decree_allows(prompt, "commit"),
                  "allow_push": decree_allows(prompt, "push")}
        with open(state_path(data), "w") as fh:
            json.dump(decree, fh)
    yn = lambda b: "yes" if b else "no"
    root = paths.repo_root(cwd)
    ledger = os.path.relpath(ledger_path(data), root)   # short, repo-relative paths keep every turn's context small
    ctx = (
        f"troupe: ledger {ledger}. Decree: commit={yn(decree['allow_commit'])}, push={yn(decree['allow_push'])}. "
        "Workers: read your lessons file .troupe/lessons/<YourBase>.md (no rank number) and .troupe/lessons/_repo.md first."
    )
    verdict = learning.decide(cwd) if not machine else {"learn": False}
    if verdict["learn"]:
        ctx += " " + learning.instruction(cwd)
    emit({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}})


# ---------- PreToolUse (Bash) ----------
def script_calls_llm(path, depth=0):
    try:
        with open(path, errors="ignore") as fh:
            src = fh.read(400_000)
    except Exception:
        return False
    if LLM_IMPORT.search(src):
        return True
    if depth >= 1:
        return False
    base = os.path.dirname(path)
    for a, b in LOCAL_IMPORT.findall(src):
        mod = (a or b).lstrip(".").split(".")[0]
        if not mod:
            continue
        for cand in (os.path.join(base, mod + ".py"), os.path.join(base, mod, "__init__.py")):
            if os.path.exists(cand) and script_calls_llm(cand, depth + 1):
                return True
    return False


def paid_reason(cmd, cwd):
    for pat in paid_patterns(cwd):
        if pat.search(cmd):
            return f"matches the paid pattern {pat.pattern}"
    if not PY_RUNNER.search(cmd):
        return None
    if re.search(r"-m\s+(py_compile|compileall|pip|json\.tool|venv)\b", cmd):
        return None
    m = re.search(r"\s-c\s+(['\"])(.*?)\1", cmd, re.S)
    if m and LLM_IMPORT.search(m.group(2).replace(";", "\n")):
        return "runs inline Python that imports an LLM SDK"
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = cmd.split()
    mod = re.search(r"\s-m\s+([\w.]+)", cmd)
    if mod and mod.group(1).split(".")[0] not in ("pytest", "unittest"):
        rel = mod.group(1).replace(".", os.sep)
        for cand in (rel + ".py", os.path.join(rel, "__main__.py")):
            path = os.path.join(cwd, cand)
            if os.path.exists(path) and script_calls_llm(path):
                return f"runs module {mod.group(1)}, which calls an LLM SDK"
    for tok in tokens:
        if tok.endswith(".py"):
            path = tok if os.path.isabs(tok) else os.path.join(cwd, tok)
            if script_calls_llm(path):
                return f"runs script {tok}, which calls an LLM SDK"
    return None


def on_pretool(data):
    if data.get("tool_name") != "Bash":
        return
    cmd = (data.get("tool_input") or {}).get("command", "") or ""
    cwd = _cwd(data)
    decree = load_decree(data)
    for action in sorted(set(GIT_ACTION.findall(cmd))):
        if not decree.get(f"allow_{action}"):
            emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"Decree: the user's latest message did not order a {action}. "
                    f"Do not {action}; say it is ready and wait for the order.")}})
            return
    reason = paid_reason(cmd, cwd)
    if reason:
        emit({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask",
            "permissionDecisionReason": f"Paid gate: this command {reason}. It may spend paid API credits."}})


# ---------- PostToolUse (Bash) ----------
def on_posttool(data):
    if data.get("tool_name") != "Bash":
        return
    cmd = (data.get("tool_input") or {}).get("command", "") or ""
    resp = data.get("tool_response")
    failed, text = False, ""
    if isinstance(resp, dict):
        code = resp.get("exit_code", resp.get("returncode", resp.get("exitCode")))
        failed = isinstance(code, int) and code != 0
        text = " ".join(str(resp.get(k, "")) for k in ("stdout", "stderr", "output"))
    elif resp is not None:
        text = str(resp)
    if failed or FAIL_TEXT.search(text):
        learning.record_surprise(_cwd(data), f"command failed: {cmd[:160]}")


# ---------- Stop ----------
def on_stop(data):
    ledger = ledger_path(data)
    if not os.path.exists(ledger):
        return
    with open(ledger, errors="ignore") as fh:
        open_items = [l.strip() for l in fh if re.match(r"\s*-\s*\[\s\]", l)]
    if not open_items:
        return
    listing = "\n".join(open_items[:10])
    if data.get("stop_hook_active"):
        emit({"systemMessage": f"troupe ledger still has {len(open_items)} open item(s):\n{listing}"})
        return
    emit({"decision": "block", "reason": (
        f"Ledger {ledger} has {len(open_items)} unfinished item(s):\n{listing}\n"
        "Finish them, or mark them '- [~] ... awaiting the user' / '- [x] ... evidence' and tell the user.")})


HANDLERS = {"prompt": on_prompt, "pretool": on_pretool, "posttool": on_posttool, "stop": on_stop}
if hookcmd is not None:   # Face: event (async log), approve (PermissionRequest), ask (AskUserQuestion)
    for _mode in hookcmd.MODES:
        HANDLERS[_mode] = lambda data, _mode=_mode: hookcmd.run_mode(_mode, data)


def run(argv):
    try:
        mode = argv[0] if argv else ""
        handler = HANDLERS.get(mode)
        if handler:
            handler(read_input())
    except BaseException as exc:  # a broken guard must never wedge the session
        print(f"troupe guard error: {exc}", file=sys.stderr)
    return 0
