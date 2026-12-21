"""Multi-provider LLM router for Jarvis.

Supports:
  - ollama     : local Ollama native API (streaming chat, native tools, vision)
  - groq       : OpenAI-compatible API (ultra-fast free tier + reliable tool calling)
  - gemini     : Google Gemini OpenAI-compatible endpoint (large context + vision)
  - openrouter : OpenAI-compatible aggregator (:free models + fallback routing)
  - custom     : any OpenAI-compatible base URL (Cerebras, Together, LM Studio, etc.)

Routing modes (`llm_mode`):
  - "ollama"            : 100% local Ollama only
  - "api_with_fallback" : primary API provider first, auto-fallback to `fallback_provider` (default ollama)
  - "api_only"          : primary API provider (plus optional non-ollama fallback API)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx

from .config import LOG_DIR, load_secrets

NO_WINDOW = 0x08000000 if os.name == "nt" else 0

PROVIDER_ENDPOINTS = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openrouter": "https://openrouter.ai/api/v1",
}

PROVIDER_DEFAULT_MODELS = {
    "ollama": "qwen3.5:4b",
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-2.5-flash",
    "openrouter": "meta-llama/llama-3.3-70b-instruct:free",
    "custom": "",
}


def _ollama_version(base: str, timeout: float = 2.0) -> str | None:
    try:
        r = httpx.get(base.rstrip("/") + "/api/version", timeout=timeout)
        if r.status_code == 200:
            return str(r.json().get("version") or "?")
    except Exception:
        pass
    return None


def list_ollama_models(base: str = "http://127.0.0.1:11434", timeout: float = 2.0) -> list[str]:
    try:
        r = httpx.get(base.rstrip("/") + "/api/tags", timeout=timeout)
        if r.status_code == 200:
            return [str(m.get("name") or "") for m in (r.json().get("models") or []) if m.get("name")]
    except Exception:
        pass
    return []


def ensure_ollama(cfg: dict, log) -> subprocess.Popen | None:
    """Make sure the Ollama server is reachable; start `ollama serve` if it is down."""
    base = cfg["ollama_url"]
    v = _ollama_version(base)
    if v:
        log(f"Ollama already running (v{v})")
        return None
    exe = shutil.which("ollama") or str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    )
    if not Path(exe).exists():
        log(f"Ollama not reachable and executable not found at {exe}")
        return None
    log("Ollama not running; starting 'ollama serve'")
    out = open(LOG_DIR / "ollama.out.log", "ab")
    err = open(LOG_DIR / "ollama.err.log", "ab")
    try:
        proc = subprocess.Popen(
            [exe, "serve"],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            creationflags=NO_WINDOW,
            close_fds=True,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"Failed to start Ollama: {exc}")
        return None
    finally:
        for fh in (out, err):
            try:
                fh.close()
            except Exception:
                pass
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log(f"Ollama exited early with code {proc.returncode}")
            return None
        v = _ollama_version(base, 1.5)
        if v:
            log(f"Ollama ready (v{v}) pid={proc.pid}")
            return proc
        time.sleep(0.75)
    log("Ollama did not become ready in time")
    return None


def _normalize_openai_base(url: str) -> str:
    b = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions",):
        if b.endswith(suffix):
            b = b[: -len(suffix)].rstrip("/")
    return b


def _to_openai_messages(messages: list[dict]) -> list[dict]:
    """Convert internal (Ollama-style) messages into strict OpenAI Chat Completions format."""
    out: list[dict] = []
    pending_ids: list[tuple[str, str]] = []  # (call_id, tool_name)
    seq = 0
    for m in messages:
        role = m.get("role") or "user"
        content = m.get("content")
        if role == "assistant" and m.get("tool_calls"):
            oai_tcs = []
            pending_ids = []
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                args = fn.get("arguments")
                if not isinstance(args, str):
                    args_str = json.dumps(args or {}, ensure_ascii=False)
                else:
                    args_str = args
                cid = str(tc.get("id") or f"call_{seq}")
                seq += 1
                pending_ids.append((cid, name))
                oai_tcs.append({"id": cid, "type": "function", "function": {"name": name, "arguments": args_str}})
            out.append({"role": "assistant", "content": content or None, "tool_calls": oai_tcs})
        elif role == "tool":
            tname = str(m.get("tool_name") or m.get("name") or "")
            cid = str(m.get("tool_call_id") or "")
            if not cid:
                # Match against pending tool call IDs by name (or FIFO)
                match_idx = next((i for i, (_id, nm) in enumerate(pending_ids) if nm == tname), 0 if pending_ids else -1)
                if match_idx >= 0:
                    cid = pending_ids.pop(match_idx)[0]
                else:
                    cid = f"call_tool_{seq}"
                    seq += 1
            out.append({"role": "tool", "tool_call_id": cid, "content": str(content or "")})
        else:
            out.append({"role": role, "content": str(content or "")})
    return out


class LLM:
    def __init__(self, cfg: dict, log, secrets: dict[str, str] | None = None):
        self.cfg = cfg
        self.log = log
        self.secrets = dict(secrets) if secrets is not None else load_secrets()
        self.base = cfg["ollama_url"].rstrip("/")
        self.url = self.base + "/api/chat"
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=6.0, read=300.0, write=30.0, pool=30.0)
        )
        # Live telemetry shown in the Admin Panel
        self.last_provider = "none"
        self.last_model = ""
        self.last_latency_ms = 0
        self.last_fallback_reason = ""
        self.last_error = ""
        self._cooldown_until: dict[str, float] = {}

    def update_config(self, cfg: dict, secrets: dict[str, str] | None = None):
        """Hot-reload provider settings and API keys immediately (no restart)."""
        self.cfg = cfg
        self.base = cfg["ollama_url"].rstrip("/")
        self.url = self.base + "/api/chat"
        if secrets is not None:
            self.secrets = dict(secrets)

    def _provider_info(self, provider: str) -> tuple[str, str, str]:
        """Return (base_url, model, api_key) for a provider name."""
        p = (provider or "ollama").strip().lower()
        if p == "ollama":
            return self.cfg["ollama_url"].rstrip("/"), str(self.cfg.get("model") or "qwen3.5:4b"), ""
        if p == "groq":
            return PROVIDER_ENDPOINTS["groq"], str(self.cfg.get("groq_model") or PROVIDER_DEFAULT_MODELS["groq"]), self.secrets.get("groq_api_key", "")
        if p == "gemini":
            return PROVIDER_ENDPOINTS["gemini"], str(self.cfg.get("gemini_model") or PROVIDER_DEFAULT_MODELS["gemini"]), self.secrets.get("gemini_api_key", "")
        if p == "openrouter":
            return PROVIDER_ENDPOINTS["openrouter"], str(self.cfg.get("openrouter_model") or PROVIDER_DEFAULT_MODELS["openrouter"]), self.secrets.get("openrouter_api_key", "")
        if p == "custom":
            return _normalize_openai_base(str(self.cfg.get("custom_base_url") or "")), str(self.cfg.get("custom_model") or ""), self.secrets.get("custom_api_key", "")
        return self.cfg["ollama_url"].rstrip("/"), str(self.cfg.get("model") or "qwen3.5:4b"), ""

    def _provider_chain(self) -> list[str]:
        mode = str(self.cfg.get("llm_mode") or "ollama").strip().lower()
        primary = str(self.cfg.get("api_provider") or "groq").strip().lower()
        fallback = str(self.cfg.get("fallback_provider") or "ollama").strip().lower()
        if mode == "ollama":
            return ["ollama"]
        chain = [primary]
        if mode == "api_with_fallback":
            if fallback and fallback != "none" and fallback not in chain:
                chain.append(fallback)
            # Always keep local Ollama as final safety net in api_with_fallback mode
            # so a flaky internet connection never causes "Sorry, something went wrong."
            if "ollama" not in chain:
                chain.append("ollama")
        elif mode == "api_only":
            if fallback and fallback not in ("none", "ollama") and fallback not in chain:
                chain.append(fallback)
        return chain

    def status_summary(self) -> dict:
        chain = self._provider_chain()
        return {
            "llm_mode": self.cfg.get("llm_mode", "ollama"),
            "active_chain": chain,
            "last_provider": self.last_provider,
            "last_model": self.last_model,
            "last_latency_ms": self.last_latency_ms,
            "last_fallback_reason": self.last_fallback_reason,
            "last_error": self.last_error,
        }

    def _options(self, **overrides) -> dict:
        opts = {
            "num_ctx": int(self.cfg["num_ctx"]),
            "temperature": float(self.cfg["temperature"]),
            "num_predict": int(self.cfg["max_reply_tokens"]),
            "top_p": float(self.cfg.get("top_p", 0.95)),
            "top_k": int(self.cfg.get("top_k", 60)),
            "repeat_penalty": float(self.cfg.get("repeat_penalty", 1.05)),
            "presence_penalty": float(self.cfg.get("presence_penalty", 0.5)),
            "frequency_penalty": float(self.cfg.get("frequency_penalty", 0.3)),
        }
        opts.update(overrides)
        return opts

    def _trim_messages(self, messages: list[dict], tools: list[dict] | None, ctx_limit: int | None = None) -> list[dict]:
        """Keep system prompt + tool schemas + messages safely under context budget."""
        num_ctx = int(ctx_limit or self.cfg.get("num_ctx", 8192))
        max_reply = int(self.cfg.get("max_reply_tokens", 300))
        budget = max(1024, num_ctx - max_reply - 384)
        tool_tokens = int(len(json.dumps(tools or [], ensure_ascii=False)) / 3.0) if tools else 0
        avail = max(600, budget - tool_tokens)

        def est_msg(m: dict) -> int:
            c = len(str(m.get("content") or ""))
            tc = len(json.dumps(m.get("tool_calls") or [], ensure_ascii=False)) if m.get("tool_calls") else 0
            return int((c + tc) / 3.0) + 12

        if not messages:
            return messages
        sys_msgs = [m for m in messages[:1] if m.get("role") == "system"]
        rest = messages[len(sys_msgs) :]
        sys_cost = sum(est_msg(m) for m in sys_msgs)
        remaining = max(256, avail - sys_cost)

        kept: list[dict] = []
        used = 0
        for m in reversed(rest):
            cost = est_msg(m)
            if kept and used + cost > remaining:
                break
            kept.append(m)
            used += cost
        kept.reverse()
        while len(kept) > 1 and kept[0].get("role") == "tool":
            kept.pop(0)
        if len(kept) < len(rest):
            self.log(f"LLM context trimmed: kept {len(kept)}/{len(rest)} messages (tools~{tool_tokens}t, ctx={num_ctx})")
        return sys_msgs + kept

    # ------------------------------------------------------------------ native Ollama streaming
    async def _stream_ollama(self, messages, tools, on_text, cancel_event):
        base, model, _ = self._provider_info("ollama")
        url = base + "/api/chat"
        trimmed = self._trim_messages(messages, tools)
        effort = str(self.cfg.get("reasoning_effort") or "low").strip().lower()
        think_flag = effort in ("medium", "high")
        payload = {
            "model": model,
            "messages": trimmed,
            "stream": True,
            "think": think_flag,
            "keep_alive": self.cfg.get("keep_alive", -1),
            "options": self._options(),
        }
        if tools:
            payload["tools"] = tools
        content: list[str] = []
        tool_calls: list[dict] = []
        async with self.client.stream("POST", url, json=payload) as r:
            if r.status_code != 200:
                body = (await r.aread())[:400]
                raise RuntimeError(f"Ollama HTTP {r.status_code}: {body!r}")
            async for line in r.aiter_lines():
                if cancel_event is not None and cancel_event.is_set():
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    raise RuntimeError(f"Ollama error: {chunk['error']}")
                msg = chunk.get("message") or {}
                delta = msg.get("content") or ""
                if delta:
                    content.append(delta)
                    if on_text is not None:
                        on_text(delta)
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args) if args.strip() else {}
                        except json.JSONDecodeError:
                            args = {}
                    tool_calls.append({"function": {"name": fn.get("name"), "arguments": args or {}}})
                if chunk.get("done"):
                    break
        return "".join(content), tool_calls, model

    # ------------------------------------------------------------------ OpenAI-compatible SSE streaming
    async def _stream_openai(self, provider: str, messages, tools, on_text, cancel_event):
        base, model, api_key = self._provider_info(provider)
        if not base:
            raise RuntimeError(f"{provider}: base URL is empty")
        if not model:
            raise RuntimeError(f"{provider}: model name is empty")
        if provider != "custom" and not api_key:
            raise RuntimeError(f"{provider}: API key not set (add it in Admin Panel)")

        url = base + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if provider == "openrouter":
            headers["HTTP-Referer"] = "http://127.0.0.1:17494/admin"
            headers["X-Title"] = "Jarvis Local Assistant"

        trimmed = self._trim_messages(messages, tools, ctx_limit=max(16384, int(self.cfg.get("num_ctx", 8192))))
        max_tok = int(self.cfg.get("max_reply_tokens", 512))
        payload: dict = {
            "model": model,
            "messages": _to_openai_messages(trimmed),
            "stream": True,
            "temperature": float(self.cfg.get("temperature", 0.65)),
            "max_tokens": max_tok,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        # Apply configurable reasoning effort (hot-reloaded from Admin Panel)
        effort = str(self.cfg.get("reasoning_effort") or "low").strip().lower()
        sent_effort = False
        if effort in ("none", "low", "medium", "high"):
            if provider == "groq" and model.startswith("openai/gpt-oss-"):
                payload["reasoning_effort"] = "low" if effort == "none" else effort
                sent_effort = True
            elif provider in ("gemini", "openrouter", "custom"):
                if effort != "none":
                    payload["reasoning_effort"] = effort
                    sent_effort = True
                elif "nemotron" in model.lower():
                    payload["chat_template_kwargs"] = {"enable_thinking": False}
                    sent_effort = True

        timeout_s = float(self.cfg.get("api_timeout_s", 20.0))
        req_timeout = httpx.Timeout(connect=3.5, read=max(12.0, timeout_s), write=10.0, pool=10.0)
        content: list[str] = []
        tc_acc: dict[int, dict] = {}
        saw_reasoning = False

        for attempt in range(2):
            content.clear()
            tc_acc.clear()
            saw_reasoning = False
            async with self.client.stream("POST", url, headers=headers, json=payload, timeout=req_timeout) as r:
                if r.status_code != 200:
                    body = (await r.aread())[:400].decode("utf-8", "replace")
                    # If provider rejects reasoning_effort / chat_template_kwargs, retry once without it
                    if (
                        attempt == 0
                        and sent_effort
                        and r.status_code == 400
                        and any(k in body.lower() for k in ("reasoning_effort", "chat_template_kwargs", "unknown", "extra", "unsupported"))
                    ):
                        payload.pop("reasoning_effort", None)
                        payload.pop("chat_template_kwargs", None)
                        sent_effort = False
                        continue
                    raise RuntimeError(f"{provider} HTTP {r.status_code}: {body}")
                async for raw_line in r.aiter_lines():
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("error"):
                        err = chunk["error"]
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        raise RuntimeError(f"{provider} error: {msg}")
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if delta.get("reasoning") or delta.get("reasoning_content"):
                        saw_reasoning = True
                    txt = delta.get("content") or ""
                    if txt:
                        content.append(txt)
                        if on_text is not None:
                            on_text(txt)
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        slot = tc_acc.setdefault(idx, {"id": "", "name": "", "args": ""})
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["args"] += str(fn["arguments"])
            break

        tool_calls: list[dict] = []
        for idx in sorted(tc_acc):
            slot = tc_acc[idx]
            if not slot["name"]:
                continue
            try:
                args = json.loads(slot["args"]) if slot["args"].strip() else {}
            except json.JSONDecodeError:
                args = {}
            tool_calls.append({"id": slot["id"], "function": {"name": slot["name"], "arguments": args if isinstance(args, dict) else {}}})
        full_text = "".join(content)
        if not full_text.strip() and not tool_calls:
            if saw_reasoning:
                self.log(f"LLM {provider}/{model} returned empty content (reasoning exhausted max_tokens={max_tok}); raise max_reply_tokens or lower reasoning_effort")
            else:
                self.log(f"LLM {provider}/{model} returned empty content and no tool calls")
        return full_text, tool_calls, model

    # ------------------------------------------------------------------ public router
    async def stream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        on_text=None,
        cancel_event=None,
    ):
        """Stream chat completion across the configured provider chain with automatic fallback."""
        chain = self._provider_chain()
        now = time.monotonic()
        # Move temporarily unhealthy cloud providers (recent timeout/429) to the back for 30s
        # so live voice turns don't sit waiting on a dead endpoint every sentence.
        healthy = [p for p in chain if p == "ollama" or self._cooldown_until.get(p, 0.0) <= now]
        cooling = [p for p in chain if p not in healthy]
        ordered = healthy + cooling if healthy else chain

        last_exc: Exception | None = None
        fallback_reason = ""
        for idx, provider in enumerate(ordered):
            emitted_any = False

            def _wrapped_on_text(delta: str):
                nonlocal emitted_any
                emitted_any = True
                if on_text is not None:
                    on_text(delta)

            t0 = time.perf_counter()
            try:
                if provider == "ollama":
                    content, tool_calls, model = await self._stream_ollama(messages, tools, _wrapped_on_text, cancel_event)
                else:
                    content, tool_calls, model = await self._stream_openai(provider, messages, tools, _wrapped_on_text, cancel_event)
                self._cooldown_until.pop(provider, None)
                self.last_provider = provider
                self.last_model = model
                self.last_latency_ms = int((time.perf_counter() - t0) * 1000)
                self.last_fallback_reason = fallback_reason
                self.last_error = ""
                if provider != chain[0]:
                    self.log(f"LLM fallback succeeded -> {provider}/{model} ({self.last_latency_ms} ms)")
                return content, tool_calls
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                err_txt = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                self.last_error = f"{provider}: {err_txt}"
                if cancel_event is not None and cancel_event.is_set():
                    return "", []
                # Put flaky cloud provider on a short 30s cooldown on connect/timeout/429
                if provider != "ollama" and (
                    isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError, httpx.ReadTimeout))
                    or "HTTP 429" in err_txt
                    or "HTTP 5" in err_txt
                ):
                    self._cooldown_until[provider] = time.monotonic() + 30.0
                if emitted_any or idx == len(ordered) - 1:
                    raise
                fallback_reason = f"{provider} failed: {err_txt[:140]}"
                self.log(f"LLM {provider} failed ({err_txt[:160]}); falling back to {ordered[idx + 1]}")
        if last_exc is not None:
            raise last_exc
        return "", []

    async def warmup(self):
        if "ollama" not in self._provider_chain() and self.cfg.get("vision_provider", "ollama") != "ollama":
            return
        payload = {
            "model": self.cfg["model"],
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "think": False,
            "keep_alive": self.cfg.get("keep_alive", -1),
            "options": self._options(num_predict=1),
        }
        r = await self.client.post(self.url, json=payload)
        if r.status_code != 200:
            raise RuntimeError(f"warmup HTTP {r.status_code}: {r.text[:200]}")

    async def vision(self, image_b64: str, question: str) -> str:
        vp = str(self.cfg.get("vision_provider") or "ollama").strip().lower()
        q = question.strip() or "Briefly describe what is on this screen."
        sys_p = (
            "You are Jarvis, looking at the user's computer screen. "
            "Answer the question about the screenshot concisely and accurately "
            "in one or two plain-text sentences. If something is unclear, say so."
        )
        if vp in ("gemini", "openrouter", "custom"):
            base, model, api_key = self._provider_info(vp)
            if base and model and (vp == "custom" or api_key):
                headers = {"Content-Type": "application/json"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": sys_p},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": q},
                                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                            ],
                        },
                    ],
                    "max_tokens": 220,
                    "temperature": 0.2,
                }
                try:
                    r = await self.client.post(base + "/chat/completions", headers=headers, json=payload, timeout=30.0)
                    if r.status_code == 200:
                        data = r.json()
                        msg_obj = (data.get("choices") or [{}])[0].get("message") or {}
                        return str(msg_obj.get("content") or "").strip()
                    self.log(f"Vision API ({vp}) HTTP {r.status_code}; falling back to local Ollama")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"Vision API ({vp}) failed ({exc}); falling back to local Ollama")

        payload = {
            "model": self.cfg["model"],
            "messages": [
                {"role": "system", "content": sys_p},
                {"role": "user", "content": q, "images": [image_b64]},
            ],
            "stream": False,
            "think": False,
            "keep_alive": self.cfg.get("keep_alive", -1),
            "options": {"num_ctx": 4096, "temperature": 0.2, "num_predict": 220},
        }
        r = await self.client.post(self.url, json=payload)
        if r.status_code != 200:
            raise RuntimeError(f"vision HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        return ((data.get("message") or {}).get("content") or "").strip()

    async def unload(self):
        """Best-effort: ask Ollama to unload the local model so its VRAM is freed on shutdown."""
        try:
            r = await self.client.post(
                self.base + "/api/generate",
                json={"model": self.cfg.get("model", "qwen3.5:4b"), "keep_alive": 0},
                timeout=5.0,
            )
            await r.aread()
        except Exception:
            pass

    async def close(self):
        try:
            await self.client.aclose()
        except Exception:
            pass


def list_provider_models_sync(
    provider: str,
    cfg: dict,
    secrets: dict[str, str],
    override_key: str | None = None,
    override_base_url: str | None = None,
) -> dict:
    """Fetch live active model IDs for any provider (for Admin Panel dropdowns)."""
    p = (provider or "ollama").strip().lower()
    try:
        if p == "ollama":
            base = (override_base_url or cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
            models = list_ollama_models(base, timeout=3.0)
            return {"ok": True, "provider": p, "models": models}
        if p in PROVIDER_ENDPOINTS:
            base = PROVIDER_ENDPOINTS[p]
            key = (override_key if override_key is not None and override_key != "" else secrets.get(f"{p}_api_key", "")).strip()
        elif p == "custom":
            base = _normalize_openai_base(override_base_url if override_base_url is not None else str(cfg.get("custom_base_url") or ""))
            key = (override_key if override_key is not None and override_key != "" else secrets.get("custom_api_key", "")).strip()
        else:
            return {"ok": False, "provider": p, "error": f"Unknown provider: {p}", "models": []}
        if not base:
            return {"ok": False, "provider": p, "error": "Base URL is required.", "models": []}
        if p != "custom" and not key:
            return {"ok": False, "provider": p, "error": "API key is empty.", "models": []}
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        r = httpx.get(base + "/models", headers=headers, timeout=12.0)
        if r.status_code != 200:
            return {"ok": False, "provider": p, "error": f"HTTP {r.status_code}: {r.text[:200]}", "models": []}
        raw = r.json().get("data") or []
        models = sorted(
            {
                str(m.get("id") or "").removeprefix("models/")
                for m in raw
                if isinstance(m, dict) and m.get("id") and m.get("active", True) is not False
            }
        )
        # Filter obvious non-chat models on Groq/OpenAI endpoints
        if p == "groq":
            skip = ("whisper", "tts", "playai", "guard", "embed", "rerank", "orpheus")
            chat_models = [m for m in models if not any(s in m.lower() for s in skip)]
            if chat_models:
                models = chat_models
        return {"ok": True, "provider": p, "models": models}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "provider": p, "error": str(exc)[:220], "models": []}


def test_provider_sync(
    provider: str,
    cfg: dict,
    secrets: dict[str, str],
    override_key: str | None = None,
    override_model: str | None = None,
    override_base_url: str | None = None,
) -> dict:
    """Ping a single provider synchronously (used by Admin Panel's Test button)."""
    p = (provider or "ollama").strip().lower()
    t0 = time.perf_counter()
    try:
        if p == "ollama":
            base = (override_base_url or cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
            model = override_model or cfg.get("model") or "qwen3.5:4b"
            vr = httpx.get(base + "/api/version", timeout=3.0)
            if vr.status_code != 200:
                return {"ok": False, "provider": p, "error": f"HTTP {vr.status_code}: {vr.text[:160]}"}
            models = list_ollama_models(base, timeout=3.0)
            ms = int((time.perf_counter() - t0) * 1000)
            if model not in models and models:
                return {
                    "ok": False,
                    "provider": p,
                    "latency_ms": ms,
                    "models": models,
                    "error": f"Ollama up (v{vr.json().get('version')}), but model '{model}' not installed. Installed: {', '.join(models)}",
                }
            return {
                "ok": True,
                "provider": p,
                "model": model,
                "latency_ms": ms,
                "models": models,
                "message": f"Connected (v{vr.json().get('version')}) • {model} ready • {len(models)} models installed",
            }

        if p in PROVIDER_ENDPOINTS:
            base = PROVIDER_ENDPOINTS[p]
            model = (override_model or cfg.get(f"{p}_model") or PROVIDER_DEFAULT_MODELS[p]).strip()
            key = (override_key if override_key is not None and override_key != "" else secrets.get(f"{p}_api_key", "")).strip()
        elif p == "custom":
            base = _normalize_openai_base(override_base_url if override_base_url is not None else str(cfg.get("custom_base_url") or ""))
            model = (override_model if override_model is not None else str(cfg.get("custom_model") or "")).strip()
            key = (override_key if override_key is not None and override_key != "" else secrets.get("custom_api_key", "")).strip()
        else:
            return {"ok": False, "provider": p, "error": f"Unknown provider: {p}"}

        if not base:
            return {"ok": False, "provider": p, "error": "Base URL is required."}
        if not model:
            return {"ok": False, "provider": p, "error": "Model name is required."}
        if p != "custom" and not key:
            return {"ok": False, "provider": p, "error": "API key is empty."}

        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Say ok."}],
            "max_tokens": 120,
            "temperature": 0.0,
            "stream": False,
        }
        if p == "groq" and model.startswith("openai/gpt-oss-"):
            payload["reasoning_effort"] = "low"
        r = httpx.post(base + "/chat/completions", headers=headers, json=payload, timeout=15.0)
        ms = int((time.perf_counter() - t0) * 1000)
        if r.status_code != 200:
            err = f"HTTP {r.status_code}: {r.text[:220]}"
            if r.status_code == 404 or "model_not_found" in r.text:
                avail = list_provider_models_sync(p, cfg, secrets, override_key=key, override_base_url=override_base_url)
                if avail.get("models"):
                    return {
                        "ok": False,
                        "provider": p,
                        "latency_ms": ms,
                        "models": avail["models"],
                        "error": f"{err} | Available: {', '.join(avail['models'][:12])}",
                    }
            return {"ok": False, "provider": p, "latency_ms": ms, "error": err}
        msg_obj = (r.json().get("choices") or [{}])[0].get("message") or {}
        reply = str(msg_obj.get("content") or "").strip()
        if not reply and (msg_obj.get("reasoning") or msg_obj.get("reasoning_content")):
            reply = "(connected; reasoning model used test tokens thinking)"
        return {"ok": True, "provider": p, "model": model, "latency_ms": ms, "message": f"Connected • {model} replied {reply!r}"}
    except Exception as exc:  # noqa: BLE001
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "provider": p, "latency_ms": ms, "error": str(exc)[:220]}
