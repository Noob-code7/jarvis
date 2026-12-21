"""Localhost control API + Admin Panel server for Jarvis.

Bind address is 127.0.0.1 only, so nothing outside this laptop can reach it.

  GET  /             -> Admin Panel HTML
  GET  /admin        -> Admin Panel HTML
  GET  /status       -> live status + LLM router telemetry
  GET  /api/config   -> config + masked secret status + installed Ollama models
  POST /api/config   -> save config.json / data/secrets.json & hot-reload live
  POST /api/test-provider -> test Ollama/Groq/Gemini/OpenRouter/Custom connectivity
  GET  /api/logs     -> recent lines from data/logs/jarvis.log
  POST /toggle-mute  -> flips microphone mute and returns the new status
  POST /shutdown     -> asks Jarvis to shut down cleanly (also stops its backend)
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .admin_ui import ADMIN_HTML
from .config import LOG_DIR, SECRET_KEYS, load_secrets, mask_secret, save_config, save_secrets
from .llm import list_ollama_models, list_provider_models_sync, test_provider_sync


def _masked_secrets(secrets: dict[str, str]) -> dict[str, dict]:
    return {
        k: {"has_key": bool(secrets.get(k)), "masked": mask_secret(secrets.get(k, ""))}
        for k in SECRET_KEYS
    }


def start_control_server(ctx, log, port: int):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _origin_ok(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip().lower()
            if not origin:
                return True
            return origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost")

        def _send_json(self, code: int, payload: dict):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def _send_html(self, code: int, html: str):
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 65536))
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def _status(self) -> dict:
            tts = getattr(ctx, "tts", None)
            audio = getattr(ctx, "audio", None)
            aec = getattr(audio, "aec", None) if audio is not None else None
            llm = getattr(ctx, "llm", None)
            return {
                "running": True,
                "muted": bool(getattr(ctx, "muted", False)),
                "speaking": bool(tts.playing_audio()) if (tts is not None and hasattr(tts, "playing_audio")) else (bool(tts.busy()) if tts is not None else False),
                "processing": bool(getattr(ctx, "processing", False)),
                "speech": bool(getattr(ctx, "speech_active", False)),
                "state": str(getattr(ctx, "state", "listening")),
                "current_step": str(getattr(ctx, "current_step", "Idle")),
                "listen_mode": str(ctx.cfg.get("listen_mode") or "always_on"),
                "pending_confirm": (
                    (getattr(ctx, "pending_action", None) or {}).get("summary")
                    or getattr(ctx, "pending_power", None)
                    or ""
                ),
                "level": round(float(getattr(ctx, "mic_level", 0.0) or 0.0), 4),
                "vad_prob": round(float(getattr(ctx, "vad_prob", 0.0) or 0.0), 3),
                "far_rms": round(float(getattr(ctx, "far_rms", 0.0) or 0.0), 4),
                "aec_active": bool(audio.aec_enabled) if audio is not None else False,
                "aec_erle_db": round(float(aec.erle_db), 1) if aec is not None else 0.0,
                "barge_ins": int(getattr(ctx, "barge_in_count", 0) or 0),
                "voice": ctx.cfg.get("voice_profile"),
                "engine": ctx.cfg.get("tts_engine"),
                "llm": llm.status_summary() if (llm is not None and hasattr(llm, "status_summary")) else {},
            }

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0].rstrip("/") or "/"
            if path in ("/", "/admin"):
                self._send_html(200, ADMIN_HTML)
            elif path == "/status":
                self._send_json(200, self._status())
            elif path == "/api/config":
                secrets = load_secrets()
                models = list_ollama_models(str(ctx.cfg.get("ollama_url") or "http://127.0.0.1:11434"), timeout=1.5)
                self._send_json(
                    200,
                    {
                        "config": dict(ctx.cfg),
                        "secrets": _masked_secrets(secrets),
                        "ollama_models": models,
                    },
                )
            elif path == "/api/logs":
                lf = LOG_DIR / "jarvis.log"
                lines: list[str] = []
                if lf.exists():
                    try:
                        lines = lf.read_text(encoding="utf-8", errors="replace").splitlines()[-120:]
                    except Exception:
                        lines = []
                self._send_json(200, {"lines": lines})
            elif path == "/api/activity":
                items = ctx.get_activity(60) if hasattr(ctx, "get_activity") else []
                self._send_json(
                    200,
                    {
                        "current_step": str(getattr(ctx, "current_step", "Idle")),
                        "pending_confirm": (
                            (getattr(ctx, "pending_action", None) or {}).get("summary")
                            or getattr(ctx, "pending_power", None)
                            or ""
                        ),
                        "items": items,
                    },
                )
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if not self._origin_ok():
                self._send_json(403, {"error": "forbidden origin"})
                return
            path = self.path.split("?")[0].rstrip("/")
            if path == "/toggle-mute":
                self._read_json()
                ctx.toggle_mute()
                self._send_json(200, self._status())
            elif path == "/shutdown":
                self._read_json()
                self._send_json(200, {"ok": True, "stopping": True})
                threading.Timer(0.15, ctx.request_stop).start()
            elif path == "/api/config":
                body = self._read_json()
                cfg_updates = body.get("config") if isinstance(body.get("config"), dict) else {}
                sec_updates = body.get("secrets") if isinstance(body.get("secrets"), dict) else {}
                try:
                    new_cfg = save_config(cfg_updates)
                    new_secrets = save_secrets(sec_updates)
                    if hasattr(ctx, "reload_config"):
                        ctx.reload_config(new_cfg, new_secrets)
                    else:
                        ctx.cfg.update(new_cfg)
                    llm = getattr(ctx, "llm", None)
                    chain = llm.status_summary().get("active_chain", []) if (llm is not None and hasattr(llm, "status_summary")) else []
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "config": new_cfg,
                            "secrets": _masked_secrets(new_secrets),
                            "active_chain": chain,
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})
            elif path == "/api/test-provider":
                body = self._read_json()
                provider = str(body.get("provider") or "ollama")
                secrets = load_secrets()
                res = test_provider_sync(
                    provider,
                    ctx.cfg,
                    secrets,
                    override_key=body.get("api_key"),
                    override_model=body.get("model"),
                    override_base_url=body.get("base_url"),
                )
                self._send_json(200, res)
            elif path == "/api/list-models":
                body = self._read_json()
                provider = str(body.get("provider") or "ollama")
                secrets = load_secrets()
                res = list_provider_models_sync(
                    provider,
                    ctx.cfg,
                    secrets,
                    override_key=body.get("api_key"),
                    override_base_url=body.get("base_url"),
                )
                self._send_json(200, res)
            elif path == "/api/chat":
                body = self._read_json()
                text = str(body.get("text") or "").strip()
                speak = bool(body.get("speak", True))
                if not hasattr(ctx, "submit_text_sync"):
                    self._send_json(501, {"ok": False, "error": "Text input not supported."})
                    return
                res = ctx.submit_text_sync(text, speak=speak)
                self._send_json(200 if res.get("ok") else 400, res)
            elif path == "/api/stop-all":
                body = self._read_json()
                inc_timers = bool(body.get("include_timers", False))
                if hasattr(ctx, "halt_everything"):
                    msg = ctx.halt_everything(include_timers=inc_timers, speak=False)
                else:
                    msg = "Stopped."
                self._send_json(200, {"ok": True, "message": msg})
            else:
                self._send_json(404, {"error": "not found"})

    try:
        server = ThreadingHTTPServer(("127.0.0.1", int(port)), Handler)
    except Exception as exc:  # noqa: BLE001
        log(f"Control API could not bind 127.0.0.1:{port}: {exc}")
        return None
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="control-api", daemon=True).start()
    log(f"Control API + Admin Panel listening on http://127.0.0.1:{port}/admin")
    return server
