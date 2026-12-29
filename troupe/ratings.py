"""Claimed-vs-actual ratings, per-worker averages and the optional morale board. Stdlib only.

RATINGS.md log rows: | date | order | worker | claimed | actually | score | lesson |
`worker` is stored as the base name (no rank number) so renumbering never loses history.
Usage: rate <worker> <score> --claimed .. --actual .. --lesson .. [--order ..] [--lashes|--strikes N]
       refresh
"""
import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict

from troupe import learning, paths, themes

LOG_HEADER = "## Log"
AVG_START, AVG_END = "<!-- AVERAGES_START -->", "<!-- AVERAGES_END -->"
RUBRIC = """# Ratings

Each worker is rated on what it CLAIMED against what was ACTUALLY true.

## Rubric
- 10: claim fully true, nothing missed, no rework
- 8: claim true with a minor gap
- 6: partly true, rework needed
- 4: claim false or key part missing

## Averages
""" + AVG_START + "\n" + AVG_END + """

""" + LOG_HEADER + """
| date | order | worker | claimed | actually | score | lesson |
|---|---|---|---|---|---|---|
"""
GOLD = {10: 10, 9: 7, 8: 5, 7: 3}


def morale_header(words):
    return f"| Worker | {words['reward'].capitalize()} | {words['penalty'].capitalize()} | Mood | Last score |\n|---|---|---|---|---|\n"


def _cell(text):
    return re.sub(r"\s+", " ", str(text or "")).replace("|", "/").strip()


def _roster(cwd):
    try:
        with open(os.path.join(paths.repo_dir(cwd), "roster.json"), encoding="utf-8") as fh:
            return json.load(fh) or {}
    except Exception:
        return {}


def read_scores(path):
    scores = defaultdict(list)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    log = text.split(LOG_HEADER, 1)[1] if LOG_HEADER in text else ""
    for line in log.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 7 or not re.fullmatch(r"\d+(\.\d+)?", cells[5]):
            continue
        scores[paths.base_name(cells[2])].append(float(cells[5]))
    return text, scores


def ensure_ratings(cwd):
    path = paths.repo_file("RATINGS.md", cwd)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(RUBRIC)
    return path


def mood(score):
    if score >= 9:
        return "\U0001F929"   # star-struck
    if score >= 8:
        return "\U0001F60A"   # smiling
    if score >= 7:
        return "\U0001F610"   # neutral
    if score >= 5:
        return "\U0001F61F"   # worried
    return "\U0001F62D"       # crying


def gold_for(score):
    return GOLD.get(int(round(score)), 10 if score >= 10 else 0)


def update_morale(cwd, base, score, lashes):
    path = paths.repo_file("MORALE.md", cwd)
    board = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            morale_lines = fh.read().splitlines()
        for line in morale_lines:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 5 and re.fullmatch(r"\d+", cells[1]) and re.fullmatch(r"\d+", cells[2]):
                board[cells[0]] = [int(cells[1]), int(cells[2])]
    gold, lash = board.get(base, [0, 0])
    board[base] = [gold + gold_for(score), lash + lashes]
    rows = ""
    for name in sorted(board, key=lambda n: -board[n][0]):
        g, l = board[name]
        last = score if name == base else _last_score(path, name)
        rows += f"| {name} | {g} | {l} | {mood(float(last))} | {last} |\n"
    with open(path, "w", encoding="utf-8") as fh:
        words = themes.morale_words(_roster(cwd))
        fh.write(f"# Morale\n\n{words['reward'].capitalize()} rises with good work; {words['penalty']} mark a challenged claim "
                 "the worker could not prove.\n\n" + morale_header(words) + rows)


def _last_score(path, name):
    try:
        with open(path, encoding="utf-8") as fh:
            morale_lines = fh.read().splitlines()
        for line in morale_lines:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells and cells[0] == name and len(cells) >= 5:
                return cells[4]
    except Exception:
        pass
    return "0"


def rate(args, cwd):
    base = paths.base_name(args.worker)
    path = ensure_ratings(cwd)
    row = "| " + " | ".join([
        time.strftime("%Y-%m-%d"), _cell(args.order), base, _cell(args.claimed), _cell(args.actual),
        f"{args.score:g}", _cell(args.lesson)]) + " |\n"
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(("" if text.endswith("\n") else "\n") + row)
    if args.lesson:
        lesson = os.path.join(paths.repo_dir(cwd), "lessons", f"{base}.md")
        if not os.path.exists(lesson):
            with open(lesson, "w", encoding="utf-8") as fh:
                fh.write(f"# Lessons for {base}\nRead before every task. One line per lesson, newest last.\n\n")
        with open(lesson, "a", encoding="utf-8") as fh:
            fh.write(f"- {time.strftime('%Y-%m-%d')}: {_cell(args.lesson)}\n")
    if _roster(cwd).get("morale"):
        update_morale(cwd, base, args.score, args.lashes)
    if args.score <= 6:
        learning.record_surprise(cwd, f"{base} rated {args.score:g}: {_cell(args.actual)[:120]}")
    refresh(cwd)
    print(f"rated {base}: {args.score:g}")
    return 0


def refresh(cwd=None):
    path = ensure_ratings(cwd)
    text, scores = read_scores(path)
    rows = ["| Worker | Avg score | Tasks rated |", "|---|---|---|"]
    for name in sorted(scores, key=lambda n: -sum(scores[n]) / len(scores[n])):
        values = scores[name]
        rows.append(f"| {name} | {sum(values) / len(values):.1f} | {len(values)} |")
    block = f"{AVG_START}\n" + "\n".join(rows) + f"\n{AVG_END}"
    if AVG_START in text and AVG_END in text:
        text = re.sub(re.escape(AVG_START) + r".*?" + re.escape(AVG_END), lambda m: block, text, flags=re.S)
    else:
        text = text.replace(LOG_HEADER, f"## Averages\n{block}\n\n{LOG_HEADER}", 1) if LOG_HEADER in text \
            else text + f"\n## Averages\n{block}\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    _refresh_roster(cwd, scores)
    return "\n".join(rows)


def _refresh_roster(cwd, scores):
    path = paths.repo_file("ROSTER.md", cwd)
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    avg_col = None
    for i, line in enumerate(lines):
        if line.startswith("|") and avg_col is None:
            cells = line.split("|")
            for j, cell in enumerate(cells):
                if cell.strip().lower().startswith("avg"):
                    avg_col = j
            continue
        if avg_col is None or not line.startswith("|"):
            continue
        cells = line.split("|")
        if len(cells) <= avg_col or set(line.replace("|", "").strip()) <= set("-: "):
            continue
        name = next((paths.base_name(c) for c in cells[1:avg_col] if paths.base_name(c) in scores), None)
        if name is None:
            if any(re.search(r"[A-Za-z]", c) for c in cells[1:avg_col]):
                cells[avg_col] = " - "
                lines[i] = "|".join(cells)
            continue
        values = scores[name]
        cells[avg_col] = f" {sum(values) / len(values):.1f} ({len(values)}) "
        lines[i] = "|".join(cells)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def run(argv):
    argv = list(argv)
    cmd = argv.pop(0) if argv else "refresh"
    cwd = os.getcwd()
    try:
        if cmd == "refresh":
            print(refresh(cwd))
            return 0
        if cmd == "rate":
            ap = argparse.ArgumentParser(prog="troupe rate")
            ap.add_argument("worker")
            ap.add_argument("score", type=float)
            ap.add_argument("--claimed", default="")
            ap.add_argument("--actual", default="")
            ap.add_argument("--lesson", default="")
            ap.add_argument("--order", default="")
            ap.add_argument("--lashes", "--strikes", "--penalty", dest="lashes", type=int, default=0)
            return rate(ap.parse_args(argv), cwd)
    except SystemExit as exc:
        return int(exc.code or 0)
    print("usage: troupe rate <worker> <score> --claimed .. --actual .. --lesson ..\n       troupe ratings",
          file=sys.stderr)
    return 2
