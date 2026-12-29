"""Codex connector: one shared `codex app-server` (stdio JSON-RPC 2.0) for every Codex chat; chat_id = thread id.

Flow: initialize -> initialized -> thread/start|resume|fork -> turn/start (+ turn/interrupt). Notifications become
hub events; approval requests become Face approvals and are answered accept|acceptForSession|decline.
History: thread/list, fallback ~/.codex/session_index.jsonl. Fallback runner when app-server cannot start:
`codex exec --json`. Schema: `codex app-server generate-json-schema` (pinned to the installed version). Stdlib only.
"""
import glob
import json
import os
import shutil
import subprocess
import threading

from .. import osal
from .approvals import Approvals

ANSWER_TIMEOUT = 600
SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
POLICIES = ("untrusted", "on-request", "never")
SANDBOX_POLICY = {"read-only": {"type": "readOnly"}, "workspace-write": {"type": "workspaceWrite"},
                  "danger-full-access": {"type": "dangerFullAccess"}}
DECISION = {"allow": "accept", "allow_session": "acceptForSession", "deny": "decline"}


def _clip(text, n=200):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def find_codex(settings=None):
    configured = (settings or {}).get("codex_bin")
    if configured:
        return configured
    found = shutil.which("codex")
    if found:
        return found
    if osal.OS == "windows":
        return None
    # User systemd services do not inherit the shell's NVM PATH. Search the
    # installed CLIs directly so Face and ALEX can use Codex after login.
    pattern = os.path.expanduser("~/.nvm/versions/node/v*/bin/codex")
    def version(path):
        label = os.path.basename(os.path.dirname(os.path.dirname(path))).lstrip("v")
        return tuple(int(part) for part in label.split(".") if part.isdigit())
    for path in sorted(glob.glob(pattern), key=version, reverse=True):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


class RpcError(Exception):
    pass


class CodexChat:
    ai = "codex"

    def __init__(self, hub, settings=None, approvals=None):
        self.hub = hub
        self.settings = settings or {}
        self.approvals = approvals or Approvals.for_hub(hub)
        self.chats = {}   # thread id -> chat dict
        self._proc = None
        self._next = 0
        self._pending = {}   # rpc id -> {"event", "result", "error"}
        self._mu = threading.Lock()
        self._wlock = threading.Lock()

    # ---------- JSON-RPC plumbing ----------
    def _emit(self, chat, kind, summary="", **data):
        tid = chat["id"] if chat else ""
        try:
            self.hub.emit({"source": "codex", "session": tid, "kind": kind, "summary": _clip(summary),
                           "data": dict(data, chat_id=tid)})
        except Exception:
            pass

    def _ensure_server(self):
        with self._mu:
            if self._proc is not None and self._proc.poll() is None:
                return
            binary = find_codex(self.settings)
            if not binary:
                raise RuntimeError("codex CLI not found (set codex_bin in settings)")
            self._proc = subprocess.Popen([*osal.program(binary), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                          bufsize=1, **osal.no_window_kwargs())
            proc = self._proc
        threading.Thread(target=self._read, args=(proc,), daemon=True).start()
        self._request("initialize", {"clientInfo": {"name": "troupe-face", "title": "troupe Face", "version": "0.1.0"}})
        self._write({"method": "initialized"})

    def _write(self, obj):
        with self._wlock:
            self._proc.stdin.write(json.dumps(dict(obj, jsonrpc="2.0")) + "\n")
            self._proc.stdin.flush()

    def _request(self, method, params, timeout=60):
        with self._mu:
            self._next += 1
            rid = self._next
            slot = {"event": threading.Event(), "result": None, "error": None}
            self._pending[rid] = slot
        self._write({"id": rid, "method": method, "params": params})
        if not slot["event"].wait(timeout):
            self._pending.pop(rid, None)
            raise RpcError(f"{method}: no reply in {timeout}s")
        if slot["error"] is not None:
            raise RpcError(f"{method}: {slot['error']}")
        return slot["result"] or {}

    def _read(self, proc):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            try:
                self._dispatch(msg)
            except Exception as exc:
                self._emit(None, "error", f"codex message: {exc}", error=str(exc))
        for slot in list(self._pending.values()):   # server gone: release every waiter
            slot["error"] = "codex app-server exited"
            slot["event"].set()
        for chat in list(self.chats.values()):
            if chat["busy"]:
                chat["busy"] = False
                self._emit(chat, "error", "codex app-server exited mid-turn")
                self._emit(chat, "turn_end", "Turn ended (app-server exited)", is_error=True)

    def _dispatch(self, msg):
        if "method" in msg and "id" in msg:
            threading.Thread(target=self._server_request, args=(msg,), daemon=True).start()
        elif "method" in msg:
            self.notify(msg["method"], msg.get("params") or {})
        elif "id" in msg:
            slot = self._pending.pop(msg["id"], None)
            if slot:
                err = msg.get("error")
                slot["error"] = (err.get("message") if isinstance(err, dict) else err) if err else None
                slot["result"] = msg.get("result")
                slot["event"].set()

    # ---------- notifications ----------
    def notify(self, method, p):
        chat = self.chats.get(p.get("threadId"))
        if chat is None:
            return
        if method == "turn/started":
            chat["busy"] = True
            chat["turn_id"] = (p.get("turn") or {}).get("id") or p.get("turnId")
            self._emit(chat, "session_update", "Codex working", state="working")
        elif method == "item/agentMessage/delta":
            self._emit(chat, "chat_delta", p.get("delta", ""), text=p.get("delta", ""), part="text", item=p.get("itemId"))
        elif method in ("item/started", "item/completed"):
            self._item(chat, p.get("item") or {}, method.endswith("completed"))
        elif method == "turn/diff/updated":
            self._emit(chat, "activity", "Diff updated", diff=p.get("diff"))
        elif method == "turn/plan/updated":
            self._emit(chat, "activity", "Plan updated", plan=p.get("plan"), explanation=p.get("explanation"))
        elif method == "thread/tokenUsage/updated":
            self._emit(chat, "session_update", "Token usage", token_usage=p.get("tokenUsage"))
        elif method == "turn/completed":
            turn = p.get("turn") or {}
            chat["busy"] = False
            failed = turn.get("status") == "failed"
            if failed:
                self._emit(chat, "error", _clip(json.dumps(turn.get("error")) if turn.get("error") else "turn failed"),
                           error=turn.get("error"))
            self._emit(chat, "turn_end", f"Turn {turn.get('status', 'completed')}", status=turn.get("status"),
                       duration_ms=turn.get("durationMs"), is_error=failed)
            self._emit(chat, "session_update", "Codex idle", state="idle")

    def _item(self, chat, item, done):
        itype = item.get("type")
        if itype == "agentMessage" and done:
            self._emit(chat, "chat_message", item.get("text", ""), role="assistant", text=item.get("text", ""))
        elif itype == "reasoning" and done:
            text = "\n".join(str(x) for x in (item.get("summary") or []) + (item.get("content") or []))
            if text:
                self._emit(chat, "chat_message", text, role="assistant", part="thinking", text=text)
        elif itype == "commandExecution":
            self._emit(chat, "tool", item.get("command") or "command", tool="Bash", tool_use_id=item.get("id"),
                       input={"command": item.get("command"), "cwd": item.get("cwd")}, output=item.get("aggregatedOutput"),
                       exit_code=item.get("exitCode"),
                       state=("failed" if item.get("status") == "failed" else "done") if done else "running")
        elif itype in ("fileChange", "mcpToolCall", "dynamicToolCall", "webSearch"):
            name = {"fileChange": "Edit", "webSearch": "WebSearch"}.get(itype, item.get("tool") or itype)
            self._emit(chat, "tool", f"{name}", tool=name, tool_use_id=item.get("id"),
                       input=item.get("changes") or item.get("arguments") or item.get("query"),
                       state=("failed" if item.get("status") == "failed" else "done") if done else "running")

    # ---------- server requests (approvals) ----------
    def _reply(self, rid, result=None, error=None):
        msg = {"id": rid}
        if error:
            msg["error"] = {"code": -32601, "message": error}
        else:
            msg["result"] = result
        self._write(msg)

    def _server_request(self, msg):
        rid, method, p = msg["id"], msg["method"], msg.get("params") or {}
        chat = self.chats.get(p.get("threadId"))
        try:
            if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval",
                          "item/permissions/requestApproval"):
                self._reply(rid, self._approval(chat, method, p))
            elif method == "item/tool/requestUserInput":
                self._reply(rid, self._question(chat, p))
            else:
                self._reply(rid, error=f"unsupported request {method}")
        except Exception as exc:
            try:
                self._reply(rid, error=str(exc))
            except Exception:
                pass

    def _ask(self, kind, chat, payload):
        rid = self.approvals.create(kind, dict(payload, source="codex", session=chat["id"] if chat else ""))
        answer = self.approvals.wait(rid, ANSWER_TIMEOUT)
        if answer is None:   # nobody clicked: settle the card so it does not linger
            answer = {"decision": "deny", "reason": "no answer"} if kind == "approval" else {}
            self.approvals.resolve(rid, answer)
        self.approvals.discard(rid)
        return answer

    def _approval(self, chat, method, p):
        if method == "item/commandExecution/requestApproval":
            tool, inp = "Bash", {"command": p.get("command"), "cwd": p.get("cwd"), "reason": p.get("reason")}
        elif method == "item/fileChange/requestApproval":
            tool, inp = "Edit", {"grantRoot": p.get("grantRoot"), "reason": p.get("reason")}
        else:
            tool, inp = "Permissions", {"permissions": p.get("permissions"), "reason": p.get("reason")}
        answer = self._ask("approval", chat, {"tool": tool, "input": inp, "item": p.get("itemId")})
        decision = answer.get("decision", "deny")
        if method == "item/permissions/requestApproval":
            if decision == "deny":
                return {"permissions": {}, "scope": "turn"}
            return {"permissions": p.get("permissions") or {}, "scope": "session" if decision == "allow_session" else "turn"}
        return {"decision": DECISION.get(decision, "decline")}

    def _question(self, chat, p):
        questions = p.get("questions") or []
        answer = self._ask("question", chat, {"questions": [
            {"question": q.get("question") or q.get("header") or q.get("id"), "header": q.get("header"),
             "options": q.get("options") or [], "id": q.get("id")} for q in questions]})
        given = answer.get("answers") or {}
        out = {}
        for q in questions:
            label = given.get(q.get("question")) or given.get(q.get("header")) or given.get(q.get("id"))
            if label is not None:
                out[q.get("id")] = {"answers": label if isinstance(label, list) else [str(label)]}
        return {"answers": out}

    # ---------- public interface ----------
    def _thread_params(self, cwd, model, mode):
        params = {"cwd": cwd}
        if model:
            params["model"] = model
        if mode in SANDBOXES:
            params["sandbox"] = mode
        elif mode in POLICIES:
            params["approvalPolicy"] = mode
        elif mode == "auto":
            params.update(sandbox="workspace-write", approvalPolicy="on-request")
        elif mode == "full":
            params.update(sandbox="danger-full-access", approvalPolicy="never")
        return params

    def start(self, cwd, resume=None, model=None, mode=None, effort=None, add_dirs=None, fork=False):
        self._ensure_server()
        params = self._thread_params(cwd, model, mode)
        if resume and fork:
            res = self._request("thread/fork", dict(params, threadId=resume))
        elif resume:
            res = self._request("thread/resume", dict(params, threadId=resume))
        else:
            res = self._request("thread/start", params)
        tid = (res.get("thread") or {}).get("id") or resume
        if not tid:
            raise RpcError("thread/start returned no thread id")
        chat = {"id": tid, "cwd": cwd, "busy": False, "turn_id": None,
                "opts": {"model": model or res.get("model"), "mode": mode, "effort": effort}}
        self.chats[tid] = chat
        self._emit(chat, "session_update", "Codex thread ready", state="idle", cwd=cwd, model=res.get("model"),
                   mode=mode)
        return tid

    def _get(self, chat_id):
        chat = self.chats.get(chat_id)
        if not chat:
            raise KeyError(f"unknown chat {chat_id}")
        return chat

    def send(self, chat_id, text, attachments=None):
        chat = self._get(chat_id)
        items = [{"type": "text", "text": text, "text_elements": []}]
        for att in attachments or []:
            mime = att.get("mime") or ""
            if mime.startswith("image/"):
                items.append({"type": "image", "url": f"data:{mime};base64,{att.get('base64', '')}"})
        params = {"threadId": chat_id, "input": items}
        opts = chat["opts"]
        if opts.get("model"):
            params["model"] = opts["model"]
        if opts.get("effort"):
            params["effort"] = opts["effort"]
        if opts.get("mode") in POLICIES:
            params["approvalPolicy"] = opts["mode"]
        if opts.get("mode") in SANDBOXES:
            params["sandboxPolicy"] = SANDBOX_POLICY[opts["mode"]]
        chat["busy"] = True
        self._emit(chat, "chat_message", text, role="user", text=text)
        try:
            res = self._request("turn/start", params)
            chat["turn_id"] = (res.get("turn") or {}).get("id") or chat["turn_id"]
        except Exception as exc:
            chat["busy"] = False
            self._emit(chat, "error", f"turn/start failed: {exc}", error=str(exc))
            self._emit(chat, "turn_end", "Turn failed to start", is_error=True)

    def interrupt(self, chat_id):
        chat = self._get(chat_id)
        if chat.get("turn_id"):
            try:
                self._request("turn/interrupt", {"threadId": chat_id, "turnId": chat["turn_id"]}, timeout=10)
            except Exception as exc:
                self._emit(chat, "error", f"interrupt failed: {exc}", error=str(exc))

    def set_option(self, chat_id, key, value):
        chat = self._get(chat_id)
        if key not in ("model", "mode", "effort"):
            raise ValueError(f"unknown option {key}")
        chat["opts"][key] = value   # sent with every turn/start
        self._emit(chat, "session_update", f"{key} set to {value}", **{key: value})

    def commands(self, chat_id):
        self._get(chat_id)
        return {"slash_commands": [], "skills": [], "agents": [], "mcp": [], "models": []}

    def close(self, chat_id):
        chat = self.chats.pop(chat_id, None)
        if chat:
            self._emit(chat, "session_update", "Codex chat closed", state="done")

    def shutdown(self):
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.terminate()
            except Exception:
                pass

    def list_history(self, q="", limit=200):
        rows = []
        try:
            self._ensure_server()
            res = self._request("thread/list", {"limit": limit, **({"searchTerm": q} if q else {})}, timeout=20)
            for t in res.get("data") or []:
                rows.append({"source": "codex", "id": t.get("id"), "title": t.get("name") or t.get("preview") or t.get("id"),
                             "cwd": t.get("cwd"), "updated": t.get("updatedAt")})
            return rows[:limit]
        except Exception:
            return self._index_history(q, limit)

    def _index_history(self, q, limit):
        path = os.path.expanduser(self.settings.get("codex_index") or "~/.codex/session_index.jsonl")
        rows = []
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    title = r.get("thread_name") or r.get("id")
                    if q and q.lower() not in str(title).lower():
                        continue
                    rows.append({"source": "codex", "id": r.get("id"), "title": title, "cwd": None,
                                 "updated": r.get("updated_at")})
        except OSError:
            return []
        rows.sort(key=lambda r: str(r["updated"] or ""), reverse=True)
        return rows[:limit]

    # ---------- fallback: codex exec --json ----------
    def exec_once(self, cwd, prompt):
        """One-shot run when app-server is unavailable: emits chat_message for every agent message line."""
        binary = find_codex(self.settings)
        if not binary:
            raise RuntimeError("codex CLI not found (set codex_bin in settings)")
        chat = {"id": f"exec-{os.getpid()}-{threading.get_ident()}", "cwd": cwd}
        self._emit(chat, "chat_message", prompt, role="user", text=prompt)
        proc = subprocess.run([*osal.program(binary), "exec", "--json", prompt], cwd=cwd or None, capture_output=True, text=True,
            encoding="utf-8", errors="replace")
        for line in proc.stdout.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            item = ev.get("item") or ev.get("msg") or {}
            text = item.get("text") or item.get("message")
            if text and (item.get("type") in ("agent_message", "agentMessage") or ev.get("type") == "agent_message"):
                self._emit(chat, "chat_message", text, role="assistant", text=text)
        if proc.returncode != 0:
            self._emit(chat, "error", _clip(proc.stderr) or f"codex exec exited {proc.returncode}")
        self._emit(chat, "turn_end", "Turn finished", is_error=proc.returncode != 0)
        return proc.returncode
