"""Themes: how workers are titled and named, and the words morale uses. Pure data plus loaders. Stdlib only.

Built-in themes live here. Users add their own as JSON files:
    ~/.troupe/themes/*.json   (machine-wide, via paths.troupe_home())
    <repo>/.troupe/themes/*.json   (this repo; wins over the machine-wide one)
A theme file looks like:
    {"name": "pirates", "label": "Pirate crew", "description": "One line.",
     "titles": {"orchestrator": "Captain", "builder": "Deckhand"},
     "names": {"builder": ["Ned", "Pip"]}, "name_pool": ["Ned", "Pip", "Jack"],
     "morale": {"reward": "doubloons", "penalty": "planks"}}
Optional: "numbering": "build" names workers <suit_prefix><N> in creation order (see the built-in ogat theme).
Only "titles" is needed; every role without a title falls back to its plain role title.
"""
import glob
import json
import os
import re

from . import paths

DEFAULT_MORALE = {"reward": "points", "penalty": "strikes"}
THEME_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

_KINGDOM_NAMES = {
    "orchestrator": ["Birbal", "Todar_Mal", "Raja_Man", "Abul_Fazl"],
    "muster": ["Mangal_Singh", "Veer_Pratap", "Jai_Singh", "Hari_Singh", "Bhim_Singh"],
    "architect": ["Vishwanath", "Shilpi_Das", "Anant_Rao", "Kamal_Nath", "Dhruv_Sharma", "Ishwar_Lal", "Madan_Roy", "Gopi_Nath"],
    "judge": ["Lalit_Prasad", "Dharam_Pal", "Nyay_Mitra", "Satya_Dev", "Ram_Avtar"],
    "treasurer": ["Pyare_Lal", "Dhan_Raj", "Lakshmi_Das", "Kuber_Nath", "Mohan_Seth"],
    "builder": ["Kallu_Ram", "Hira_Lal", "Bhura_Ram", "Chhotey_Lal", "Sukh_Ram", "Dina_Nath", "Ratan_Lal", "Bansi_Dhar"],
    "auditor": ["Ganesh_Dutt", "Ram_Kishan", "Madho_Das", "Tulsi_Ram", "Shiv_Charan"],
    "scout": ["Kishan_Lal", "Bhairav_Singh", "Chandu_Ram", "Rampal_Singh", "Gulab_Rai", "Hanuman_Das", "Fakir_Chand", "Nanhe_Khan"],
    "recruiter": ["Phool_Chand", "Prem_Chand", "Munna_Lal", "Chiranji_Lal"],
    "budget_keeper": ["Hari_Ram", "Dev_Raj", "Ganga_Ram", "Mool_Chand"],
    "challenger": ["Bhola_Nath", "Vikram_Sen", "Kartar_Singh", "Raghu_Nandan", "Arjun_Dev", "Shyam_Lal"],
    "helper": ["Gopal_Das", "Mohan_Lal", "Kesar_Singh", "Ram_Prasad", "Sita_Ram", "Jagdish_Rai", "Naresh_Pal", "Om_Prakash",
               "Dayal_Chand", "Bhagwan_Das"],
}

BUILTIN = {
    "kingdom": {
        "label": "Kingdom",
        "description": "Hindi court titles (Diwan, Mistri, ...) with Indian names; morale is gold and lashes.",
        "titles": {"orchestrator": "Diwan", "muster": "Senapati", "architect": "Vastukar", "judge": "Nyayadhish",
                   "treasurer": "Khazanchi", "builder": "Mistri", "auditor": "Lekhapal", "scout": "Guptchar",
                   "recruiter": "Munshi", "budget_keeper": "Koshpal", "challenger": "Pariksheek", "helper": "Sahayak"},
        "names": _KINGDOM_NAMES,
        "morale": {"reward": "gold", "penalty": "lashes"},
    },
    "starship": {
        "label": "Starship",
        "description": "Bridge crew titles (Captain, Engineer, ...) with a small pool of call-signs; morale is points and strikes.",
        "titles": {"orchestrator": "Captain", "muster": "First Officer", "architect": "Navigator", "judge": "Science Officer",
                   "treasurer": "Quartermaster", "builder": "Engineer", "auditor": "Inspector", "scout": "Pathfinder",
                   "recruiter": "Personnel Officer", "budget_keeper": "Supply Officer", "challenger": "Tactical Officer",
                   "helper": "Cadet"},
        "name_pool": ["Vega", "Orion", "Lyra", "Nova", "Altair", "Sirius", "Rigel", "Cassia", "Draco", "Aria", "Talos", "Zeta"],
    },
    "studio": {
        "label": "Studio",
        "description": "Film crew titles (Director, Editor, Critic, ...) with first names; morale is points and strikes.",
        "titles": {"orchestrator": "Director", "muster": "Producer", "architect": "Screenwriter", "judge": "Editor",
                   "treasurer": "Line Producer", "builder": "Crew Lead", "auditor": "Critic", "scout": "Researcher",
                   "recruiter": "Casting Director", "budget_keeper": "Unit Manager", "challenger": "Script Doctor",
                   "helper": "Runner"},
        "name_pool": ["Maya", "Leo", "Ines", "Omar", "Tess", "Ravi", "Nina", "Felix", "June", "Hugo", "Iris", "Sam"],
    },
    "guild": {
        "label": "Guild",
        "description": "Craft guild titles (Guildmaster, Artisan, Scribe, ...) with first names; morale is points and strikes.",
        "titles": {"orchestrator": "Guildmaster", "muster": "Steward", "architect": "Draughtsman", "judge": "Assessor",
                   "treasurer": "Purser", "builder": "Artisan", "auditor": "Warden", "scout": "Scout",
                   "recruiter": "Apprentice Master", "budget_keeper": "Bursar", "challenger": "Examiner",
                   "helper": "Scribe"},
        "name_pool": ["Alder", "Bram", "Cora", "Doran", "Edda", "Fenn", "Gwen", "Holt", "Ivo", "Jory", "Kestrel", "Lund"],
    },
    "ogat": {
        "label": "OGAT",
        "description": "A.L.E.X and the OGAT suits \u2014 build-order numbering like Iron Man's Mark suits.",
        "titles": {"orchestrator": "A.L.E.X", "muster": "Muster suit", "architect": "Architect suit", "judge": "Judge suit",
                   "treasurer": "Treasurer suit", "builder": "Builder suit", "auditor": "Auditor suit", "scout": "Scout suit",
                   "recruiter": "Recruiter suit", "budget_keeper": "Budget suit", "challenger": "Challenger suit",
                   "helper": "Helper suit"},
        "numbering": "build", "suit_prefix": "OGAT-", "fixed_names": {"orchestrator": "ALEX"},
    },
    "plain": {
        "label": "Plain",
        "description": "Role titles only (Builder, Judge, ...); workers are told apart by rank number.",
        "titles": {},
    },
    "custom": {
        "label": "Custom",
        "description": "You name every worker yourself during `troupe init`; role titles are the starting point.",
        "titles": {},
    },
}


def slug(text):
    out = "".join(c if c.isalnum() else "_" for c in str(text).strip())
    while "__" in out:
        out = out.replace("__", "_")
    return out.strip("_")


def _clean(name, raw, source):
    """Validate one theme dict. Returns (theme or None, [problems])."""
    problems = []
    if not isinstance(raw, dict):
        return None, ["top level is not a JSON object"]
    titles = {}
    if raw.get("titles") is not None and not isinstance(raw.get("titles"), dict):
        problems.append("'titles' is not an object; role titles used")
    for key, val in (raw.get("titles") or {}).items() if isinstance(raw.get("titles"), dict) else []:
        if isinstance(val, str) and val.strip():
            titles[str(key)] = val.strip()
        else:
            problems.append(f"title for '{key}' is not text; role title used")
    names = {}
    for key, val in (raw.get("names") or {}).items() if isinstance(raw.get("names"), dict) else []:
        pool = [slug(v) for v in val if isinstance(v, str) and slug(v)] if isinstance(val, list) else []
        if pool:
            names[str(key)] = pool
    pool = raw.get("name_pool")
    pool = [slug(v) for v in pool if isinstance(v, str) and slug(v)] if isinstance(pool, list) else []
    morale = dict(DEFAULT_MORALE)
    m = raw.get("morale")
    if isinstance(m, dict):
        for k in ("reward", "penalty"):
            if isinstance(m.get(k), str) and m[k].strip():
                morale[k] = m[k].strip()[:24]
    fixed = raw.get("fixed_names")
    fixed = {str(k): slug(v) for k, v in fixed.items() if isinstance(v, str) and slug(v)} if isinstance(fixed, dict) else {}
    prefix = raw.get("suit_prefix") if isinstance(raw.get("suit_prefix"), str) and raw.get("suit_prefix").strip() else "SUIT-"
    label = raw.get("label") if isinstance(raw.get("label"), str) and raw.get("label").strip() else name
    desc = raw.get("description") if isinstance(raw.get("description"), str) else ""
    return {"name": name, "label": label.strip(), "description": " ".join(desc.split()),
            "titles": titles, "names": names, "name_pool": pool, "morale": morale, "source": source,
            "build_numbering": raw.get("numbering") == "build", "suit_prefix": prefix.strip(), "fixed_names": fixed}, problems


def _builtin():
    out = {}
    for name, raw in BUILTIN.items():
        theme, _ = _clean(name, raw, "built-in")
        out[name] = theme
    return out


def theme_dirs(cwd=None):
    """(source label, folder) pairs, machine-wide first so the repo theme wins on a name clash."""
    home = os.path.join(paths.troupe_home(), "themes")
    repo = os.path.join(paths.repo_dir(cwd, create=False), "themes")
    return [("user", home), ("repo", repo)]


def load_all(cwd=None):
    """All themes by name plus a list of problems found in user files. Bad files never stop anything."""
    found, problems = _builtin(), []
    for source, folder in theme_dirs(cwd):
        for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
            stem = os.path.splitext(os.path.basename(path))[0].lower()
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError) as exc:
                problems.append(f"{path}: unreadable ({exc}); skipped")
                continue
            name = raw.get("name", stem) if isinstance(raw, dict) else stem
            name = str(name).strip().lower()
            if not THEME_NAME.match(name):
                problems.append(f"{path}: theme name '{name}' must be lowercase letters, digits, - or _ (max 32); skipped")
                continue
            theme, issues = _clean(name, raw, source)
            problems += [f"{path}: {p}" for p in issues]
            if theme is not None:
                found[name] = theme
    return found, problems


def get(name, cwd=None):
    """Theme by name, or None."""
    return load_all(cwd)[0].get(name)


def names_for(theme, role_key):
    """Name pool for a role: its own list, else the theme's shared pool rotated per role, else []."""
    own = (theme.get("names") or {}).get(role_key)
    if own:
        return list(own)
    pool = list(theme.get("name_pool") or [])
    if pool:
        shift = sum(map(ord, role_key)) % len(pool)
        return pool[shift:] + pool[:shift]
    return []


def morale_words(roster_or_theme):
    """{'reward','penalty'} for a roster (stored words, else its theme, else neutral) or a theme dict."""
    words = dict(DEFAULT_MORALE)
    stored = roster_or_theme.get("morale_words") or roster_or_theme.get("morale")
    if not isinstance(stored, dict) and roster_or_theme.get("theme") in BUILTIN:
        stored = BUILTIN[roster_or_theme["theme"]].get("morale")
    if isinstance(stored, dict):
        for k in words:
            if isinstance(stored.get(k), str) and stored[k].strip():
                words[k] = stored[k].strip()
    return words


def save_repo_theme(name, label, description, titles, cwd=None):
    """Write <repo>/.troupe/themes/<name>.json (used by the wizard's 'new theme'). Returns the path."""
    folder = os.path.join(paths.repo_dir(cwd), "themes")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{name}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"name": name, "label": label, "description": description, "titles": titles}, fh, indent=2)
        fh.write("\n")
    return path


def format_theme(theme):
    words = theme["morale"]
    lines = [f"{theme['name']} - {theme['label']} [{theme['source']}]", f"  {theme['description']}"]
    if theme["titles"]:
        lines.append("  Titles: " + ", ".join(f"{k}={v}" for k, v in theme["titles"].items()))
    else:
        lines.append("  Titles: role titles")
    has_names = bool(theme["names"] or theme["name_pool"])
    lines.append("  Names: " + ("from a name pool" if has_names else "none (role title + rank number)"))
    if theme.get("build_numbering"):
        lines.append(f"  Numbering: build order ({theme['suit_prefix']}N), fixed when a worker is created, never reused")
    lines.append(f"  Morale words: {words['reward']} / {words['penalty']}")
    return "\n".join(lines)


def explain(cwd=None):
    found, problems = load_all(cwd)
    parts = ["THEMES (use with `troupe init --theme <name>`)", ""]
    parts += [format_theme(t) + "\n" for t in found.values()]
    folders = " and ".join(f for _, f in theme_dirs(cwd))
    parts.append(f"Add your own as JSON in {folders}. Roles without a title use their role title.")
    if problems:
        parts += ["", "Problems found in theme files (they were skipped or repaired):"] + [f"  - {p}" for p in problems]
    return "\n".join(parts)
