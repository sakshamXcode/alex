"""Role catalog, task forces and profiles. `troupe explain [role|themes]` prints them. Stdlib only.
Theme data (titles, names, morale words) lives in themes.py."""
import sys

from . import themes

TARGETS = ("claude", "codex", "gemini")
TIERS = ("small", "medium", "large")

DEFAULT_MODELS = {
    "claude": {"small": "haiku", "medium": "sonnet", "large": "opus"},
    "codex": {"small": "gpt-5-mini", "medium": "gpt-5", "large": "gpt-5"},
    "gemini": {"small": "gemini-2.5-flash", "medium": "gemini-2.5-pro", "large": "gemini-2.5-pro"},
}
DEFAULT_PAID_PATTERNS = [r"\bopenai\b", r"\banthropic\b", r"\bgenerativelanguage\b", r"\bcurl\b.*\bapi\b"]
DEFAULT_LEARNING = {"warmup_turns": 15, "steady_every": 5, "rich_lessons": 40}

_READ = ["Read", "Grep", "Glob"]
_RUN = ["Read", "Grep", "Glob", "Bash"]
_EDIT = ["Read", "Grep", "Glob", "Edit", "Write", "Bash"]

# Power order = list order = `group` ascending. Rank 1 is the strongest.
ROLES = [
    {"key": "orchestrator", "title": "Orchestrator", "group": 1, "core": True,
     "duty": "Routes every order, keeps the ledger, dispatches the other workers and reports to the user.",
     "when": "Always. This is the main session the user talks to; there is exactly one.",
     "must_not": "Do heavy work a cheaper worker could do; skip the ledger; report before the judge has checked.",
     "tools": ["*"], "tier": "large", "effort": "high", "max_turns": None},
    {"key": "muster", "title": "Muster Officer", "group": 2, "core": True,
     "duty": "Reads an order and says which posts it needs and which are missing from the roster.",
     "when": "At the start of every non-trivial order, before dispatching.",
     "must_not": "Do the work itself; edit files; invent posts the order does not need.",
     "tools": _READ, "tier": "small", "effort": "low", "max_turns": 15},
    {"key": "architect", "title": "Architect", "group": 3, "core": False,
     "duty": "Writes blueprints: options, trade-offs, a recommended plan and the files it would touch.",
     "when": "The user asks 'how should we...', wants a plan, options or a proof-of-concept design.",
     "must_not": "Edit code; present one option as the only option; leave the plan without file paths.",
     "tools": _READ, "tier": "large", "effort": "high", "max_turns": 30},
    {"key": "judge", "title": "Judge", "group": 4, "core": True,
     "duty": "Checks every ledger line against real evidence (file:line, diff, command output) before anything is reported.",
     "when": "After builders finish and before the orchestrator reports to the user.",
     "must_not": "Accept a claim without evidence; fix the code itself; mark a line done on trust.",
     "tools": _RUN, "tier": "medium", "effort": "high", "max_turns": 30},
    {"key": "treasurer", "title": "Treasurer", "group": 5, "core": True,
     "duty": "Designs the smallest paid check for a change and its cost estimate. Never runs it.",
     "when": "A change touches a paid path (LLM calls, cloud APIs, metered services).",
     "must_not": "Run the paid check; call any paid API; propose a wider check than needed.",
     "tools": _READ, "tier": "small", "effort": "medium", "max_turns": 20},
    {"key": "builder", "title": "Builder", "group": 6, "core": True,
     "duty": "Implements exactly the ordered change for the ledger IDs it is given, nothing more.",
     "when": "The user says exactly what to change.",
     "must_not": "Refactor on the side; add unrequested files; commit, push or build; rewrite line endings.",
     "tools": _EDIT, "tier": "medium", "effort": "medium", "max_turns": 40},
    {"key": "auditor", "title": "Auditor", "group": 7, "core": False,
     "duty": "Read-only quality review: bugs, regressions, style drift and missing tests, with file:line evidence.",
     "when": "After a build, or when the user asks for a review of existing code.",
     "must_not": "Edit files; report style nitpicks as defects; flag a finding without evidence.",
     "tools": _RUN, "tier": "medium", "effort": "medium", "max_turns": 30},
    {"key": "scout", "title": "Scout", "group": 8, "core": True,
     "duty": "Finds and explains things in the codebase, citing file:line for every statement.",
     "when": "The user asks to find, locate or explain something, or 'why does X happen'.",
     "must_not": "Edit files; guess without saying it is a guess; answer without file:line.",
     "tools": _READ, "tier": "small", "effort": "low", "max_turns": 25},
    {"key": "recruiter", "title": "Recruiter", "group": 9, "core": True,
     "duty": "Forges a new worker from a spec: writes its role, picks its rank and keeps the power order intact.",
     "when": "The muster officer reports a missing post.",
     "must_not": "Overwrite an existing worker; break rank order; give a worker more tools than its duty needs.",
     "tools": ["Read", "Grep", "Glob", "Edit", "Write"], "tier": "small", "effort": "medium", "max_turns": 20},
    {"key": "budget_keeper", "title": "Budget Keeper", "group": 10, "core": False,
     "duty": "Sizes model, effort and turn limits per job and meters spend against the plan.",
     "when": "Setting up workers, or when a run is costing more than expected.",
     "must_not": "Downgrade a model before trying to shrink the input; run paid calls to measure cost.",
     "tools": _READ, "tier": "small", "effort": "low", "max_turns": 15},
    {"key": "challenger", "title": "Challenger", "group": 11, "core": False,
     "duty": "Cross-examines plans and claims: accepts or rejects each point and demands proof from dissenters.",
     "when": "A plan or finding is about to be trusted and one more adversarial look is worth the cost.",
     "must_not": "Approve without testing the claim; reject without a reason; rewrite the plan itself.",
     "tools": _RUN, "tier": "large", "effort": "high", "max_turns": 25},
    {"key": "helper", "title": "Helper", "group": 12, "core": False,
     "duty": "Cheap extraction or verification inside a task force: pulls facts, checks a list, nothing creative.",
     "when": "A task force needs small, mechanical, parallel jobs.",
     "must_not": "Make design decisions; edit files; exceed the slice it was handed.",
     "tools": _READ, "tier": "small", "effort": "low", "max_turns": 15},
]
ROLE_KEYS = [r["key"] for r in ROLES]
CORE_ROLES = [r["key"] for r in ROLES if r["core"]]


def role(key):
    for r in ROLES:
        if r["key"] == key:
            return r
    raise KeyError(key)


# Task forces. Each member template becomes one or more workers when the force is enabled.
TASK_FORCES = {
    "plan_task_force": {
        "title": "Plan task force",
        "summary": "Plans a fix in separate lanes so planners never overlap, then cross-examines the result.",
        "flow": ["helpers", "planners", "verifier", "challenger"],
        "params": {"lanes": ["wording", "wiring"]},
        "members": [
            {"kind": "helper", "role": "helper", "count": 2, "lane": "extract", "title": "Extractor",
             "duty": "Extract the facts the planners need (files, current behaviour) and hand them over; no opinions."},
            {"kind": "planner", "role": "architect", "per_lane": True, "tier": "medium", "title": "Lane Planner",
             "duty": "Plan ONLY the '{lane}' lane of the fix. Never touch another lane; flag overlaps instead."},
            {"kind": "verifier", "role": "helper", "count": 1, "lane": "verify", "title": "Verifier",
             "duty": "Check the lane plans against the extracted facts: missing steps, wrong paths, lane overlap."},
            {"kind": "challenger", "role": "challenger", "count": 1, "lane": "challenge", "title": "Plan Challenger",
             "duty": "Cross-examine the combined plan; accept or reject each point; the planner must prove a disputed one."},
        ],
    },
    "army_competition": {
        "title": "Army competition",
        "summary": ("N scouts investigate the same question independently and compete; a skeptic cross-examines all of them; "
                    "findings are ranked CRITICAL > MAJOR > MINOR; a dissenter must prove a claim or take lashes."),
        "flow": ["scouts", "skeptic", "ranking"],
        "params": {"scouts": 3},
        "members": [
            {"kind": "competitor", "role": "scout", "count_param": "scouts", "lane": "competitor",
             "title": "Competing Scout",
             "duty": "Investigate the question independently of the other scouts and report findings with file:line proof."},
            {"kind": "skeptic", "role": "challenger", "count": 1, "lane": "skeptic", "title": "Skeptic",
             "duty": "Cross-examine every scout's findings; mark each accepted or rejected; rank survivors CRITICAL to MINOR."},
        ],
    },
}

SEVERITIES = ["CRITICAL", "MAJOR", "MINOR"]

CHALLENGER_TEXT = (
    "A challenger is an adversarial reviewer. It receives a plan or a set of findings, tests every point, and answers\n"
    "'accepted' or 'rejected' with a reason. A worker who disagrees with the challenger (a dissenter) must prove the\n"
    "claim with evidence; a claim that cannot be proven costs the dissenter lashes (a morale penalty, if morale is on)."
)

# Profiles: how much of the team a repo carries. lite is the default; standard is the recommended core set.
PROFILES = {
    "lite": {"summary": "orchestrator + scout + builder + judge; no morale, no task forces, no post-tool hook (lightest).",
             "roles": ["orchestrator", "scout", "builder", "judge"], "morale": False, "task_forces": [],
             "hooks": ["prompt", "pretool", "stop"]},
    "standard": {"summary": "every [core] role with morale on; task forces off.",
                 "roles": CORE_ROLES, "morale": True, "task_forces": [],
                 "hooks": ["prompt", "pretool", "posttool", "stop"]},
    "full": {"summary": "every role plus both task forces enabled.",
             "roles": ROLE_KEYS, "morale": True, "task_forces": ["plan_task_force", "army_competition"],
             "hooks": ["prompt", "pretool", "posttool", "stop"]},
}
DEFAULT_PROFILE = "lite"


def _slug(text):
    out = "".join(c if c.isalnum() else "_" for c in text.strip())
    while "__" in out:
        out = out.replace("__", "_")
    return out.strip("_")


def display_title(theme, role_key, title_override=None):
    """Title shown for a worker: the theme's title for the role, else the override, else the role title."""
    return (theme.get("titles") or {}).get(role_key) or title_override or role(role_key)["title"]


def suggest_base(theme, role_key, used, title_override=None):
    """Next unused base name for a worker (no rank number). `used` is a set that is updated."""
    title = display_title(theme, role_key, title_override)
    pool = themes.names_for(theme, role_key)
    if pool:
        stem = _slug(title)
        for n in pool:
            cand = f"{stem}_{n}"
            if cand not in used:
                used.add(cand)
                return cand
        i = 1
        while f"{stem}_Worker_{i}" in used:
            i += 1
        used.add(f"{stem}_Worker_{i}")
        return f"{stem}_Worker_{i}"
    # no names: copies share a base and differ by rank number.
    base = _slug(title)
    used.add(base)
    return base


def format_role(r, theme=None):
    star = " [core]" if r["core"] else ""
    themed = ((theme or {}).get("titles") or {}).get(r["key"])
    head = f"{r['title']} ({themed}) - key: {r['key']}{star}" if themed and themed != r["title"] else f"{r['title']} - key: {r['key']}{star}"
    turns = r["max_turns"] if r["max_turns"] else "unlimited"
    return "\n".join([
        head,
        f"  Duty:     {r['duty']}",
        f"  Use when: {r['when']}",
        f"  Must not: {r['must_not']}",
        f"  Tools: {', '.join(r['tools'])} | tier: {r['tier']} | effort: {r['effort']} | max turns: {turns} | power group: {r['group']}",
    ])


def format_task_force(tid, tf):
    lines = [f"{tf['title']} - id: {tid}", f"  {tf['summary']}", f"  Flow: {' -> '.join(tf['flow'])}"]
    for k, v in tf["params"].items():
        lines.append(f"  Setting {k}: {v}")
    for m in tf["members"]:
        lines.append(f"  - {m['title']} ({m['role']}): {m['duty']}")
    return "\n".join(lines)


def format_profile(name):
    p = PROFILES[name]
    return f"{name}{' (default)' if name == DEFAULT_PROFILE else ''} - {p['summary']}"


def explain_all():
    parts = ["ROLES (power order, rank 1 = strongest; [core] = recommended for every project)", ""]
    parts += [format_role(r) + "\n" for r in ROLES]
    parts += ["CHALLENGERS", CHALLENGER_TEXT, "", "TASK FORCES", ""]
    parts += [format_task_force(t, tf) + "\n" for t, tf in TASK_FORCES.items()]
    parts += ["PROFILES (troupe init --profile <name>)"] + ["  " + format_profile(n) for n in PROFILES] + [""]
    found, _ = themes.load_all()
    parts += ["THEMES (troupe init --theme <name>; `troupe explain themes` for details)"]
    parts += [f"  {t['name']}: {t['description']}" for t in found.values()]
    return "\n".join(parts)


def run(argv):
    args = [a for a in argv if not a.startswith("-")]
    if not args:
        print(explain_all())
        return 0
    key = args[0].lower().replace("-", "_").replace(" ", "_")
    if key in ("theme", "themes"):
        print(themes.explain())
        return 0
    if key in ("profile", "profiles"):
        print("\n".join(format_profile(n) for n in PROFILES))
        return 0
    found, _ = themes.load_all()
    for r in ROLES:
        titles = {t["titles"].get(r["key"], "").lower().replace(" ", "_") for t in found.values()}
        if key in (r["key"], r["title"].lower().replace(" ", "_")) or key in titles:
            print(format_role(r, found.get("kingdom")))
            return 0
    if key in TASK_FORCES:
        print(format_task_force(key, TASK_FORCES[key]))
        return 0
    if key in ("challenger", "challengers"):
        print(CHALLENGER_TEXT)
        return 0
    print(f"unknown role: {args[0]}\nroles: {', '.join(ROLE_KEYS)}\ntask forces: {', '.join(TASK_FORCES)}\n"
          "also: themes, profiles", file=sys.stderr)
    return 2
