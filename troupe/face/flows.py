"""Fold events into flow graphs: start -> ledger -> worker stages -> end, plus question/decision nodes.

A stage is one column: workers launched in the same assistant turn share it. Stdlib only.
"""
import datetime
import os
import re
import time
from collections import OrderedDict

R_ID = re.compile(r"\bR\d+\b")
VERDICT_RE = re.compile(r"\b(PASS|FAIL|ACCEPT|REJECT)\b")
JUDGE_RE = re.compile(r"nyayadhish|pariksheek|judge|challenger|skeptic|verifier", re.I)
GOOD = {"PASS", "ACCEPT", "ALLOW", "ALLOW_SESSION"}
GROUP_WINDOW = 1.5  # seconds: hook-launched workers without a turn id share a stage inside this window
FLOW_KINDS = {"ledger_item", "ledger_update", "worker_start", "activity", "tool", "worker_end", "question",
              "answer", "approval_request", "approval_result", "decision", "turn_end"}


def parse_ts(value):
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return time.time()


def clip(text, n=200):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def tool_summary(name, tinput):
    tinput = tinput if isinstance(tinput, dict) else {}
    path = tinput.get("file_path") or tinput.get("path") or ""
    base = os.path.basename(str(path))
    if name == "Read":
        return f"Reading {base}"
    if name in ("Edit", "MultiEdit", "NotebookEdit"):
        return f"Editing {base}"
    if name == "Write":
        return f"Writing {base}"
    if name in ("Bash", "PowerShell"):
        return "Running: " + clip(tinput.get("command") or tinput.get("description") or "", 80)
    if name in ("Grep", "Glob"):
        return f"Searching {clip(tinput.get('pattern') or '', 60)}"
    if name in ("Agent", "Task"):
        return "Launching " + clip(tinput.get("subagent_type") or tinput.get("description") or "worker", 60)
    return name or "tool"


def verdict_events(base, worker_type, text):
    """A decision event when a Judge/challenger hand-back carries PASS/FAIL/ACCEPT/REJECT."""
    if not worker_type or not JUDGE_RE.search(worker_type) or not text:
        return []
    m = VERDICT_RE.search(text)
    if not m:
        return []
    ev = dict(base, kind="decision", summary=f"{worker_type}: {m.group(1)}")
    ev["data"] = dict(base.get("data") or {}, verdict=m.group(1), text=clip(text, 400))
    return [ev]


class FlowStore:
    def __init__(self, max_flows=300, task_force_of=None):
        self.flows = OrderedDict()
        self.cur = {}        # session -> current flow id
        self.alias = {}      # "tu:<id>" / "ag:<id>" / "rq:<id>" -> (flow id, node id)
        self._n = 0
        self.max_flows = max_flows
        self.task_force_of = task_force_of or (lambda name: "")

    # ---------- helpers ----------
    def _seq(self):
        self._n += 1
        return self._n

    def _new_flow(self, sid, ts, title, prompt="", synthetic=False, order_id=""):
        fid = f"f-{(sid or 'x')[:8]}-{(order_id or str(self._seq()))[:8]}"
        while fid in self.flows:
            fid += "x"
        f = {"id": fid, "session": sid, "title": clip(title, 80), "prompt": clip(prompt, 2000), "started": ts,
             "ended": None, "tokens": 0, "repo": [], "ledger": None, "stages": [], "nodes": {}, "end": None,
             "synthetic": synthetic, "pkey": hash(prompt[:300]), "now": "", "main_tools": 0, "t0": parse_ts(ts)}
        self.flows[fid] = f
        self.cur[sid] = fid
        while len(self.flows) > self.max_flows:
            old, _ = self.flows.popitem(last=False)
            self.alias = {k: v for k, v in self.alias.items() if v[0] != old}
        return f

    def _flow_for(self, ev):
        fid = ev.get("flow")
        if fid in self.flows:
            return self.flows[fid]
        cur = self.flows.get(self.cur.get(ev.get("session")))
        return cur or self._new_flow(ev.get("session"), ev.get("ts"), "(session activity)", synthetic=True)

    def _find(self, tu, ag):
        for key in (("tu:" + tu) if tu else None, ("ag:" + ag) if ag else None):
            if key and key in self.alias:
                fid, nid = self.alias[key]
                f = self.flows.get(fid)
                if f and nid in f["nodes"]:
                    return f, f["nodes"][nid]
        return None, None

    def _bind(self, f, node):
        for key, val in (("tu:", node.get("tool_use_id")), ("ag:", node.get("agent_id"))):
            if val:
                self.alias[key + val] = (f["id"], node["id"])

    def _stage(self, f, kind, turn, ts):
        t = parse_ts(ts)
        for st in reversed(f["stages"]):
            if kind == "workers" and st["kind"] == "workers":
                if (turn and st["turn"] == turn) or (not turn and not st["turn"] and abs(t - st["t"]) <= GROUP_WINDOW):
                    return st
                break
        st = {"kind": kind, "turn": turn, "t": t, "nodes": []}
        f["stages"].append(st)
        return st

    def _add_node(self, f, stage, node):
        f["nodes"][node["id"]] = node
        stage["nodes"].append(node["id"])
        return node

    # ---------- fold ----------
    def fold(self, ev):
        kind = ev.get("kind")
        data = ev.get("data") or {}
        if kind == "order":
            return self._order(ev, data)
        if kind in ("rating", "morale"):
            return self._decorate(ev, data)
        if kind == "repo_change":
            return self._repo(ev)
        if kind not in FLOW_KINDS or not ev.get("session"):
            return
        f = self._flow_for(ev)
        ev["flow"] = f["id"]
        if kind == "worker_start":
            self._worker(f, ev, data)
        elif kind == "worker_end":
            self._worker_end(f, ev, data)
        elif kind in ("activity", "tool"):
            self._activity(f, ev, data, kind)
        elif kind in ("question", "approval_request"):
            self._question(f, ev, data, kind)
        elif kind in ("answer", "approval_result"):
            self._answer(f, ev, data, kind)
        elif kind == "decision":
            self._decision(f, ev, data)
        elif kind == "ledger_update":
            items = data.get("items") or []
            from troupe.face.court import ledger_state
            f["ledger"] = {"items": items, "state": ledger_state(items)}
        elif kind == "turn_end":
            f["ended"] = ev.get("ts")
            f["end"] = {"state": "failed" if data.get("error") else "done", "ended": ev.get("ts"),
                        "tokens": data.get("tokens") or 0, "text": clip(data.get("text") or ev.get("summary"), 400)}
            f["tokens"] += int(data.get("tokens") or 0)

    def _order(self, ev, data):
        sid = ev.get("session") or ""
        prompt = data.get("prompt") or ev.get("summary") or ""
        cur = self.flows.get(self.cur.get(sid))
        pkey = hash(prompt[:300])
        if cur and cur["pkey"] == pkey and abs(parse_ts(ev.get("ts")) - cur["t0"]) < 60:
            ev["flow"] = cur["id"]
            return
        if cur and cur["synthetic"] and not cur["stages"] and not cur["ledger"]:
            cur.update(title=clip(prompt, 80), prompt=clip(prompt, 2000), synthetic=False, pkey=pkey,
                       started=ev.get("ts"), t0=parse_ts(ev.get("ts")))
            ev["flow"] = cur["id"]
            return
        f = self._new_flow(sid, ev.get("ts"), prompt, prompt, order_id=str(data.get("order_id") or ""))
        ev["flow"], ev["node"] = f["id"], "start"

    def _worker(self, f, ev, data):
        tu, ag = data.get("tool_use_id"), data.get("agent_id")
        wk = ev.get("worker") or {}
        wtype = wk.get("type") or data.get("agent_type") or wk.get("name") or "worker"
        f2, node = self._find(tu, ag)
        if node is None:
            for cand in f["nodes"].values():  # hook (agent id) and transcript (tool use id) describe the same worker
                if (cand["kind"] == "worker" and cand["state"] == "working" and cand["worker"]["type"] == wtype
                        and ((tu and not cand.get("tool_use_id")) or (ag and not cand.get("agent_id")))
                        and abs(parse_ts(ev.get("ts")) - parse_ts(cand["started"])) < 60):
                    node, f2 = cand, f
                    break
        if node is not None:
            for k in ("tool_use_id", "agent_id"):
                if data.get(k) and not node.get(k):
                    node[k] = data[k]
            if data.get("description") and not node["sub"]:
                node["sub"] = clip(data["description"], 200)
            if (wk.get("model") or data.get("model")) and not node["model"]:
                node["model"] = wk.get("model") or data.get("model")
            self._bind(f2, node)
            ev["node"], ev["flow"] = node["id"], f2["id"]
            return
        text = " ".join(str(data.get(k) or "") for k in ("description", "prompt"))
        nid = "w:" + (tu or ag or str(self._seq()))[:32]
        stage = self._stage(f, "workers", data.get("turn"), ev.get("ts"))
        name = wk.get("name") or wtype
        node = {"id": nid, "kind": "worker", "label": name, "sub": clip(data.get("description") or "", 200),
                "state": "working", "worker": {"name": name, "type": wtype, "model": wk.get("model") or data.get("model") or ""},
                "model": wk.get("model") or data.get("model") or "", "ledger_ids": sorted(set(R_ID.findall(text))),
                "now": "", "tools": 0, "tokens": 0, "started": ev.get("ts"), "ended": None,
                "tool_use_id": tu or "", "agent_id": ag or "", "report": "", "group": self.task_force_of(name)}
        self._add_node(f, stage, node)
        self._bind(f, node)
        ev["node"] = nid

    def _worker_end(self, f, ev, data):
        f2, node = self._find(data.get("tool_use_id"), data.get("agent_id"))
        if node is None:
            self._worker(f, ev, data)
            f2, node = self._find(data.get("tool_use_id"), data.get("agent_id"))
            if node is None:
                node, f2 = f["nodes"].get(ev.get("node")), f
        if node is None:
            return
        node.update(state="failed" if (data.get("error") or data.get("is_error")) else "done", ended=ev.get("ts"),
                    now="", report=clip(data.get("text") or ev.get("summary"), 2000))
        if data.get("transcript"):
            node["transcript"] = data["transcript"]
        ev["node"], ev["flow"] = node["id"], f2["id"]

    def _activity(self, f, ev, data, kind):
        f2, node = self._find(data.get("worker_tool_use_id"), data.get("agent_id"))
        tokens = int(data.get("tokens") or 0)
        if node is None:
            f["tokens"] += tokens
            if kind == "tool":
                f["main_tools"] += 1
            if ev.get("summary"):
                f["now"] = ev["summary"]
            return
        if node["state"] == "queued":
            node["state"] = "working"
        if kind == "tool":
            node["tools"] += 1
        node["tokens"] += tokens
        if node["state"] == "working" and ev.get("summary"):
            node["now"] = ev["summary"]
        ev["node"] = node["id"]

    def _question(self, f, ev, data, kind):
        rid = str(data.get("id") or "")
        nid = "q:" + (rid or str(self._seq()))
        if nid in f["nodes"]:
            return
        stage = self._stage(f, "q", None, ev.get("ts"))
        label = "approval" if kind == "approval_request" else "question"
        self._add_node(f, stage, {"id": nid, "kind": "question", "label": label, "sub": clip(ev.get("summary"), 200),
                                  "state": "waiting", "started": ev.get("ts"), "ended": None, "request_id": rid})
        if rid:
            self.alias["rq:" + rid] = (f["id"], nid)
        ev["node"] = nid

    def _answer(self, f, ev, data, kind):
        rid = str(data.get("id") or "")
        node = None
        if rid and "rq:" + rid in self.alias:
            fid, nid = self.alias["rq:" + rid]
            node = (self.flows.get(fid) or f)["nodes"].get(nid)
        if node is None:
            waiting = [n for n in f["nodes"].values() if n["kind"] == "question" and n["state"] == "waiting"]
            node = waiting[-1] if waiting else None
        decision = str(data.get("decision") or "").lower()
        denied = decision == "deny"
        if node is not None:
            node.update(state="failed" if denied else "done", ended=ev.get("ts"))
            ev["node"] = node["id"]
        if kind == "approval_result" and decision:
            stage = self._stage(f, "d", None, ev.get("ts"))
            self._add_node(f, stage, {"id": "d:" + str(self._seq()), "kind": "decision", "label": decision,
                                      "sub": clip(ev.get("summary"), 200), "state": "failed" if denied else "done",
                                      "started": ev.get("ts"), "ended": ev.get("ts")})

    def _decision(self, f, ev, data):
        verdict = str(data.get("verdict") or "").upper()
        key = "dec:" + str(data.get("tool_use_id") or data.get("agent_id") or "")
        if len(key) > 4 and key in self.alias:
            return
        stage = self._stage(f, "d", None, ev.get("ts"))
        nid = "d:" + str(self._seq())
        self._add_node(f, stage, {"id": nid, "kind": "decision", "label": verdict or "decision",
                                  "sub": clip(ev.get("summary"), 200), "state": "failed" if verdict and verdict not in GOOD else "done",
                                  "worker": ev.get("worker"), "started": ev.get("ts"), "ended": ev.get("ts")})
        if len(key) > 4:
            self.alias[key] = (f["id"], nid)
        ev["node"] = nid

    def _repo(self, ev):
        data = ev.get("data") or {}
        live = [f for f in list(self.flows.values())[-20:] if f["ended"] is None]
        for f in live:
            f["repo"].append({"ts": ev.get("ts"), "repo": data.get("repo", ""), "branch": data.get("branch", ""),
                              "change": data.get("change", ""), "summary": ev.get("summary", "")})
            del f["repo"][:-20]
        if live:
            ev["flow"] = live[-1]["id"]

    def _decorate(self, ev, data):
        name = data.get("worker") or (ev.get("worker") or {}).get("name") or ""
        if not name:
            return
        base = re.sub(r"_\d+$", "", name)
        for f in reversed(list(self.flows.values())[-50:]):
            for node in f["nodes"].values():
                wk = node.get("worker") or {}
                if node["kind"] == "worker" and (wk.get("name") == name or wk.get("type") == name
                                                  or re.sub(r"_\d+$", "", wk.get("name") or "") == base):
                    node[ev["kind"]] = {k: data.get(k) for k in ("score", "gold", "lashes", "emotion", "lesson") if k in data}
                    ev["flow"], ev["node"] = f["id"], node["id"]
                    return

    # ---------- output ----------
    def graph(self, f):
        nodes = [{"id": "start", "kind": "start", "label": f["title"], "sub": "your order", "state": "done",
                  "level": 0, "lane": 0, "started": f["started"]}]
        edges = []
        prev, level = ["start"], 1
        if f["ledger"]:
            items = f["ledger"]["items"]
            done = sum(1 for i in items if i["state"] == "done")
            nodes.append({"id": "ledger", "kind": "ledger", "label": "ledger", "sub": f"{done}/{len(items)} done",
                          "state": f["ledger"]["state"], "ledger_ids": [i["id"] for i in items], "items": items,
                          "level": 1, "lane": 0})
            edges.append({"from": "start", "to": "ledger", "kind": "flow"})
            prev, level = ["ledger"], 2
        for st in f["stages"]:
            ids = sorted(st["nodes"], key=lambda n: (f["nodes"][n].get("group") or "~", st["nodes"].index(n)))
            for lane, nid in enumerate(ids):
                nodes.append(dict(f["nodes"][nid], level=level, lane=lane))
                for p in prev:
                    pk = f["nodes"].get(p, {}).get("kind")
                    edges.append({"from": p, "to": nid, "kind": "verdict" if pk == "decision" else "answer" if pk == "question" else "flow"})
            prev, level = ids, level + 1
        end = f["end"] or {}
        nodes.append({"id": "end", "kind": "end", "label": "report to you", "sub": end.get("text", ""),
                      "state": end.get("state", "queued"), "level": level, "lane": 0, "ended": f["ended"],
                      "tokens": end.get("tokens", 0)})
        for p in prev:
            pk = f["nodes"].get(p, {}).get("kind")
            edges.append({"from": p, "to": "end", "kind": "verdict" if pk == "decision" else "answer" if pk == "question" else "flow"})
        tokens = f["tokens"] + sum(n.get("tokens", 0) for n in f["nodes"].values() if n["kind"] == "worker")
        return {"id": f["id"], "session": f["session"], "title": f["title"], "started": f["started"],
                "ended": f["ended"], "tokens": tokens, "repo": f["repo"], "now": f["now"], "nodes": nodes, "edges": edges}

    def list(self, session=None, limit=50):
        fl = [f for f in self.flows.values() if not session or f["session"] == session]
        return [self.graph(f) for f in fl[-limit:]]

    def get(self, flow_id):
        f = self.flows.get(flow_id)
        return self.graph(f) if f else None
