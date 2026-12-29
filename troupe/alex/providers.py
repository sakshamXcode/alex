"""ALEX model backends. CLI backends use each user's login; API backends read keys from env only."""
import json
import os
import shutil
import threading
import urllib.parse
import urllib.request
import uuid

from troupe import osal
from troupe.face.claude_chat import find_claude
from troupe.face.codex_chat import find_codex

API_ENV = {"openai_api": "OPENAI_API_KEY", "anthropic_api": "ANTHROPIC_API_KEY",
           "gemini_api": "GEMINI_API_KEY", "compatible_api": "ALEX_API_KEY"}


def available():
    return {"claude": bool(find_claude()),
            "gemini": bool(shutil.which("gemini")),
            "codex": bool(find_codex()),
            **{key: bool(os.environ.get(env)) for key, env in API_ENV.items()}}


def status(cfg=None):
    """Which providers can run right now: binary found / env key present. Never returns a key."""
    cfg = cfg or {}
    found = available()
    if cfg.get("api_base_url", "").startswith(("http://127.0.0.1:", "http://localhost:")):
        found["compatible_api"] = True
    return found


def choose(cfg):
    wanted = cfg.get("provider") or "auto"
    found = status(cfg)
    if wanted == "auto":
        # Automatic order: subscription CLIs only, Codex last. Key-backed routes are explicit-only.
        for provider in ("claude", "gemini", "codex"):
            if found[provider]:
                return provider
        raise RuntimeError("No subscription CLI (claude, gemini, codex) is available for ALEX. "
                           "Select one explicitly, or configure an API provider.")
    if not found.get(wanted):
        raise RuntimeError(f"ALEX provider {wanted} is not available (CLI not found or API key missing)")
    return wanted


class ApiChat:
    """Small text-only HTTP adapter; expensive work still goes through Brain's large-run gate."""
    def __init__(self, hub, provider, cfg, system_prompt):
        self.hub, self.provider, self.cfg, self.system_prompt = hub, provider, cfg, system_prompt
        self.history = []
        self.id = None
        self._lock = threading.Lock()

    def start(self, cwd, model=None, mode=None):
        if not (model or self.cfg.get("model")):
            raise RuntimeError("Set 'model' explicitly for an API provider; no model or price is assumed")
        self.id = uuid.uuid4().hex
        return self.id

    def _request(self, text):
        model = self.cfg["model"]
        key = os.environ.get(API_ENV[self.provider], "")
        history = self.history + [{"role": "user", "content": text}]
        if self.provider in ("openai_api", "compatible_api"):
            base = self.cfg.get("api_base_url") if self.provider == "compatible_api" else "https://api.openai.com/v1"
            base = (base or "").rstrip("/")
            parsed = urllib.parse.urlparse(base)
            if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")):
                raise RuntimeError("API base URL must be HTTPS or local HTTP")
            url = base + "/chat/completions"
            payload = {"model": model, "messages": [{"role": "system", "content": self.system_prompt}] + history}
            headers = {"Authorization": "Bearer " + key} if key else {}
        elif self.provider == "anthropic_api":
            url = "https://api.anthropic.com/v1/messages"
            payload = {"model": model, "max_tokens": 1024, "system": self.system_prompt, "messages": history}
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        else:
            url = "https://generativelanguage.googleapis.com/v1beta/models/" + urllib.parse.quote(model, safe="") + ":generateContent"
            payload = {"systemInstruction": {"parts": [{"text": self.system_prompt}]},
                       "contents": [{"role": "model" if x["role"] == "assistant" else "user",
                                     "parts": [{"text": x["content"]}]} for x in history]}
            headers = {"x-goog-api-key": key}
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers=dict(headers, **{"Content-Type": "application/json"}), method="POST")
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.load(resp)
        if self.provider in ("openai_api", "compatible_api"):
            answer = data["choices"][0]["message"].get("content") or ""
            usage = data.get("usage") or {}
        elif self.provider == "anthropic_api":
            answer = "\n".join(part.get("text", "") for part in data.get("content", []) if part.get("type") == "text")
            usage = data.get("usage") or {}
        else:
            answer = "\n".join(part.get("text", "") for cand in data.get("candidates", [])
                               for part in (cand.get("content") or {}).get("parts", []) if "text" in part)
            u = data.get("usageMetadata") or {}
            usage = {"input_tokens": u.get("promptTokenCount", 0), "output_tokens": u.get("candidatesTokenCount", 0),
                     "cache_read_input_tokens": u.get("cachedContentTokenCount", 0)}
        self.history = history + [{"role": "assistant", "content": answer}]
        return answer, usage

    def send(self, chat_id, text):
        def work():
            try:
                with self._lock:
                    answer, usage = self._request(text)
                self.hub.emit({"source": self.provider, "session": self.id, "kind": "chat_message",
                               "summary": answer[:200], "data": {"role": "assistant", "text": answer}})
                self.hub.emit({"source": self.provider, "session": self.id, "kind": "turn_end",
                               "data": {"usage": usage}})
            except Exception as exc:
                self.hub.emit({"source": self.provider, "session": self.id, "kind": "error",
                               "summary": str(exc)[:200], "data": {"error": str(exc)[:200]}})
                self.hub.emit({"source": self.provider, "session": self.id, "kind": "turn_end",
                               "summary": "ALEX request failed", "data": {"error": True}})
        threading.Thread(target=work, daemon=True).start()

    def close(self, chat_id):
        pass


def make_chat(provider, hub, cfg, system_prompt):
    if provider == "codex":
        return CodexCliChat(hub, cfg, system_prompt)
    if provider == "claude":
        from .brain import AlexChat
        return AlexChat(hub, {"approval_route": "mcp_tool"}, system_prompt)
    if provider == "gemini":
        return GeminiCliChat(hub, cfg, system_prompt)
    return ApiChat(hub, provider, cfg, system_prompt)


class GeminiCliChat:
    """One bounded Gemini CLI prompt at a time using the user's existing Google login."""
    def __init__(self, hub, cfg, system_prompt):
        self.hub, self.cfg, self.system_prompt = hub, cfg, system_prompt
        self.id = None

    def start(self, cwd, model=None, mode=None):
        self.id = uuid.uuid4().hex
        return self.id

    def send(self, chat_id, text):
        import subprocess
        def work():
            try:
                cmd = [*osal.program(shutil.which("gemini") or "gemini"), "--output-format", "json", "--approval-mode", "default",
                       "--prompt", self.system_prompt + "\n\nUser: " + text]
                if self.cfg.get("model"):
                    cmd += ["--model", self.cfg["model"]]
                out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=120, cwd=os.path.expanduser("~"))
                if out.returncode:
                    raise RuntimeError(out.stderr[-200:] or "Gemini CLI failed")
                data = json.loads(out.stdout)
                answer = data.get("response") or data.get("text") or ""
                self.hub.emit({"source": "gemini", "session": self.id, "kind": "chat_message",
                               "summary": answer[:200], "data": {"role": "assistant", "text": answer}})
                self.hub.emit({"source": "gemini", "session": self.id, "kind": "turn_end",
                               "data": {"usage": data.get("stats", {}).get("models", {})}})
            except Exception as exc:
                self.hub.emit({"source": "gemini", "session": self.id, "kind": "error",
                               "summary": str(exc)[:200], "data": {"error": str(exc)[:200]}})
                self.hub.emit({"source": "gemini", "session": self.id, "kind": "turn_end",
                               "summary": "Gemini request failed", "data": {"error": True}})
        threading.Thread(target=work, daemon=True).start()

    def close(self, chat_id):
        pass


class CodexCliChat:
    """One bounded `codex exec --json` run at a time using the user's existing Codex login."""
    def __init__(self, hub, cfg, system_prompt):
        self.hub, self.cfg, self.system_prompt = hub, cfg, system_prompt
        self.id = None

    def start(self, cwd, model=None, mode=None):
        self.id = uuid.uuid4().hex
        return self.id

    def send(self, chat_id, text):
        import subprocess
        def work():
            usage, answers = {}, []
            try:
                cmd = [*osal.program(find_codex(self.cfg)), "exec", "--json", "--sandbox", "read-only"]
                if self.cfg.get("model"):
                    cmd += ["--model", self.cfg["model"]]
                cmd.append(self.system_prompt + "\n\nUser: " + text)
                out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=300, cwd=os.path.expanduser("~"))
                for line in out.stdout.splitlines():
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    item = ev.get("item") or ev.get("msg") or {}
                    if item.get("text") and (item.get("type") in ("agent_message", "agentMessage") or ev.get("type") == "agent_message"):
                        answers.append(item["text"])
                    if ev.get("type") in ("turn.completed", "token_count") and isinstance(ev.get("usage"), dict):
                        usage = ev["usage"]
                if out.returncode:
                    raise RuntimeError(out.stderr[-200:] or "Codex CLI failed")
                answer = "\n".join(answers)
                self.hub.emit({"source": "codex", "session": self.id, "kind": "chat_message",
                               "summary": answer[:200], "data": {"role": "assistant", "text": answer}})
                self.hub.emit({"source": "codex", "session": self.id, "kind": "turn_end", "data": {"usage": usage}})
            except Exception as exc:
                self.hub.emit({"source": "codex", "session": self.id, "kind": "error",
                               "summary": str(exc)[:200], "data": {"error": str(exc)[:200]}})
                self.hub.emit({"source": "codex", "session": self.id, "kind": "turn_end",
                               "summary": "Codex request failed", "data": {"error": True, "usage": usage}})
        threading.Thread(target=work, daemon=True).start()

    def close(self, chat_id):
        pass
