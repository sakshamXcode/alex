"""Court bus: a tiny SQLite message and task board shared by every AI tool on this machine.

Library functions (register/send/inbox/post_task/claim/done/tasks/who) are used by the CLI below and by
`troupe.mcp_server`. Stdlib only, no network.
"""
import argparse
import json
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone

from troupe import mcp_server, paths

BROADCAST = "*"

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY, kind TEXT, repo TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, sender TEXT, recipient TEXT,
    thread TEXT, body TEXT, read_at TEXT);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, title TEXT, body TEXT, repo TEXT,
    status TEXT, poster TEXT, assignee TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS broadcast_reads (
    message_id INTEGER, name TEXT, PRIMARY KEY (message_id, name));
CREATE INDEX IF NOT EXISTS idx_messages_recipient ON messages (recipient);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks (status);
"""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _connect():
    """One transaction on the bus: committed on success, rolled back on an error, always closed."""
    conn = sqlite3.connect(paths.bus_db(), timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()


def _rows(cursor):
    return [dict(r) for r in cursor.fetchall()]


def _touch(conn, name, kind=None, repo=None):
    """Upsert an agent's last_seen; keep an existing kind/repo unless a new one is given."""
    conn.execute(
        "INSERT INTO agents (name, kind, repo, last_seen) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen, "
        "kind=COALESCE(?, kind), repo=COALESCE(?, repo)",
        (name, kind or "unknown", repo, _now(), kind, repo),
    )


def register(name, kind="unknown", repo=None):
    with _connect() as conn:
        _touch(conn, name, kind, repo or paths.repo_root())
    return {"name": name, "kind": kind}


def send(sender, to, body, thread=None):
    """Send a message. `to` may be an agent name or '*' for everyone."""
    with _connect() as conn:
        _touch(conn, sender)
        cur = conn.execute(
            "INSERT INTO messages (ts, sender, recipient, thread, body) VALUES (?, ?, ?, ?, ?)",
            (_now(), sender, to, thread, body),
        )
    return {"id": cur.lastrowid, "to": to}


def inbox(name, unread_only=True):
    """Messages addressed to `name` plus broadcasts from others. Returned messages are marked read."""
    with _connect() as conn:
        _touch(conn, name)
        direct = _rows(conn.execute(
            "SELECT * FROM messages WHERE recipient=? ORDER BY id", (name,)))
        cast = _rows(conn.execute(
            "SELECT m.*, (SELECT 1 FROM broadcast_reads r WHERE r.message_id=m.id AND r.name=?) AS seen "
            "FROM messages m WHERE m.recipient=? AND m.sender<>? ORDER BY m.id",
            (name, BROADCAST, name)))
        out = []
        now = _now()
        for m in direct:
            was_read = bool(m["read_at"])
            if unread_only and was_read:
                continue
            if not was_read:
                conn.execute("UPDATE messages SET read_at=? WHERE id=? AND read_at IS NULL", (now, m["id"]))
            m["read"] = was_read
            out.append(m)
        for m in cast:
            was_read = bool(m.pop("seen"))
            if unread_only and was_read:
                continue
            if not was_read:
                conn.execute("INSERT OR IGNORE INTO broadcast_reads (message_id, name) VALUES (?, ?)",
                             (m["id"], name))
            m["read"] = was_read
            out.append(m)
    out.sort(key=lambda m: m["id"])
    return out


def post_task(poster, title, body, assignee=None, repo=None):
    with _connect() as conn:
        _touch(conn, poster)
        cur = conn.execute(
            "INSERT INTO tasks (ts, title, body, repo, status, poster, assignee) "
            "VALUES (?, ?, ?, ?, 'open', ?, ?)",
            (_now(), title, body, repo or paths.repo_root(), poster, assignee),
        )
    return {"id": cur.lastrowid, "status": "open"}


def claim(task_id, name):
    """Atomically claim an open task (one that is unassigned or assigned to `name`)."""
    with _connect() as conn:
        _touch(conn, name)
        cur = conn.execute(
            "UPDATE tasks SET status='claimed', assignee=? "
            "WHERE id=? AND status='open' AND (assignee IS NULL OR assignee=?)",
            (name, int(task_id), name),
        )
        ok = cur.rowcount == 1
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (int(task_id),)).fetchone()
    if row is None:
        return {"ok": False, "error": f"no such task {task_id}"}
    if not ok:
        return {"ok": False, "error": f"task {task_id} is {row['status']}"
                + (f" (assignee {row['assignee']})" if row["assignee"] else "")}
    return {"ok": True, "task": dict(row)}


def done(task_id, name, result):
    """Finish a task claimed by `name`."""
    with _connect() as conn:
        _touch(conn, name)
        cur = conn.execute(
            "UPDATE tasks SET status='done', result=? WHERE id=? AND status='claimed' AND assignee=?",
            (result, int(task_id), name),
        )
        ok = cur.rowcount == 1
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (int(task_id),)).fetchone()
    if row is None:
        return {"ok": False, "error": f"no such task {task_id}"}
    if not ok:
        return {"ok": False, "error": f"task {task_id} is {row['status']}, assignee {row['assignee']}"}
    return {"ok": True, "task": dict(row)}


def tasks(status=None):
    with _connect() as conn:
        if status:
            cur = conn.execute("SELECT * FROM tasks WHERE status=? ORDER BY id", (status,))
        else:
            cur = conn.execute("SELECT * FROM tasks ORDER BY id")
        return _rows(cur)


def who():
    with _connect() as conn:
        return _rows(conn.execute("SELECT * FROM agents ORDER BY last_seen DESC, name"))


def is_codex_recipient(to):
    """Local routing check used by ALEX and Face before dispatching new work."""
    name = str(to or "")
    if name == "*" or "codex" in name.casefold():
        return True
    with _connect() as conn:
        row = conn.execute("SELECT kind FROM agents WHERE name=?", (name,)).fetchone()
    return bool(row and "codex" in str(row["kind"] or "").casefold())


# ---------------------------------------------------------------- CLI

def _fmt_message(m):
    thread = f" [{m['thread']}]" if m.get("thread") else ""
    flag = "" if m.get("read") else " *new*"
    return f"#{m['id']} {m['ts']} {m['sender']} -> {m['recipient']}{thread}{flag}: {m['body']}"


def _fmt_task(t):
    who_ = f" @{t['assignee']}" if t.get("assignee") else ""
    res = f" => {t['result']}" if t.get("result") else ""
    return f"#{t['id']} [{t['status']}]{who_} {t['title']} (by {t['poster']}){res}"


def _build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output")
    p = argparse.ArgumentParser(prog="troupe bus", description="Court message bus")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="start the MCP server on stdio")
    s = sub.add_parser("send", parents=[common])
    s.add_argument("sender")
    s.add_argument("to")
    s.add_argument("body")
    s.add_argument("--thread")
    s = sub.add_parser("inbox", parents=[common])
    s.add_argument("name")
    s.add_argument("--all", action="store_true", help="include already-read messages")
    s = sub.add_parser("post", parents=[common])
    s.add_argument("poster")
    s.add_argument("title")
    s.add_argument("body")
    s.add_argument("--to", dest="assignee")
    s = sub.add_parser("claim", parents=[common])
    s.add_argument("id", type=int)
    s.add_argument("name")
    s = sub.add_parser("done", parents=[common])
    s.add_argument("id", type=int)
    s.add_argument("name")
    s.add_argument("result")
    s = sub.add_parser("tasks", parents=[common])
    s.add_argument("--status")
    sub.add_parser("who", parents=[common])
    return p


def _emit(args, data, lines):
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        for line in lines:
            print(line)


def run(argv):
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    if args.cmd == "serve":
        return mcp_server.serve(sys.modules[__name__])
    if args.cmd == "send":
        r = send(args.sender, args.to, args.body, args.thread)
        _emit(args, r, [f"sent #{r['id']} to {r['to']}"])
    elif args.cmd == "inbox":
        msgs = inbox(args.name, unread_only=not args.all)
        _emit(args, msgs, [_fmt_message(m) for m in msgs] or ["(no messages)"])
    elif args.cmd == "post":
        r = post_task(args.poster, args.title, args.body, args.assignee)
        _emit(args, r, [f"posted task #{r['id']}"])
    elif args.cmd == "claim":
        r = claim(args.id, args.name)
        _emit(args, r, [f"claimed task #{args.id}" if r["ok"] else f"cannot claim: {r['error']}"])
        return 0 if r["ok"] else 1
    elif args.cmd == "done":
        r = done(args.id, args.name, args.result)
        _emit(args, r, [f"task #{args.id} done" if r["ok"] else f"cannot finish: {r['error']}"])
        return 0 if r["ok"] else 1
    elif args.cmd == "tasks":
        ts = tasks(args.status)
        _emit(args, ts, [_fmt_task(t) for t in ts] or ["(no tasks)"])
    elif args.cmd == "who":
        agents = who()
        _emit(args, agents, [f"{a['name']} ({a['kind']}) last seen {a['last_seen']}" for a in agents]
              or ["(nobody registered)"])
    return 0
