"""Configuration loading for Jarvis."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
LOG_DIR = DATA_DIR / "logs"
CONFIG_PATH = ROOT / "config.json"
SECRETS_PATH = DATA_DIR / "secrets.json"

DEFAULTS = {
    "assistant_name": "Jarvis",
    "user_name": "Justin",
    # LLM routing: "ollama" | "api_with_fallback" | "api_only"
    "llm_mode": "ollama",
    "api_provider": "groq",  # primary API: "groq" | "gemini" | "openrouter" | "custom"
    "fallback_provider": "ollama",  # "ollama" | "none" | "groq" | "gemini" | "openrouter" | "custom"
    "vision_provider": "ollama",  # "ollama" keeps analyze_screen local & fast
    "model": "qwen3.5:4b",
    "ollama_url": "http://127.0.0.1:11434",
    "groq_model": "openai/gpt-oss-120b",
    "gemini_model": "gemini-2.5-flash",
    "openrouter_model": "meta-llama/llama-3.3-70b-instruct:free",
    "custom_base_url": "",
    "custom_model": "",
    "api_timeout_s": 20.0,
    "reasoning_effort": "low",  # "default" | "none" | "low" | "medium" | "high"
    "num_ctx": 8192,
    "keep_alive": 300,
    "temperature": 0.65,
    "top_p": 0.95,
    "top_k": 60,
    "presence_penalty": 0.5,
    "frequency_penalty": 0.3,
    "repeat_penalty": 1.05,
    "max_reply_tokens": 512,
    "max_history_turns": 8,
    "barge_in": True,
    "listen_mode": "always_on",  # "always_on" | "wake_word" | "ptt"
    "barge_in_frames_thinking": 4,
    "barge_in_frames_speaking": 6,
    "aec_enabled": True,
    "aec_filter_ms": 256,
    "echo_guard_ratio": 0.35,
    "vad_engine": "silero",
    "vad_threshold_idle": 0.50,
    "vad_threshold_barge": 0.65,
    "fast_silence_ms": 480,
    "tool_gating": True,
    "interrupt_fade_ms": 25,
    "voice_profile": "Eric",
    "tts_engine": "kokoro",
    "tts_model_size": "",
    "voicebox_url": "http://127.0.0.1:17493",
    "voicebox_exe": r"C:\Users\HP\AppData\Roaming\sh.voicebox.app\backends\cuda\voicebox-server-cuda.exe",
    "voicebox_data_dir": r"C:\Users\HP\AppData\Roaming\sh.voicebox.app",
    "voicebox_port": 17493,
    "stt_model": "base.en",
    "stt_device": "cpu",
    "stt_compute_type": "int8",
    "sample_rate": 16000,
    "wake_threshold": 0.5,
    "vad_threshold": 0.008,
    "silence_ms": 650,
    "mute_key": "f9",
    "control_port": 17494,
    "chime": True,
    "tray_icon": True,
    "weather_location": "",
    "input_device": None,
    "output_device": None,
    "cdp_port": 9222,
    "browser_profile_dir": "data/browser-profile",
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        cfg.update(user)
    for d in (DATA_DIR, CACHE_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
    return cfg


def save_config(updates: dict) -> dict:
    """Persist allowed config keys to config.json and return the merged config."""
    cfg = load_config()
    for k, v in (updates or {}).items():
        if k in DEFAULTS:
            cfg[k] = v
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return cfg


SECRET_KEYS = ("groq_api_key", "gemini_api_key", "openrouter_api_key", "custom_api_key")


def load_secrets() -> dict[str, str]:
    """Load API keys from data/secrets.json (never committed or echoed in full)."""
    out = {k: "" for k in SECRET_KEYS}
    if SECRETS_PATH.exists():
        try:
            data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k in SECRET_KEYS:
                    if isinstance(data.get(k), str):
                        out[k] = data[k].strip()
        except Exception:
            pass
    return out


def save_secrets(updates: dict[str, str]) -> dict[str, str]:
    """Update API keys in data/secrets.json. Empty string clears; None / omitted leaves unchanged."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cur = load_secrets()
    for k, v in (updates or {}).items():
        if k in SECRET_KEYS and v is not None:
            cur[k] = str(v).strip()
    SECRETS_PATH.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    return cur


def mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"
