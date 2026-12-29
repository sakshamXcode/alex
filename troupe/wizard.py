"""`troupe init`: choose profile, theme, roles, copies, task forces, names and models; write roster.json; render."""
import copy
import json
import os
import sys

from . import catalog, paths, render, themes

GITIGNORE_LINES = [".troupe/runs/", ".troupe/state/", ".troupe/scrub_terms.txt"]

INTRO = [
    "troupe gives your AI coding tools a small troupe of named workers with ranks.",
    "One orchestrator (rank 1) routes each order; cheaper workers scout, build, judge and audit.",
    "Every claim is checked against evidence, and every worker is rated on claimed-vs-actual.",
    "Workers read a lessons file before each task and write one new lesson after, so the team learns your repo.",
    "This wizard writes .troupe/roster.json, then renders agent files for Claude Code, Codex and Gemini.",
]


# ---------------------------------------------------------------- config

def apply_profile(cfg, name):
    """Set roles, morale and task forces from a profile (lite | standard | full)."""
    prof = catalog.PROFILES[name]
    cfg["profile"] = name
    cfg["roles"] = {k: (1 if k in prof["roles"] else 0) for k in catalog.ROLE_KEYS}
    cfg["morale"] = prof["morale"]
    for tid in cfg["task_forces"]:
        cfg["task_forces"][tid]["enabled"] = tid in prof["task_forces"]
    return cfg


def default_config(profile=catalog.DEFAULT_PROFILE):
    cfg = {
        "profile": profile,
        "theme": "kingdom",
        "morale": True,
        "targets": list(catalog.TARGETS),
        "models": copy.deepcopy(catalog.DEFAULT_MODELS),
        "roles": {},
        "task_forces": {tid: dict({"enabled": False}, **copy.deepcopy(tf["params"]))
                        for tid, tf in catalog.TASK_FORCES.items()},
        "names": {},
        "custom": [],   # user-defined workers: {"title", "duty", "like": base role key, "tier"?}
    }
    return apply_profile(cfg, profile)


def merge_config(cfg, extra):
    if extra.get("profile") in catalog.PROFILES:
        apply_profile(cfg, extra["profile"])   # the profile sets the base; explicit keys below adjust it
    for key, val in extra.items():
        if key == "profile":
            continue
        if key in ("roles", "names") and isinstance(val, dict):
            cfg[key].update(val)
        elif key == "models" and isinstance(val, dict):
            for tgt, tiers in val.items():
                cfg["models"].setdefault(tgt, {}).update(tiers)
        elif key == "custom" and isinstance(val, list):
            cfg["custom"] = [c for c in val if isinstance(c, dict) and c.get("title") and c.get("duty")]
        elif key == "task_forces" and isinstance(val, dict):
            for tid, tfc in val.items():
                cfg["task_forces"].setdefault(tid, {}).update(tfc)
        else:
            cfg[key] = val
    return cfg


def resolve_theme(name):
    """Theme dict for a name; plain when the name is unknown (e.g. a deleted user theme)."""
    found, _ = themes.load_all()
    return found.get(name) or found["plain"]


# ---------------------------------------------------------------- specs and roster

def _spec(spec_id, role_key, theme, used, cfg, title=None, tier=None, duty=None, tf=None, lane=None):
    r = catalog.role(role_key)
    base = cfg["names"].get(spec_id) or catalog.suggest_base(theme, role_key, used, title)
    if cfg["names"].get(spec_id):
        used.add(base)
    return {
        "id": spec_id, "role": role_key, "base": base,
        "title": catalog.display_title(theme, role_key, title),
        "tier": tier or r["tier"], "effort": r["effort"], "max_turns": r["max_turns"],
        "tools": list(r["tools"]), "duty": duty or r["duty"], "task_force": tf, "lane": lane,
        "group": r["group"],
    }


def make_specs(cfg):
    """Every worker that will exist, in creation order, with suggested (or configured) base names."""
    theme, used, specs = resolve_theme(cfg["theme"]), set(), []
    for key in catalog.ROLE_KEYS:
        for i in range(int(cfg["roles"].get(key, 0))):
            specs.append(_spec(f"{key}#{i + 1}", key, theme, used, cfg))
    for i, c in enumerate(cfg.get("custom") or []):
        like = c.get("like") if c.get("like") in catalog.ROLE_KEYS else "builder"
        spec_id = f"custom#{i + 1}"
        if not cfg["names"].get(spec_id):
            cfg["names"][spec_id] = catalog._slug(c["title"]) or f"Custom_{i + 1}"
        spec = _spec(spec_id, like, theme, used, cfg, c["title"], c.get("tier"), c["duty"])
        spec["title"] = c["title"]
        specs.append(spec)
    for tid, tf in catalog.TASK_FORCES.items():
        tfc = cfg["task_forces"].get(tid, {})
        if not tfc.get("enabled"):
            continue
        for m in tf["members"]:
            if m.get("per_lane"):
                for lane in tfc.get("lanes", tf["params"].get("lanes", [])):
                    specs.append(_spec(f"{tid}:{m['kind']}:{lane}", m["role"], theme, used, cfg, m["title"], m.get("tier"),
                                       m["duty"].format(lane=lane), tid, lane))
                continue
            count = int(tfc.get(m["count_param"], 3)) if m.get("count_param") else m.get("count", 1)
            for i in range(count):
                specs.append(_spec(f"{tid}:{m['kind']}#{i + 1}", m["role"], theme, used, cfg, m["title"], m.get("tier"),
                                   m["duty"], tid, m["lane"]))
    return specs


def _assign_suits(specs, theme, prev):
    """Build-order numbers for a build-numbering theme: {spec id: (suit number or None, base)} plus the next free number.
    A number is fixed when its spec first appears (kept from the previous roster) and is never reused."""
    old, nxt = {}, 1
    if isinstance(prev, dict) and prev.get("theme") == theme["name"]:
        old = {w["spec"]: w["suit"] for w in prev.get("workers", []) if w.get("spec") and isinstance(w.get("suit"), int)}
        nxt = max([int(prev.get("next_suit") or 1)] + [n + 1 for n in old.values()])
    out = {}
    for s in specs:
        fixed = (theme.get("fixed_names") or {}).get(s["role"]) if s["id"] == f"{s['role']}#1" and not s["task_force"] else None
        if fixed:
            out[s["id"]] = (None, fixed)
            continue
        if s["id"] not in old:
            old[s["id"]] = nxt
            nxt += 1
        out[s["id"]] = (old[s["id"]], f"{theme['suit_prefix']}{old[s['id']]}")
    return out, nxt


def build_roster(cfg, specs=None, prev=None):
    specs = specs if specs is not None else make_specs(cfg)
    theme = resolve_theme(cfg["theme"])
    suits, next_suit = _assign_suits(specs, theme, prev) if theme.get("build_numbering") else ({}, None)
    ordered = sorted(enumerate(specs), key=lambda t: (t[1]["group"], t[0]))
    workers = []
    for rank, (_, s) in enumerate(ordered, 1):
        if s["id"] in suits:
            num, base = suits[s["id"]]
            w = {"rank": rank, "role": s["role"], "base": base, "name": base, "spec": s["id"], "suit": num}
        else:
            w = {"rank": rank, "role": s["role"], "base": s["base"], "name": f"{s['base']}_{rank}"}
        for k in ("title", "tier", "effort", "max_turns", "tools", "duty", "task_force", "lane"):
            w[k] = s[k]
        workers.append(w)
    forces = []
    for tid, tf in catalog.TASK_FORCES.items():
        tfc = cfg["task_forces"].get(tid, {})
        if not tfc.get("enabled"):
            continue
        entry = {"id": tid, "lanes": list(tfc.get("lanes", [])) if "lanes" in tfc else [],
                 "members": [w["name"] for w in workers if w["task_force"] == tid], "flow": list(tf["flow"])}
        if "scouts" in tfc:
            entry["scouts"] = int(tfc["scouts"])
        forces.append(entry)
    profile = cfg.get("profile") if cfg.get("profile") in catalog.PROFILES else catalog.DEFAULT_PROFILE
    roster = {
        "version": 1, "profile": profile, "theme": cfg["theme"], "morale": bool(cfg["morale"]),
        "morale_words": themes.morale_words(resolve_theme(cfg["theme"])),
        "hooks": list(catalog.PROFILES[profile]["hooks"]), "targets": list(cfg["targets"]),
        "models": cfg["models"], "workers": workers, "task_forces": forces,
        "paid_patterns": list(catalog.DEFAULT_PAID_PATTERNS), "learning": dict(catalog.DEFAULT_LEARNING),
    }
    if next_suit is not None:
        roster["next_suit"] = next_suit
    return roster


# ---------------------------------------------------------------- io helpers

def ask(prompt, default=""):
    try:
        ans = input(f"{prompt} [{default}] " if default != "" else f"{prompt} ").strip()
    except EOFError:
        return default
    return ans or default


def ask_yes(prompt, default=True):
    ans = ask(f"{prompt} (y/n)", "y" if default else "n").lower()
    return ans.startswith("y")


def ask_int(prompt, default):
    try:
        return max(0, int(ask(prompt, str(default))))
    except ValueError:
        return default


def update_gitignore(root):
    path = os.path.join(root, ".gitignore")
    text = ""
    if os.path.exists(path):
        with open(path, "r", newline="", encoding="utf-8") as fh:
            text = fh.read()
    have = {ln.strip() for ln in text.splitlines()}
    missing = [ln for ln in GITIGNORE_LINES if ln not in have]
    if not missing:
        return
    nl = "\r\n" if "\r\n" in text else "\n"
    if text and not text.endswith("\n"):
        text += nl
    text += nl.join(missing) + nl
    with open(path, "w", newline="", encoding="utf-8") as fh:
        fh.write(text)


# ---------------------------------------------------------------- interactive flow

def create_theme():
    """Let the user build a theme: a name plus a title per role (Enter = keep the role title). Saved in this repo."""
    name = themes.slug(ask("    Theme name (letters, digits, _ or -)?", "")).lower().replace("_", "-")
    if not themes.THEME_NAME.match(name) or name in themes.BUILTIN:
        print("    that name is not usable (or is built in); keeping the previous choice")
        return None
    label = ask("    Label?", name)
    desc = ask("    One-line description?", "")
    titles = {}
    for r in catalog.ROLES:
        t = ask(f"    Title for {r['title']}?", r["title"])
        if t and t != r["title"]:
            titles[r["key"]] = t
    path = themes.save_repo_theme(name, label, desc, titles)
    print(f"    saved {path}")
    return name


def interactive(cfg, args_set):
    print("\n".join(INTRO))
    print()
    if "profile" not in args_set:
        print("Profiles (how much of the team to install):")
        for n in catalog.PROFILES:
            print("  " + catalog.format_profile(n))
        pick = ask("Profile?", cfg["profile"]).lower()
        if pick in catalog.PROFILES:
            apply_profile(cfg, pick)
        print()
    if "theme" not in args_set:
        found, problems = themes.load_all()
        print("Themes:")
        for t in found.values():
            print(f"  {t['name']:<10} {t['description']}")
        for p in problems:
            print(f"  (skipped: {p})")
        print("  new        create your own theme now (saved in .troupe/themes/)")
        theme = ask("Theme?", cfg["theme"]).lower()
        if theme == "new":
            theme = create_theme() or cfg["theme"]
        cfg["theme"] = theme if theme in themes.load_all()[0] else cfg["theme"]
    print("\nRoles ([core] = recommended):\n")
    for r in catalog.ROLES:
        print(catalog.format_role(r, resolve_theme(cfg["theme"])) + "\n")
    print("Choose how many copies of each role (0 = skip). The orchestrator is the main session: keep 1.")
    for r in catalog.ROLES:
        cfg["roles"][r["key"]] = ask_int(f"  {r['title']}{' [core]' if r['core'] else ''} copies?", cfg["roles"].get(r["key"], 0))
    print("\nDefine your own workers from these ideas (e.g. a 'Security reviewer' like the auditor).")
    while ask_yes("  Add a custom worker?", False):
        title = ask("    Title?", "")
        duty = ask("    What exactly does it do (one sentence)?", "")
        like = ask(f"    Works like which role for tools and power order ({', '.join(catalog.ROLE_KEYS)})?", "builder")
        tier = ask("    Model tier (small, medium, large)?", catalog.role(like)["tier"] if like in catalog.ROLE_KEYS else "medium")
        if title and duty:
            cfg["custom"].append({"title": title, "duty": duty, "like": like if like in catalog.ROLE_KEYS else "builder",
                                  "tier": tier if tier in catalog.TIERS else None})
    print("\n" + catalog.CHALLENGER_TEXT + "\n")
    for tid, tf in catalog.TASK_FORCES.items():
        print(catalog.format_task_force(tid, tf) + "\n")
        tfc = cfg["task_forces"][tid]
        tfc["enabled"] = ask_yes(f"Enable {tf['title']}?", tfc.get("enabled", False))
        if not tfc["enabled"]:
            continue
        if "lanes" in tfc:
            raw = ask("  Lane names, comma separated (planners never overlap lanes)?", ",".join(tfc["lanes"]))
            lanes = [x.strip() for x in raw.split(",") if x.strip()]
            tfc["lanes"] = lanes or tfc["lanes"]
        if "scouts" in tfc:
            tfc["scouts"] = max(2, ask_int("  How many competing scouts?", tfc["scouts"]))
    specs = make_specs(cfg)
    print("\nName your workers (Enter = suggested). Use letters, digits and underscores; the rank number is added for you.")
    names = {}
    for s in ([] if resolve_theme(cfg["theme"]).get("build_numbering") else specs):
        ans = ask(f"  {s['title']} ({s['role']}{', ' + s['lane'] if s['lane'] else ''})", s["base"])
        names[s["id"]] = catalog._slug(ans) or s["base"]
    cfg["names"].update(names)
    if "targets" not in args_set:
        raw = ask("\nAI tools to configure (claude, codex, gemini; comma separated)?", ",".join(cfg["targets"]))
        picked = [t.strip() for t in raw.split(",") if t.strip() in catalog.TARGETS]
        cfg["targets"] = picked or cfg["targets"]
    for tgt in cfg["targets"]:
        print(f"\nModels for {tgt} (small = lookups, medium = most work, large = deep design):")
        for tier in catalog.TIERS:
            cfg["models"][tgt][tier] = ask(f"  {tgt} {tier} model?", cfg["models"][tgt][tier])
    words = themes.morale_words(resolve_theme(cfg["theme"]))
    cfg["morale"] = ask_yes(f"\nTurn morale on ({words['reward']}, {words['penalty']}, emotion board)?", cfg["morale"])
    return cfg


# ---------------------------------------------------------------- entry

def run(argv):
    args = list(argv)
    use_defaults, config_file, theme, targets, profile = False, None, None, None, None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--defaults":
            use_defaults = True
        elif a in ("--config", "--theme", "--targets", "--profile") and i + 1 < len(args):
            i += 1
            if a == "--config":
                config_file = args[i]
            elif a == "--theme":
                theme = args[i]
            elif a == "--profile":
                profile = args[i]
            else:
                targets = args[i]
        elif a in ("-h", "--help"):
            print("usage: troupe init [--defaults] [--config file.json] [--profile lite|standard|full] "
                  "[--theme <name>] [--targets claude,codex,gemini]\nthemes: `troupe explain themes`")
            return 0
        else:
            print(f"unknown argument: {a}", file=sys.stderr)
            return 2
        i += 1

    if profile and profile not in catalog.PROFILES:
        print(f"unknown profile: {profile} (lite, standard, full)", file=sys.stderr)
        return 2
    cfg = default_config()
    given = set()
    if profile:
        apply_profile(cfg, profile)   # before the config file, so the file's roles adjust it
        given.add("profile")
    if config_file:
        with open(config_file, "r", encoding="utf-8") as fh:
            extra = json.load(fh)
        if profile:
            extra.pop("profile", None)
        merge_config(cfg, extra)
    if theme:
        if theme not in themes.load_all()[0]:
            print(f"unknown theme: {theme}; run `troupe explain themes`", file=sys.stderr)
            return 2
        cfg["theme"] = theme
        given.add("theme")
    if targets:
        picked = [t.strip() for t in targets.split(",") if t.strip()]
        bad = [t for t in picked if t not in catalog.TARGETS]
        if bad or not picked:
            print(f"unknown target: {','.join(bad) or targets}", file=sys.stderr)
            return 2
        cfg["targets"] = picked
        given.add("targets")

    root = paths.repo_root()
    roster_path = os.path.join(paths.repo_dir(root), "roster.json")
    noninteractive = use_defaults or config_file is not None
    if not noninteractive:
        if os.path.exists(roster_path) and not ask_yes("A roster already exists and will be replaced. Continue?", False):
            return 1
        interactive(cfg, given)

    prev = None
    if os.path.exists(roster_path):
        try:
            with open(roster_path, encoding="utf-8") as fh:
                prev = json.load(fh)
        except (OSError, ValueError):
            prev = None
    roster = build_roster(cfg, prev=prev)
    with open(roster_path, "w", encoding="utf-8") as fh:
        json.dump(roster, fh, indent=2)
        fh.write("\n")
    update_gitignore(root)
    print(f"wrote {roster_path} ({len(roster['workers'])} workers)")
    return render.render_all(roster, root)
