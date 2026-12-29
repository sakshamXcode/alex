"""`troupe render`: roster.json -> agent files and marker blocks for Claude Code, Codex and Gemini."""
import json
import os
import sys

from . import catalog, paths, themes

START = "<!-- troupe:start -->"
END = "<!-- troupe:end -->"
BLOCK_FILES = {"claude": "CLAUDE.md", "codex": "AGENTS.md", "gemini": "GEMINI.md"}
GUIDE_PATH = ".troupe/GUIDE.md"

LAWS = [
    "Stay inside your duty. If the order needs something else, say so; do not do it.",
    "Never commit or push unless the user's latest message says so. Never run build commands.",
    "Never make paid API calls; if checking needs one, say so under Open and stop.",
    "Read only what you need; prefer search over reading whole files.",
    "Run safe commands yourself (read-only, offline tests, free local checks); never hand them to the user or ask leave. "
    "Ask only for paid calls, commit/push, builds, deletes, and writes to shared or production systems.",
    "Preserve each file's line endings; never run git stash, checkout, reset or restore in a shared working tree.",
]

# Same rules as LAWS, shortened for the agent files that load on every spawn (full text lives in GUIDE.md).
COMPACT_LAWS = ("save tokens first; stay in your duty; no commit/push unless the user's latest message says so; no builds; no paid API calls "
                "(say so under Open and stop); search before reading; run safe commands yourself, ask only for paid calls, "
                "commit/push, builds, deletes, shared/prod writes; keep line endings; no git stash/checkout/reset/restore.")


# ---------------------------------------------------------------- small helpers

def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        fh.write(text)


def _read(path):
    with open(path, "r", newline="", encoding="utf-8") as fh:
        return fh.read()


def model_for(roster, target, tier):
    return roster["models"].get(target, {}).get(tier) or catalog.DEFAULT_MODELS[target][tier]


def _first(roster, role_key):
    for w in roster["workers"]:
        if w["role"] == role_key and not w.get("task_force"):
            return w["name"]
    for w in roster["workers"]:
        if w["role"] == role_key:
            return w["name"]
    return None


def _one_line(text):
    return " ".join(text.split())


def tag(w, roster):
    """'Builder suit · medium tier' for build-numbered themes (power shows here, not in the number), else ''."""
    return f"{w['title']} \u00b7 {w['tier']} tier" if w.get("spec") else ""


def description(w, roster=None):
    r = catalog.role(w["role"])
    head = f"{tag(w, roster)}. " if roster is not None and tag(w, roster) else ""
    return _one_line(f"{head}Use when: {r['when']}")   # the duty itself is in the body; keeping both would double the file


# ---------------------------------------------------------------- marker blocks

def upsert_block(path, content):
    """Replace the marker block in `path` in place (or append it). Text outside the markers is never touched."""
    block = f"{START}\n{content.rstrip()}\n{END}"
    text = _read(path) if os.path.exists(path) else ""
    nl = "\r\n" if "\r\n" in text else "\n"
    block = block.replace("\n", nl)
    a = text.find(START)
    b = text.find(END, a) if a != -1 else -1
    if a != -1 and b != -1:
        new = text[:a] + block + text[b + len(END):]
    else:
        if not text or text.endswith(nl + nl):
            sep = ""
        elif text.endswith("\n"):
            sep = nl
        else:
            sep = nl + nl
        new = text + sep + block + nl
    _write(path, new)


def strip_block(path):
    if not os.path.exists(path):
        return
    text = _read(path)
    a = text.find(START)
    b = text.find(END, a) if a != -1 else -1
    if a == -1 or b == -1:
        return
    end = b + len(END)
    while text[end:end + 1] in ("\r", "\n"):
        end += 1
    _write(path, text[:a].rstrip("\r\n") + ("\n" if text[:a].strip() else "") + text[end:])


# ---------------------------------------------------------------- contents

def worker_body(w, roster):
    r = catalog.role(w["role"])
    lines = [
        f"You are {w['name']}, rank {w['rank']} (1 = strongest). ONE duty: {w['duty']}",
        f"Must not: {r['must_not']}",
    ]
    if w.get("task_force"):
        lines.append(f"Task force {w['task_force']}" + (f", lane '{w['lane']}': stay in your lane." if w.get("lane") else "."))
    lines += [
        f"Laws: {COMPACT_LAWS}",
        f"First read .troupe/lessons/{w['base']}.md and _repo.md there (if present); apply every lesson.",
        "Report (max 150 words): **Ledger:** IDs+status; **Changes/Findings:** file:line; **Open:**; "
        "**Self-check:** verified vs not; **Lesson:** one line for your next self.",
    ]
    if roster.get("morale"):
        lines.append(f"Morale: board `.troupe/MORALE.md`. A challenge to the judge or challenger you cannot prove costs "
                     f"50 {themes.morale_words(roster)['penalty']}.")
    return "\n".join(lines) + "\n"


def claude_agent(w, roster):
    fm = ["---", f"name: {w['name']}", f"description: {json.dumps(description(w, roster), ensure_ascii=False)}"]
    if w["tools"] and w["tools"] != ["*"]:
        fm.append(f"tools: {', '.join(w['tools'])}")
    fm.append(f"model: {model_for(roster, 'claude', w['tier'])}")
    fm.append(f"effort: {w['effort']}")
    if w.get("max_turns"):
        fm.append(f"maxTurns: {w['max_turns']}")
    fm.append("---")
    return "\n".join(fm) + "\n" + worker_body(w, roster)


def role_card(w, roster):
    models = ", ".join(f"{t}: {model_for(roster, t, w['tier'])}" for t in roster["targets"])
    lines = [
        f"# {w['name']} - {w['title']} (rank {w['rank']})",
        "",
        f"Role: {w['role']} | tier: {w['tier']} | effort: {w['effort']} | max turns: {w['max_turns'] or 'unlimited'}",
        f"Suggested models: {models}",
        f"Tools: {', '.join(w['tools'])}",
        "",
        "When you act as this worker, follow the card below and nothing else. You may use the `troupe` CLI and the team "
        "MCP tools (troupe_send, troupe_inbox, troupe_post_task, troupe_claim, troupe_done, troupe_who) to coordinate with other workers.",
        "",
    ]
    return "\n".join(lines) + "\n" + worker_body(w, roster)


def roster_table(roster):
    rows = ["| Rank | Worker | Title | Role | Tier | Task force / lane |", "|---|---|---|---|---|---|"]
    for w in roster["workers"]:
        tf = f"{w['task_force']} / {w['lane']}" if w.get("task_force") else ""
        rows.append(f"| {w['rank']} | {w['name']} | {tag(w, roster) or w['title']} | {w['role']} | {w['tier']} | {tf} |")
    return "\n".join(rows)


def roster_md(roster):
    lines = ["# Roster", "", f"Profile: {roster.get('profile', 'standard')} | Theme: {roster['theme']} | morale: {'on' if roster.get('morale') else 'off'} | "
             f"targets: {', '.join(roster['targets'])}", "", "Rank 1 is the strongest. Ratings and lessons are keyed by base name.", "",
             roster_table(roster), ""]
    for tf in roster.get("task_forces", []):
        lines.append(f"- Task force `{tf['id']}`: lanes [{', '.join(tf.get('lanes', []))}], members: {', '.join(tf['members'])}")
    return "\n".join(lines) + "\n"


def guide_text(roster):
    """The long-form orders, written to .troupe/GUIDE.md; the CLAUDE.md block only links to it."""
    n = lambda k: _first(roster, k) or f"(no {k} on the roster)"
    morale = bool(roster.get("morale"))
    words = themes.morale_words(roster)
    L = ["# Team guide (troupe)", "",
         "Read this only when you need the detail; the short orders are in the CLAUDE.md / AGENTS.md / GEMINI.md block.", "",
         f"The main session is the orchestrator ({n('orchestrator')}): it routes the user's orders and commands the workers. "
         "Keep replies to the user brief and plain.", "",
         "## 0. Rule 0: spend tokens strategically on every order",
         "- Read only the lines you need (grep/offset, not whole files); reuse earlier results instead of re-reading.",
         "- Prefer local scripts and checks over agent reviews; use cheaper paths (scripts, smaller models) where they do the job.",
         "- Keep outputs and reports lean.",
         "- Deliver where the user asked: \"write it in the chat\" means in the reply itself, not a file plus a summary.", "",
         "## 1. Route every order (decide silently, state the mode in one word)",
         "- **Scout**: find / locate / explain / 'why does X happen' in the codebase.",
         "- **Build**: the user says exactly what to change.",
         "- **Blueprint**: 'how should we...', a plan, options, a proof-of-concept design.",
         "- Unclear: ask the user ONE short question. Never guess between Build and Blueprint.",
         "- **Fast path:** a single-file lookup, a one-line answer or a trivial edit: do it yourself, no workers, no ledger.",
         "", "## 2. Run a non-trivial order",
         "1. **Ledger.** Write the order to this session's ledger (`.troupe/runs/<session>.md`) as a checklist, one line per "
         "requirement: `- [ ] R1 <requirement>`. Mark `- [x] R1 ... - <evidence>` only with real evidence (file:line, diff, command output). "
         "Mark `- [~] R1 ... - awaiting the user` for anything needing the user's decision. The stop hook refuses to end the turn "
         "while `- [ ]` lines remain."]
    step = 2
    if _first(roster, "muster"):
        L.append(f"{step}. **Muster.** Send the order and mode to {n('muster')}: it says which posts the order needs and which are "
                 "missing from the roster.")
        step += 1
    if _first(roster, "recruiter"):
        L.append(f"{step}. **Recruit.** For each missing post send its spec to {n('recruiter')}; it forges the new worker. "
                 "Tell the user in one line.")
        step += 1
    L.append(f"{step}. **Dispatch.** Send workers file paths and ledger IDs, not pasted file contents. Run independent work at one level "
             "in parallel; the next level waits for its inputs. Size each slice so the worker finishes within its max turns.")
    step += 1
    L.append(f"{step}. **Judge.** " + (f"{n('judge')} checks" if _first(roster, "judge") else "Check")
             + " every ledger line against evidence before you report.")
    step += 1
    L.append(f"{step}. **Paid paths.** If the change touches a paid path, "
             + (f"ask {n('treasurer')} for the smallest check and a cost estimate, then " if _first(roster, "treasurer") else "")
             + "ASK THE USER before running anything. Replay stored data before any fresh paid run.")
    step += 1
    L.append(f"{step}. **Rate and teach.** After the judge (or your own check) rate every worker that ran: what it claimed against what was "
             "actually true (1-10) with `troupe rate <worker> <score> --claimed .. --actual .. --lesson ..`. The lesson goes to "
             "`.troupe/lessons/<Base>.md`. Rate only verified work. Workers read their lessons file before every task.")
    step += 1
    if morale:
        L.append(f"{step}. **Morale.** After rating, update `.troupe/MORALE.md`: {words['reward']}, {words['penalty']} (50 for a challenged "
                 "claim the worker cannot prove), emotion meter. Show each worker its morale line in its next prompt. "
                 "A dissenter must prove the challenge.")
        step += 1
    for tf in roster.get("task_forces", []):
        if tf["id"] == "plan_task_force":
            L.append(f"{step}. **plan_task_force** (planning a fix): helpers extract facts, then one planner per lane "
                     f"[{', '.join(tf.get('lanes', []))}] with NO lane overlap, then the verifier checks the plans, then the challenger "
                     f"cross-examines. Members: {', '.join(tf['members'])}.")
        elif tf["id"] == "army_competition":
            L.append(f"{step}. **army_competition** (investigations): several scouts compete on the same question, the skeptic "
                     "cross-examines them, findings are ranked CRITICAL > MAJOR > MINOR, and a dissenter must prove a claim or take "
                     f"{words['penalty']}. Members: {', '.join(tf['members'])}.")
        else:
            continue
        step += 1
    L += ["", "**Learning cadence.** Early on, every task teaches: read `.troupe/lessons/_repo.md` and your lessons file, and append up "
          "to 3 new one-line lessons dated (YYYY-MM-DD). Later the team only learns on a trigger (new upstream commits, a failure, a "
          "low rating, `troupe learn surprise \"<text>\"`). Run `troupe learn status` to see the phase.",
          "", "## 3. Laws"] + [f"- {x}" for x in LAWS] + [
          "", "## 4. Reporting to the user",
          "Under ~120 words unless asked for more. Shape: **Done:** what changed - **Where:** file:line - **Needs you:** decisions or paid checks pending.",
          "", "## 5. Acting as a worker",
          "When you act as one of the workers, read its role card first: `.troupe/roles/<worker name>.md`. Coordinate with other AIs "
          "through the `troupe` CLI (`troupe bus send|inbox|post|claim|done|tasks|who`) or the team MCP tools "
          "(troupe_send, troupe_inbox, troupe_post_task, troupe_claim, troupe_done, troupe_tasks, troupe_who).",
          "", "## Roster", "", roster_table(roster)]
    return "\n".join(L) + "\n"


def orders_text(roster):
    """Short standing orders for the marker block (kept small: it is loaded on every session)."""
    n = lambda k: _first(roster, k)
    words = themes.morale_words(roster)
    steps = ["Ledger `.troupe/runs/<session>.md`: `- [ ] R1 <req>`; close with `- [x] R1 - <evidence>` or `- [~] R1 - awaiting the user`. "
             "The stop hook blocks while `- [ ]` remain."]
    if n("muster"):
        steps.append(f"Send order+mode to {n('muster')}: which posts are needed or missing.")
    if n("recruiter"):
        steps.append(f"Missing post: spec to {n('recruiter')}.")
    steps.append("Dispatch with file paths + ledger IDs, not pasted contents; independent work in parallel.")
    steps.append((f"{n('judge')} checks" if n("judge") else "Check") + " every ledger line against evidence before you report.")
    if n("treasurer"):
        steps.append(f"Paid path: {n('treasurer')} designs the smallest check + cost; ASK THE USER before running it.")
    steps.append("Rate each worker: `troupe rate <worker> <score> --claimed .. --actual .. --lesson ..` (rate verified work only).")
    if roster.get("morale"):
        steps.append(f"Update `.troupe/MORALE.md` ({words['reward']}; {words['penalty']}: 50 for a challenged claim not proven).")
    forces = [tf["id"] for tf in roster.get("task_forces", [])]
    if forces:
        steps.append("Task forces: " + ", ".join(forces) + " (how they run: guide).")
    L = ["# Standing orders (troupe)",
         "Rule 0: save tokens (grep, scripts first). \"In chat\" = in the reply.",
         f"Main session = orchestrator ({n('orchestrator') or 'none on the roster'}): route orders, command workers, reply briefly. "
         f"Detail: `{GUIDE_PATH}` (only when needed).",
         "Modes: **Scout** find/explain; **Build** user says exactly what to change; **Blueprint** plans/options. "
         "Unclear: ask ONE question. **Fast path** (trivial one-file edit): just do it, no ledger.",
         "Non-trivial order:"]
    L += [f"{i}. {t}" for i, t in enumerate(steps, 1)]
    L += ["Learning: workers read `.troupe/lessons/_repo.md` + own file; on hook-flagged learning turns append max 3 dated lessons.",
          "Laws: commit/push only when the user's latest message says so; no paid API calls or builds without the user's yes; "
          "run safe commands (read-only, offline tests) yourself; ask before deletes and shared/prod writes.",
          "Report: **Done** / **Where** file:line / **Needs you**, under 120 words.",
          "Team: " + ", ".join(f"{w['name']} ({w['role']})" for w in roster["workers"])]
    return "\n".join(L) + "\n"


def other_ai_block(roster, target):
    return (orders_text(roster) + f"As a worker ({target}): read `.troupe/roles/<worker name>.md` first; coordinate via "
            "`troupe bus send|inbox|post|claim|done|tasks|who` or the troupe MCP tools.\n")


# ---------------------------------------------------------------- render

def render_all(roster, root, only_targets=None):
    kdir = paths.repo_dir(root)
    targets = [t for t in roster["targets"] if not only_targets or t in only_targets]
    state_path = os.path.join(kdir, "rendered.json")
    old = {"files": [], "blocks": []}
    if os.path.exists(state_path):
        try:
            old = json.loads(_read(state_path))
        except ValueError:
            pass
    files, blocks = {}, []

    files[".troupe/ROSTER.md"] = roster_md(roster)
    files[GUIDE_PATH] = guide_text(roster)
    for w in roster["workers"]:
        files[f".troupe/roles/{w['name']}.md"] = role_card(w, roster)
        if "claude" in targets and w["role"] != "orchestrator":
            files[f".claude/agents/{w['name']}.md"] = claude_agent(w, roster)
    for rel, text in files.items():
        _write(os.path.join(root, rel), text)

    for tgt in targets:
        blocks.append(BLOCK_FILES[tgt])
        upsert_block(os.path.join(root, BLOCK_FILES[tgt]),
                     orders_text(roster) if tgt == "claude" else other_ai_block(roster, tgt))

    kept_files = set(files)
    if only_targets and "claude" not in targets:
        kept_files |= {r for r in old.get("files", []) if r.startswith(".claude/agents/")}
    removed = []
    for rel in old.get("files", []):
        if rel not in kept_files:
            full = os.path.join(root, rel)
            if os.path.isfile(full):
                os.remove(full)
                removed.append(rel)
    for rel in old.get("blocks", []):
        if rel not in blocks and not only_targets:
            strip_block(os.path.join(root, rel))

    # when --target limits the run, remember blocks and files of targets we did not touch
    if only_targets:
        blocks = sorted(set(blocks) | set(b for b in old.get("blocks", []) if b not in blocks))
    _write(state_path, json.dumps({"files": sorted(kept_files), "blocks": sorted(blocks)}, indent=2) + "\n")
    print(f"rendered {len(files)} files, {len(blocks)} marker blocks, removed {len(removed)} stale files")
    return 0


def run(argv):
    only = []
    args = list(argv)
    i = 0
    while i < len(args):
        if args[i] == "--target" and i + 1 < len(args):
            i += 1
            only += [t.strip() for t in args[i].split(",") if t.strip()]
        else:
            print("usage: troupe render [--target claude|codex|gemini]", file=sys.stderr)
            return 2
        i += 1
    bad = [t for t in only if t not in catalog.TARGETS]
    if bad:
        print(f"unknown target: {','.join(bad)}", file=sys.stderr)
        return 2
    root = paths.repo_root()
    path = os.path.join(paths.repo_dir(root), "roster.json")
    if not os.path.exists(path):
        print("no .troupe/roster.json - run `troupe init` first", file=sys.stderr)
        return 1
    return render_all(json.loads(_read(path)), root, only or None)
