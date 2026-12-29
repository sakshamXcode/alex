"""Source-linked guide Q&A. Local retrieval is free; Claude enrichment is explicit."""
import datetime
import json
import os
import re
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from troupe import osal, paths
from troupe.face import guide_content

_LOCK = threading.RLock()
_STOP = {"what", "when", "where", "which", "how", "does", "this", "that", "with", "from", "into", "have", "about", "work", "works", "system", "the", "and", "for", "are", "can", "why", "all", "file"}
_SOURCE_EXT = {".py", ".js", ".html", ".css", ".json", ".md"}


def knowledge_path():
    return os.path.join(paths.face_dir(), "guide_knowledge.json")


def _read():
    try:
        with open(knowledge_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def knowledge():
    with _LOCK:
        return list(reversed(_read()))


def _save(items):
    path = knowledge_path()
    fd, tmp = tempfile.mkstemp(prefix=".guide-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(items[-500:], fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        osal.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _words(text):
    return set(re.findall(r"[a-z][a-z0-9_]{2,}", str(text).lower())) - _STOP


def _rank(question, selection=""):
    query = _words(question + " " + selection[:500])
    docs = []
    for s in guide_content.SECTIONS:
        blob = " ".join([s["title"], s["summary"], *s["paragraphs"], *s["files"]])
        score = len(query & _words(blob)) + 3 * len(query & _words(s["title"]))
        docs.append((score, "section", s))
    for f in guide_content.catalog():
        blob = " ".join([f["path"], f["role"], f["flow"]])
        score = len(query & _words(blob)) + 4 * len(query & _words(f["path"]))
        docs.append((score, "file", f))
    for item in guide_content.FAQ:
        q, a, fs = item
        score = 2 * len(query & _words(q)) + len(query & _words(a))
        docs.append((score, "faq", item))
    docs.sort(key=lambda x: x[0], reverse=True)
    return [d for d in docs if d[0] > 0][:6]


def local_answer(question, selection="", source_path=""):
    question = str(question or "").strip()
    selection = str(selection or "").strip()[:1500]
    if not question or len(question) > 1200:
        raise ValueError("Write a question of at most 1,200 characters")
    ranked = _rank(question + " " + source_path, selection)
    if not ranked:
        return ("I could not find that in the current source guide. Try a file name, action, or component such as ears.py, SQLite bus, hooks, Face chat, or widgets. The guide will not invent an answer.", [])
    faq = next((obj for _, kind, obj in ranked if kind == "faq"), None)
    section = next((obj for _, kind, obj in ranked if kind == "section"), None)
    files = []
    if faq and ranked[0][1] == "faq":
        answer = faq[1]
        files.extend(faq[2])
    elif section:
        answer = section["summary"] + "\n\n" + "\n\n".join(section["paragraphs"][:3])
        files.extend(section["files"][:6])
    else:
        _, _, f = ranked[0]
        answer = f["path"] + ": " + f["role"] + "\n\nCall path: " + f["flow"]
        files.append(f["path"])
    for _, kind, f in ranked:
        if kind == "file" and f["path"] not in files:
            files.append(f["path"])
        if len(files) >= 8:
            break
    if source_path:
        source_file = next((f for f in guide_content.catalog() if f["path"] == source_path), None)
        if source_file:
            files = [source_path] + [f for f in files if f != source_path]
            if selection:
                answer = ("Your highlighted code is in " + source_path + ". " + source_file["role"] +
                          "\n\n" + answer)
    return answer[:7000], files[:8]


def ask(question, selection="", source_path=""):
    source_path = str(source_path or "")
    if source_path and source_path not in {f["path"] for f in guide_content.catalog()}:
        raise ValueError("source file is not in the guide catalog")
    answer, files = local_answer(question, selection, source_path)
    row = {"id": uuid.uuid4().hex, "at": datetime.datetime.now().astimezone().isoformat(),
           "question": str(question).strip(), "selection": str(selection or "").strip()[:1500],
           "source_path": source_path,
           "answer": answer, "files": files, "ai_answer": "", "ai_usage": None}
    with _LOCK:
        items = _read()
        items.append(row)
        _save(items)
    return row


def remove(item_id):
    with _LOCK:
        items = _read()
        kept = [x for x in items if x.get("id") != item_id]
        if len(kept) == len(items):
            return False
        _save(kept)
    return True


def source(path):
    allowed = {f["path"] for f in guide_content.catalog() if f["exists"]}
    if path not in allowed:
        raise ValueError("source file is not in the guide catalog")
    full = (guide_content.ROOT / path).resolve()
    if not full.is_relative_to(guide_content.ROOT.resolve()) or (full.suffix not in _SOURCE_EXT and path != "bin/troupe"):
        raise ValueError("source path is invalid")
    if full.stat().st_size > 350_000:
        raise ValueError("source file is too large for inline viewing")
    return {"path": path, "text": full.read_text(encoding="utf-8", errors="replace")}


def _claude_answer(row):
    from troupe.face.claude_chat import find_claude
    from troupe.alex import spending
    binary = find_claude()
    if not binary:
        raise RuntimeError("Claude CLI is unavailable. The local guide answer remains saved.")
    guide = guide_content.document()
    related = [s for s in guide["sections"] if any(f in row["files"] for f in s["files"])][:2]
    context = "\n\n".join(s["title"] + "\n" + "\n".join(s["paragraphs"]) for s in related)[:10000]
    prompt = ("Question: " + row["question"] + "\nSelected guide text: " + row["selection"][:1200] +
              "\nLocal source-linked answer:\n" + row["answer"][:4000] +
              "\nRelevant guide sections:\n" + context +
              "\nSource files: " + ", ".join(row["files"]) +
              "\nExplain plainly to a junior developer. Use only these facts; say when evidence is missing. "
              "Name the source files behind each part. Do not claim to have executed code.")
    cmd = [*osal.program(binary), "-p", "--output-format", "json", "--model", "haiku",
           "--tools", "", "--permission-mode", "dontAsk", "--permission-prompts", "none",
           "--no-session-persistence", "--max-budget-usd", "0.05", prompt]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        cwd=tempfile.gettempdir())
    if out.returncode:
        raise RuntimeError((out.stderr or "Claude could not answer")[-300:])
    try:
        payload = json.loads(out.stdout)
    except ValueError as exc:
        raise RuntimeError("Claude returned invalid JSON") from exc
    answer = str(payload.get("result") or "").strip()
    if not answer:
        raise RuntimeError("Claude returned an empty answer")
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    cost = payload.get("total_cost_usd")
    spending.record("claude", usage, cost, source="guide", session=row["id"])
    return answer[:12000], {"usage": usage, "reported_cost_usd": cost}


def enrich(item_id):
    # Keep the lock free during the one explicit CLI call.
    with _LOCK:
        row = next((x for x in _read() if x.get("id") == item_id), None)
    if row is None:
        raise KeyError(item_id)
    if row.get("ai_answer"):
        return row
    answer, usage = _claude_answer(row)
    with _LOCK:
        items = _read()
        for x in items:
            if x.get("id") == item_id:
                x["ai_answer"], x["ai_usage"] = answer, usage
                _save(items)
                return x
    raise KeyError(item_id)
