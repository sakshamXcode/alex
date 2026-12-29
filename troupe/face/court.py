"""Kingdom (court) files: ledger, ratings, morale, roster parsers and the folded court state. Stdlib only."""
import json
import os
import re

LEDGER_RE = re.compile(r"^\s*[-*]\s*\[( |~|x|X)\]\s*(R\d+)\b[\s:.\-—]*(.*)$")
STATE = {" ": "open", "~": "waiting", "x": "done", "X": "done"}
TF_HEADING = re.compile(r"task[\s_-]*force", re.I)
TF_PAREN = re.compile(r"\(([A-Za-z_]+)\)")
INT_RE = re.compile(r"-?\d+(?:\.\d+)?")


def parse_ledger(text):
    """`- [ ] R1 text — evidence` lines -> [{id, state, text, evidence}]."""
    items = []
    for line in (text or "").splitlines():
        m = LEDGER_RE.match(line)
        if not m:
            continue
        body = m.group(3).strip()
        evidence = ""
        if " — " in body:
            body, evidence = body.rsplit(" — ", 1)
        items.append({"id": m.group(2), "state": STATE[m.group(1)], "text": body.strip(),
                      "evidence": evidence.strip()})
    return items


def ledger_state(items):
    if not items:
        return "queued"
    states = {i["state"] for i in items}
    if states == {"done"}:
        return "done"
    if "waiting" in states:
        return "waiting"
    return "working" if "done" in states else "queued"


def _cells(line):
    line = line.strip()
    if not line.startswith("|"):
        return None
    cells = [c.strip() for c in line.strip("|").split("|")]
    if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and any(cells):
        return None  # separator row
    return cells


def parse_tables(text):
    """Tolerant markdown tables -> [(heading, header_cells, [row_cells])]."""
    out, heading, header, rows = [], "", None, []

    def flush():
        if header is not None:
            out.append((heading, header, rows))

    for line in (text or "").splitlines():
        if line.startswith("#"):
            flush()
            heading, header, rows = line.lstrip("#").strip(), None, []
            continue
        if not line.strip().startswith("|"):
            if header is not None and line.strip() == "":
                flush()
                header, rows = None, []
            continue
        cells = _cells(line)
        if cells is None:
            continue
        if header is None:
            header = [c.lower() for c in cells]
        else:
            rows.append(cells)
    flush()
    return out


def _num(cell):
    m = INT_RE.search(cell or "")
    return float(m.group(0)) if m else None


def parse_ratings(text):
    """RATINGS.md rows `| date | order | worker | claimed | actually | score | lesson |`."""
    rows = []
    for _, header, body in parse_tables(text):
        if "worker" not in header:
            continue
        col = {name: i for i, name in enumerate(header)}

        def get(cells, *names):
            for n in names:
                i = col.get(n)
                if i is not None and i < len(cells):
                    return cells[i]
            return ""

        for cells in body:
            worker = get(cells, "worker")
            score = _num(get(cells, "score"))
            if not worker or score is None:
                continue
            rows.append({"date": get(cells, "date"), "order": get(cells, "order"), "worker": worker,
                         "claimed": get(cells, "claimed"), "actually": get(cells, "actually", "actual"),
                         "score": score, "lesson": get(cells, "lesson")})
    return rows


def parse_morale(text):
    """MORALE.md board rows -> {worker: {gold, lashes, emotion, last_score}}; later tables update earlier ones."""
    out = {}
    for _, header, body in parse_tables(text):
        if not header or "worker" not in header[0]:
            continue
        col = {name: i for i, name in enumerate(header)}

        def find(cells, *keys):
            for name, i in col.items():
                if any(k in name for k in keys) and i < len(cells):
                    return cells[i]
            return ""

        for cells in body:
            name = cells[0] if cells else ""
            if not name:
                continue
            gold = _num(find(cells, "gold"))
            lashes = _num(find(cells, "lash"))
            score = _num(find(cells, "score"))
            entry = out.setdefault(name, {"gold": 0, "lashes": 0, "emotion": "", "last_score": None})
            if gold is not None:
                entry["gold"] = gold
            if lashes is not None:
                entry["lashes"] = lashes
            if score is not None:
                entry["last_score"] = score
            emo = find(cells, "emotion")
            if emo:
                entry["emotion"] = emo
    return out


def parse_roster(text):
    """ROSTER.md worker rows -> [{no, worker, tier, duty, model, task_force}] (task_force from heading or tier '(PTF)')."""
    workers, section_tf = [], ""
    seen_tables = parse_tables(text)
    for heading, header, body in seen_tables:
        if "worker" not in header:
            continue
        col = {name: i for i, name in enumerate(header)}
        tf_head = heading if TF_HEADING.search(heading or "") else ""
        for cells in body:
            def get(*names):
                for n in names:
                    i = col.get(n)
                    if i is not None and i < len(cells):
                        return cells[i]
                return ""
            name = get("worker")
            if not name:
                continue
            tier = get("tier")
            m = TF_PAREN.search(tier)
            tf = (m.group(1) if m else "") or tf_head
            workers.append({"no": get("no."), "worker": name, "tier": tier, "duty": get("post / duty", "duty"),
                            "model": get("model"), "task_force": tf})
    return workers


def read_text(path, limit=400000):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def read_decree(path):
    """state/<session>.json -> {allow_commit, allow_push} (tolerant of missing keys)."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {"allow_commit": bool(data.get("allow_commit")), "allow_push": bool(data.get("allow_push"))}


class Court:
    """Folded court state, built from events (kinds: ledger_update, rating, morale, message, alert, ...)."""

    def __init__(self):
        self.ledgers = {}      # session -> {"items": [...], "updated": ts}
        self.ratings = []      # newest last, capped
        self.morale = {}       # worker -> {gold, lashes, emotion, last_score}
        self.roster = []
        self.feed = []         # bus messages + hand-backs
        self.alerts = []
        self.decrees = {}      # session -> {allow_commit, allow_push}
        self.treasury = "unavailable"
        self.roster_changed = ""

    def fold(self, ev):
        kind, data = ev.get("kind"), ev.get("data") or {}
        if kind == "ledger_update" and ev.get("session"):
            self.ledgers[ev["session"]] = {"items": data.get("items") or [], "updated": ev.get("ts")}
        elif kind == "rating":
            self.ratings.append(dict(data, ts=ev.get("ts")))
            del self.ratings[:-300]
        elif kind == "morale":
            what = data.get("what")
            if what == "roster":
                self.roster = data.get("workers") or []
            elif what == "morale":
                self.morale = data.get("workers") or {}
            elif what == "decree" and ev.get("session"):
                self.decrees[ev["session"]] = data.get("decree") or {}
            elif what == "treasury":
                self.treasury = data.get("status") or "unavailable"
        elif kind == "roster_change":
            self.roster_changed = ev.get("ts") or ""
        elif kind == "message":
            self.feed.append({"ts": ev.get("ts"), "from": (ev.get("worker") or {}).get("name") or data.get("sender", ""),
                              "to": data.get("to", ""), "text": ev.get("summary", ""), "session": ev.get("session", "")})
            del self.feed[:-100]
        elif kind == "worker_end" and data.get("text"):
            self.feed.append({"ts": ev.get("ts"), "from": (ev.get("worker") or {}).get("name", ""),
                              "to": "", "text": str(data["text"])[:400], "session": ev.get("session", ""),
                              "handback": True})
            del self.feed[:-100]
        elif kind == "alert":
            self.alerts.append({"ts": ev.get("ts"), "session": ev.get("session", ""), "summary": ev.get("summary", ""),
                                "reason": data.get("reason", "")})
            del self.alerts[:-50]

    def task_force_of(self, name):
        """Task force of a worker (roster match on full name or base name), else ''."""
        base = re.sub(r"_\d+$", "", name or "")
        for w in self.roster:
            if w.get("task_force") and (w["worker"] == name or re.sub(r"_\d+$", "", w["worker"]) == base):
                return w["task_force"]
        return ""

    def snapshot(self):
        tf = {}
        for w in self.roster:
            if w.get("task_force"):
                tf.setdefault(w["task_force"], []).append(w["worker"])
        return {"ledgers": self.ledgers, "ratings": self.ratings[-100:], "morale": self.morale,
                "roster": self.roster, "task_forces": tf, "feed": self.feed[-60:], "alerts": self.alerts,
                "gates": {"decrees": self.decrees, "treasury": self.treasury},
                "roster_changed": self.roster_changed}
