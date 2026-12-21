"""Jarvis orchestrator: 100% local, full-duplex "Live Call" voice assistant.

One continuous AudioEngine (16 kHz / 32 ms input with PBFDAF AEC + Silero VAD v6,
24 kHz persistent OutputStream ring buffer with 25 ms fade-out interrupts) feeds a
single always-on session loop across ALL states: listening, hearing, thinking,
tool execution, and speaking.

Press F9 anywhere to mute / unmute the microphone.
"""
from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import os
import random
import re
import sys
import threading
import time
import traceback
from logging.handlers import RotatingFileHandler

import numpy as np

from . import tools as tools_mod
from .audio import INPUT_BLOCK, INPUT_SR, AudioEngine
from .browser import Browser
from .config import DATA_DIR, LOG_DIR, load_config, load_secrets
from .control import start_control_server
from .llm import LLM, ensure_ollama
from .memory import Memory
from .pc import enable_dpi_awareness
from .stt import STT
from .tools import POWER_DANGEROUS
from .tray import set_tray_state, start_tray
from .tts import TTS, ensure_voicebox, make_tone_wav

SAMPLE_RATE = INPUT_SR

_WAKE_PREFIX = re.compile(r"^\s*(?:(?:hey|hi|ok|okay|yo)\s*,?\s*)?jarvis\b[\s,.:;!?\-]*", re.IGNORECASE)


def strip_wake_prefix(text: str) -> tuple[str, bool]:
    """Drop an optional leading 'Hey Jarvis' / 'Jarvis' so it never reaches the LLM."""
    m = _WAKE_PREFIX.match(text or "")
    if not m:
        return (text or "").strip(), False
    return text[m.end() :].strip(), True


POWER_QUESTIONS = {
    "shutdown": "Shall I shut down the laptop now?",
    "restart": "Shall I restart the laptop now?",
    "sleep": "Shall I put the laptop to sleep now?",
}

# Fixed keyword gates prevent a small 4B model from calling slow/unrequested tools.
_TOOL_KEYWORDS = {
    "daily_briefing": re.compile(
        r"\b(brief|briefing|overview|rundown|run\s+down|catch\s+me\s+up|agenda|schedule|"
        r"what'?s\s+(?:going\s+on|happening)|how'?s\s+my\s+day|daily\s+(?:brief|summary|update))\b",
        re.I,
    ),
    "get_weather": re.compile(
        r"\b(weather|rain\w*|temperature|temp|forecast|humid\w*|wind\w*|sunny|cloud\w*|snow\w*|"
        r"umbrella|degrees|climate|aqi|air\s+quality|outside)\b",
        re.I,
    ),
    "get_system_status": re.compile(
        r"\b(battery|charge|charging|cpu|ram|memory|disk|storage|system\s+status|"
        r"performance|resources?|laptop\s+status|pc\s+status|fan\s+speed|how'?s\s+(?:my|the)\s+(?:system|laptop|pc))\b",
        re.I,
    ),
    "get_current_time": re.compile(
        r"\b(what(?:'s|\s+is)\s+the\s+(?:time|date|day)|what\s+(?:time|day|date)\s+is\s+it|"
        r"current\s+(?:time|date)|tell\s+me\s+the\s+(?:time|date)|time\s+now|today'?s\s+date|"
        r"clock|what\s+year|what\s+month|weekday)\b",
        re.I,
    ),
}

# Tool categories for lightweight dynamic schema gating (cuts prompt tokens & stops
# qwen3.5:4b from firing unrequested tools during casual conversation).
_TOOL_GROUPS = {
    "browser": (
        re.compile(
            r"\b(open|go\s+to|goto|visit|browse|google|search|look\s+up|youtube|yt|gmail|"
            r"website|site|webpage|url|http|www|\.com|\.org|\.in|\.net|tab|tabs|click|scroll|"
            r"refresh|reload|back|forward|read\s+(?:this|the)\s+page|what\s+does\s+(?:this|the)\s+page|"
            r"play|watch|pause|resume|unpause|skip|jump|seek|next\s+video|previous\s+video|stop\s+the\s+video|"
            r"first\s+video|second\s+video|third\s+video|type|press|enter|sign\s+in|chrome|brave|edge|firefox)\b",
            re.I,
        ),
        {"open_url", "youtube_play", "browser_control", "media_control"},
    ),
    "apps_pc": (
        re.compile(
            r"\b(open|launch|start|close|quit|kill|exit|focus|switch\s+to|go\s+(?:to|inside|into)|"
            r"navigate|folder|directory|drive|c\s*drive|d\s*drive|e\s*drive|this\s+pc|my\s+computer|"
            r"downloads|documents|desktop|pictures|videos|music|window|windows|"
            r"notepad|calculator|calc|paint|settings|terminal|cmd|explorer|file\s+explorer|files|spotify|vlc|code|vscode|"
            r"click|double[\s-]?click|right[\s-]?click|drag|move\s+(?:the\s+)?mouse|cursor|scroll|"
            r"type|write|press|hotkey|ctrl|alt|shift|win|windows\s+key|app|program)\b",
            re.I,
        ),
        {"open_app", "open_folder", "close_app", "computer_control", "open_url"},
    ),
    "audio_media": (
        re.compile(
            r"\b(volume|louder|quieter|softer|percent|mute|unmute|sound|audio|"
            r"turn\s+(?:it\s+)?(?:up|down)|raise|lower|too\s+loud|too\s+quiet|"
            r"pause|resume|unpause|play|stop|next|previous|prev|track|song|music|video|skip|continue)\b",
            re.I,
        ),
        {"set_volume", "set_mute", "media_control", "browser_control"},
    ),
    "power": (
        re.compile(r"\b(lock|shut\s*down|shutdown|restart|reboot|sleep|power\s+off|turn\s+off\s+(?:the\s+)?(?:laptop|pc|computer)|cancel\s+shutdown)\b", re.I),
        {"lock_screen", "power_action"},
    ),
    "info": (
        re.compile(
            r"\b(what\s+(?:time|date|day|year|month)|what(?:'s|\s+is)\s+the\s+(?:time|date|day)|"
            r"today'?s\s+date|time\s+now|current\s+(?:time|date)|clock|weekday|"
            r"weather|rain|temp|temperature|forecast|humid|wind|sunny|cloud|snow|aqi|"
            r"battery|charge|cpu|ram|memory|disk|storage|system\s+status|laptop\s+status|pc\s+status|"
            r"how'?s\s+(?:my|the)\s+(?:system|laptop|pc|battery|day)|performance|"
            r"brief|briefing|overview|rundown|agenda|catch\s+me\s+up)\b",
            re.I,
        ),
        {"get_current_time", "get_weather", "get_system_status", "daily_briefing"},
    ),
    "timers": (
        re.compile(r"\b(timer|timers|alarm|alarms|remind\s+me\s+in|countdown|set\s+a\s+timer|cancel\s+timers?)\b", re.I),
        {"set_timer", "cancel_timers"},
    ),
    "memory_notes": (
        re.compile(r"\b(note|notes|remember|forget|memory|favourite|favorite|about\s+me|saved\s+facts?|take\s+a\s+note|write\s+down)\b", re.I),
        {"take_note", "search_notes", "remember_fact", "forget_fact", "list_facts"},
    ),
    "clipboard_files": (
        re.compile(
            r"\b(clipboard|paste|copy|copied|find|search|file|files|folder|directory|"
            r"rename|move|delete|remove|trash|recycle|organize|clean\s+up|sort\s+(?:files|downloads|desktop)|"
            r"pdf|document|create\s+(?:a\s+)?pdf|read\s+(?:the\s+)?pdf|summarize\s+(?:the\s+)?pdf|"
            r"downloads|documents|desktop|pictures|videos|music|onedrive)\b",
            re.I,
        ),
        {"clipboard_get", "clipboard_set", "search_files", "rename_file", "move_file", "delete_file", "organize_folder", "read_pdf", "create_pdf", "open_folder"},
    ),
    "research": (
        re.compile(
            r"\b(research|paper|papers|arxiv|study|studies|journal|citation|sources|links|"
            r"web\s+search|search\s+the\s+web|look\s+up|summarize|summary|fetch|article|webpage|url|http|https)\b",
            re.I,
        ),
        {"web_search", "fetch_page", "search_papers", "create_pdf", "take_note"},
    ),
    "screen": (
        re.compile(r"\b(screen|screenshot|display|what(?:'s|\s+is)\s+on\s+my\s+screen|look\s+at\s+(?:my\s+)?screen|read\s+this|explain\s+this|error\s+on|what\s+am\s+i\s+looking\s+at)\b", re.I),
        {"analyze_screen"},
    ),
    "brain": (
        re.compile(
            r"\b(switch\s+(?:to|brain|model|provider)|use\s+(?:local|offline|ollama|groq|gemini|openrouter|nemotron|nvidia|cloud|api|hybrid)|"
            r"go\s+(?:local|offline|cloud)|local\s+(?:mode|brain|model)|offline\s+mode|cloud\s+(?:mode|brain)|"
            r"stop\s+using\s+(?:the\s+)?(?:api|cloud|groq|nemotron|gemini|internet)|don'?t\s+use\s+(?:the\s+)?(?:api|cloud|internet)|"
            r"run\s+(?:only\s+)?on\s+(?:my\s+)?laptop|change\s+(?:brain|model|provider))\b",
            re.I,
        ),
        {"switch_brain"},
    ),
    "stop": (
        re.compile(r"\b(stop\s+everything|abort\s+everything|cancel\s+everything|halt\s+everything|stop\s+all|abort\s+all|cancel\s+all)\b", re.I),
        {"stop_everything"},
    ),
}

_STYLE_NUDGES = (
    "keep it extra brief - one short sentence is enough if it says everything.",
    "open with a different word than your previous reply did.",
    "a light touch of dry wit is welcome if it fits naturally.",
    "lead with the result and stop - no sign-off and no offer.",
    "be a little warmer than usual, still concise.",
    "sound brisk and matter-of-fact this time.",
    "put it in completely fresh words instead of echoing the tool's phrasing.",
    "a relaxed, conversational tone fits this turn.",
    "vary the sentence shape from your earlier answers.",
    "keep it plain and direct, with no filler words at the start.",
    "answer as a quick, confident aside.",
    "if a second sentence helps, make it add something new rather than a pleasantry.",
)


_HALLUCINATIONS = re.compile(
    r"^\s*(?:"
    r"thank(?:s|\s+you)\s+(?:very\s+much\s+)?for\s+(?:watching|listening)[.!\s]*|"
    r"please\s+subscribe[.!\s]*|"
    r"subscribe\s+to\s+(?:my|the)\s+channel[.!\s]*|"
    r"bye[\s\-]*bye[.!\s]*|"
    r"you[.!\s]*|"
    r"mm+[\s.!?]*|hm+[\s.!?]*|uh+[\s.!?]*|um+[\s.!?]*|ah+[\s.!?]*|"
    r"[.\s,!?…\-]+"
    r")$",
    re.I,
)


def is_stt_hallucination(text: str) -> bool:
    """Reject common Whisper outputs triggered by humming, sighs, or background noise."""
    s = (text or "").strip()
    if not s or not re.search(r"[A-Za-z0-9]", s):
        return True
    return bool(_HALLUCINATIONS.match(s))


_STOP_ALL_RE = re.compile(
    r"^\s*(?:please\s+)?(?:stop|abort|cancel|halt)\s+(?:everything|all(?:\s+tasks|\s+actions)?|right\s+now)(?:\s+and\s+(?:cancel\s+)?timers?)?[.!\s]*$",
    re.I,
)
_RETRY_SAFE_TOOLS = {"get_weather", "daily_briefing", "web_search", "fetch_page", "search_papers"}


def select_tool_schemas(text: str, all_schemas: list[dict], gating_enabled: bool = True) -> list[dict]:
    """Return only relevant tool schemas for `text` (0 tools for pure small talk)."""
    if not gating_enabled:
        return all_schemas
    t = (text or "").strip()
    if not t:
        return []
    wanted: set[str] = set()
    for _group, (pat, names) in _TOOL_GROUPS.items():
        if pat.search(t):
            wanted.update(names)
    if not wanted:
        return []
    return [s for s in all_schemas if (s.get("function") or {}).get("name") in wanted]


def _already_running_pid() -> int | None:
    """Return the pid of another live Jarvis instance recorded in data/jarvis.pid, if any."""
    try:
        pid = int((DATA_DIR / "jarvis.pid").read_text(encoding="utf-8").strip())
    except Exception:
        return None
    if pid == os.getpid():
        return None
    try:
        import psutil

        p = psutil.Process(pid)
        if p.is_running():
            cmd = " ".join(p.cmdline()).lower()
            if "jarvis" in cmd:
                return pid
    except Exception:
        pass
    return None


class SentenceSplitter:
    """Splits streamed LLM text into speakable sentences (with a hard length cap)."""

    _ABBREV = {"mr", "mrs", "ms", "dr", "prof", "st", "vs", "etc", "e.g", "i.e", "jr", "sr"}

    def __init__(self, on_sentence, max_chars: int = 200):
        self._on = on_sentence
        self._buf = ""
        self._max = max_chars

    def feed(self, delta: str):
        self._buf += delta
        self._drain(False)

    def flush(self):
        self._drain(True)

    def _emit(self, seg: str):
        seg = seg.strip()
        if seg and re.search(r"[A-Za-z0-9]", seg):
            self._on(seg)

    @classmethod
    def _ends_with_abbrev(cls, seg: str) -> bool:
        cleaned = seg.rstrip().rstrip("\"'”’)]")
        if not cleaned.endswith("."):
            return False
        words = cleaned.split()
        if not words:
            return False
        last = words[-1].rstrip(".").lower()
        return last in cls._ABBREV

    def _drain(self, final: bool):
        while True:
            buf = self._buf
            m = re.search(r"(?<=[.!?…])[\"')\]]*\s+", buf)
            if m:
                seg = buf[: m.end()].strip()
                if self._ends_with_abbrev(seg) and m.end() < len(buf):
                    m2 = re.search(r"(?<=[.!?…])[\"')\]]*\s+", buf[m.end() :])
                    if m2:
                        end = m.end() + m2.end()
                        seg = buf[:end].strip()
                        self._buf = buf[end:]
                        self._emit(seg)
                        continue
                    break
                self._buf = buf[m.end() :]
                self._emit(seg)
                continue
            if len(buf) > self._max:
                limit = self._max
                cut = max(buf.rfind(", ", 0, limit), buf.rfind("; ", 0, limit), buf.rfind(": ", 0, limit))
                if cut < 40:
                    cut = buf.rfind(" ", 0, limit)
                if cut < 20:
                    cut = limit
                seg = buf[: cut + 1].strip()
                self._buf = buf[cut + 1 :].lstrip()
                self._emit(seg)
                continue
            break
        if final:
            rest = self._buf.strip()
            self._buf = ""
            if rest:
                self._emit(rest)


class _TurnState:
    """Tracks one conversational turn's cancellation & played-only memory commit."""

    __slots__ = ("turn_id", "user_text", "cancel", "heard_parts", "gen_start", "committed", "lock", "interrupted", "fallback_reply")

    def __init__(self, turn_id: int, user_text: str):
        self.turn_id = turn_id
        self.user_text = user_text
        self.cancel = threading.Event()  # thread-safe: readable from asyncio + worker threads
        self.heard_parts: list[str] = []
        self.gen_start = 0
        self.committed = False
        self.interrupted = False
        self.fallback_reply = ""
        self.lock = threading.Lock()


class Jarvis:
    def __init__(self):
        self.cfg = load_config()
        self.log = self._setup_logging()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.frame_q: asyncio.Queue | None = None
        self.stop_event = threading.Event()
        self._debug = bool(os.environ.get("JARVIS_DEBUG"))

        # Live status exposed to control API & floating pill
        self.muted = False
        self._mute_key_down = False
        self.state = "starting"  # starting | listening | hearing | thinking | tool | speaking | muted
        self.mic_level = 0.0
        self.vad_prob = 0.0
        self.far_rms = 0.0
        self.speech_active = False
        self.processing = False
        self.barge_in_count = 0

        # Active turn & cancellation state
        self._turn_seq = 0
        self._active_turn: _TurnState | None = None
        self._active_task: asyncio.Task | None = None
        self._turn_t0 = 0.0
        self._ack_played_turn = False
        self._barge_fired: asyncio.Event | None = None

        self.pending_power: str | None = None
        self.pending_action: dict | None = None
        self._pending_reasked = False
        self.current_step = "Idle"
        self.activity: collections.deque[dict] = collections.deque(maxlen=120)
        self._activity_lock = threading.Lock()
        self._text_lock = asyncio.Lock() if False else threading.Lock()
        self._ptt_held = False
        self.timers: list[threading.Timer] = []
        self.tray = None
        self.control_server = None
        self.owned_proc = None

        self._cue_mute = make_tone_wav([(680, 0.06), (470, 0.10)], amp=0.07)
        self._cue_unmute = make_tone_wav([(520, 0.06), (800, 0.10)], amp=0.07)
        self._chime_timer = make_tone_wav([(880, 0.09), (1175, 0.09), (880, 0.12)])

        self.memory = Memory(DATA_DIR / "jarvis.db")
        self.secrets = load_secrets()
        self.llm = LLM(self.cfg, self.log, self.secrets)
        self.browser = Browser(self.cfg, self.log)
        enable_dpi_awareness()

        self.audio: AudioEngine | None = None
        self.tts: TTS | None = None
        self.stt: STT | None = None
        self._all_tool_schemas = tools_mod.schemas()

    # ------------------------------------------------------------------ logging
    def _setup_logging(self):
        logger = logging.getLogger("jarvis")
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        try:
            if sys.stdout is not None:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        fmt = logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S")
        fh = RotatingFileHandler(LOG_DIR / "jarvis.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
        if sys.stdout is not None:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            logger.addHandler(sh)
        logger.propagate = False
        return logger.info

    # ------------------------------------------------------------------ audio frame ingress
    def _on_audio_frame(self, raw, clean, vad_prob: float, raw_rms: float, clean_rms: float, far_rms: float, dt: bool):
        self.vad_prob = vad_prob
        self.far_rms = far_rms
        loop = self.loop
        q = self.frame_q
        if loop is None or q is None:
            return
        try:
            loop.call_soon_threadsafe(self._push_frame, (raw, clean, vad_prob, raw_rms, clean_rms, far_rms, dt))
        except RuntimeError:
            pass

    def _push_frame(self, item):
        q = self.frame_q
        if q is None:
            return
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass

    # ------------------------------------------------------------------ live activity feed
    def _record_activity(self, kind: str, summary: str, detail: str = "", status: str = "info"):
        ev = {
            "ts": datetime.datetime.now().strftime("%H:%M:%S"),
            "kind": kind,
            "status": status,
            "summary": str(summary)[:180],
            "detail": str(detail)[:400],
        }
        with self._activity_lock:
            self.activity.append(ev)

    def get_activity(self, limit: int = 50) -> list[dict]:
        with self._activity_lock:
            items = list(self.activity)
        return items[-max(1, min(120, int(limit or 50))) :]

    def request_confirmation(self, kind: str, summary: str, question: str, execute) -> str:
        """Register any sensitive action (send/delete/buy/run/power) for spoken yes/no confirmation."""
        self.pending_action = {
            "kind": kind,
            "summary": summary,
            "question": question,
            "execute": execute,
        }
        self._pending_reasked = False
        self.current_step = f"Awaiting confirmation: {summary}"
        self._record_activity("confirm", f"Confirmation requested: {summary}", question, status="pending_confirm")
        return (
            f"Confirmation required: {summary} has NOT been executed yet. "
            f"Ask the user out loud: {question}"
        )

    def halt_everything(self, include_timers: bool = False, speak: bool = True) -> str:
        """Emergency stop: halt speech, LLM, active turn, pending confirmation, and optionally timers."""
        self._cancel_active_turn("stop-everything")
        had_pending = self.pending_action is not None or self.pending_power is not None
        self.pending_action = None
        self.pending_power = None
        self._pending_reasked = False
        cancelled_timers = self.cancel_timers() if include_timers else 0
        self.current_step = "Stopped everything"
        self.state = "muted" if self.muted else "listening"
        parts = ["Stopped active speech and tasks"]
        if had_pending:
            parts.append("cleared pending confirmation")
        if cancelled_timers:
            parts.append(f"cancelled {cancelled_timers} timer(s)")
        msg = ", ".join(parts) + "."
        self._record_activity("stop", "Emergency stop", msg, status="ok")
        self.log(f"HALT ALL: {msg}")
        if speak and self.tts is not None:
            try:
                self.tts.speak("Stopped.")
            except Exception:
                pass
        return msg

    # ------------------------------------------------------------------ mute key (F9 / PTT)
    def _install_mute_key(self):
        key = str(self.cfg.get("mute_key") or self.cfg.get("ptt_key") or "").strip().lower()
        if not key:
            return
        try:
            import keyboard

            def _on_press(_e):
                if self._mute_key_down:
                    return
                self._mute_key_down = True
                if str(self.cfg.get("listen_mode") or "always_on").lower() == "ptt":
                    self._ptt_held = True
                    self.state = "listening"
                    if self.tts is not None and self.tts.playing_audio():
                        self._cancel_active_turn_threadsafe("ptt-barge-in")
                    return
                self.toggle_mute()

            def _on_release(_e):
                self._mute_key_down = False
                if str(self.cfg.get("listen_mode") or "always_on").lower() == "ptt":
                    self._ptt_held = False

            keyboard.on_press_key(key, _on_press, suppress=False)
            keyboard.on_release_key(key, _on_release, suppress=False)
            self.log(f"Hotkey bound: {key.upper()} (mute toggle in always_on/wake_word, hold to talk in ptt)")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Mute key hook failed ({exc}); use the tray icon or Jarvis Control window")

    def toggle_mute(self):
        """Flip microphone mute (safe from keyboard hook, tray, or HTTP control API threads)."""
        self._set_muted(not self.muted)

    def _set_muted(self, muted: bool):
        muted = bool(muted)
        changed = muted != self.muted
        self.muted = muted
        if changed:
            self.log("MUTED - not listening (press F9 to unmute)" if muted else "UNMUTED - listening for speech")
            self.state = "muted" if muted else "listening"
        if muted and changed:
            # Cancel active turn thread-safely on the event loop
            self._cancel_active_turn_threadsafe(reason="muted")
        try:
            set_tray_state(self.tray, muted)
        except Exception:
            pass
        if changed and self.cfg.get("chime", True):
            cue = self._cue_mute if muted else self._cue_unmute
            try:
                if self.tts is not None:
                    self.tts.play_bytes(cue, lead_ms=0.0, tail_ms=40.0)
            except Exception:
                pass

    def _record_interrupted(self, turn: _TurnState | None, info: tuple[str, float] | None):
        if turn is None or not info:
            return
        text, ratio = info
        if not text or ratio < 0.20:
            return
        tag = f"{text} [interrupted]"
        with turn.lock:
            if tag not in turn.heard_parts and text not in turn.heard_parts:
                turn.heard_parts.append(tag)

    def _cancel_active_turn_threadsafe(self, reason: str = "barge-in"):
        turn = self._active_turn
        if turn is not None:
            turn.interrupted = True
            turn.cancel.set()
        if self.tts is not None:
            try:
                info = self.tts.interrupt()
                self._record_interrupted(turn, info)
            except Exception:
                pass
        loop = self.loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._cancel_active_turn_loop, reason)
            except RuntimeError:
                pass

    def _cancel_active_turn_loop(self, reason: str = "barge-in"):
        ev = self._barge_fired
        if ev is not None and not ev.is_set():
            ev.set()
        task = self._active_task
        if task is not None and not task.done():
            task.cancel()

    def _cancel_active_turn(self, reason: str = "barge-in"):
        """Cancel the active turn (must be called on the event loop thread)."""
        turn = self._active_turn
        if turn is not None:
            turn.interrupted = True
            turn.cancel.set()
        if self.tts is not None:
            try:
                info = self.tts.interrupt()
                self._record_interrupted(turn, info)
            except Exception:
                pass
        self._cancel_active_turn_loop(reason)

    # ------------------------------------------------------------------ played-only memory tracking
    def _on_tts_segment_done(self, gen: int, text: str, completed: bool, ratio: float):
        turn = self._active_turn
        if turn is None or not text:
            return
        with turn.lock:
            if completed:
                if text not in turn.heard_parts:
                    turn.heard_parts.append(text)
            elif ratio >= 0.20:
                tag = f"{text} [interrupted]"
                if tag not in turn.heard_parts and text not in turn.heard_parts:
                    turn.heard_parts.append(tag)

    def _commit_turn(self, turn: _TurnState | None, full_text: str = ""):
        if turn is None:
            return
        with turn.lock:
            if turn.committed:
                return
            turn.committed = True
            if turn.interrupted:
                assistant_text = " ".join(turn.heard_parts).strip()
                if not assistant_text and turn.fallback_reply:
                    assistant_text = f"{turn.fallback_reply} [interrupted before speaking]"
            else:
                assistant_text = full_text.strip() or " ".join(turn.heard_parts).strip()
        if turn.user_text:
            self.memory.add_message("user", turn.user_text)
        if assistant_text:
            self.memory.add_message("assistant", assistant_text)
            self.log(f"JARVIS: {assistant_text[:300]!r}")
            self._record_activity("assistant", assistant_text, "", status="interrupted" if turn.interrupted else "ok")
        if self._active_turn is turn and not (self.pending_action or self.pending_power):
            self.current_step = "Idle"

    # ------------------------------------------------------------------ helpers used by tools
    def _speak_sentence(self, sentence: str, turn: _TurnState | None = None):
        if turn is not None and turn.cancel.is_set():
            return
        if self._barge_fired is not None and self._barge_fired.is_set():
            return
        elapsed = time.perf_counter() - self._turn_t0
        self.log(f"say (+{elapsed:.2f}s): {sentence[:120]!r}")
        self.tts.speak(sentence)

    def run_vision(self, image_b64: str, question: str) -> str:
        fut = asyncio.run_coroutine_threadsafe(self.llm.vision(image_b64, question), self.loop)
        return fut.result(timeout=180)

    def schedule_timer(self, seconds: int, label: str):
        def fire():
            try:
                self.loop.call_soon_threadsafe(self._spawn_notification, f"Timer's done. {label}.")
            except RuntimeError:
                pass

        t = threading.Timer(seconds, fire)
        t.daemon = True
        self.timers.append(t)
        t.start()

    def cancel_timers(self) -> int:
        n = 0
        for t in list(self.timers):
            if t.is_alive():
                t.cancel()
                n += 1
        self.timers = [t for t in self.timers if t.is_alive()]
        return n

    def _spawn_notification(self, text: str):
        if self.stop_event.is_set():
            return
        asyncio.ensure_future(self._notify(text))

    async def _notify(self, text: str):
        self.log(f"NOTIFY: {text}")
        if self.cfg.get("chime", True):
            self.tts.play_bytes(self._chime_timer)
        self.tts.speak(text)

    def request_stop(self):
        self.stop_event.set()

    def reload_config(self, new_cfg: dict, new_secrets: dict[str, str] | None = None):
        """Hot-apply config.json & data/secrets.json immediately from the Admin Panel."""
        self.cfg.update(new_cfg)
        if new_secrets is not None:
            self.secrets = dict(new_secrets)
        if self.llm is not None:
            self.llm.update_config(self.cfg, self.secrets)
        if self.audio is not None:
            self.audio.aec_enabled = bool(self.cfg.get("aec_enabled", True))
        chain = self.llm.status_summary().get("active_chain", []) if self.llm else []
        self.log(f"Config hot-reloaded: mode={self.cfg.get('llm_mode')} chain={' -> '.join(chain)} aec={self.cfg.get('aec_enabled', True)} barge_in={self.cfg.get('barge_in', True)}")

    # ------------------------------------------------------------------ system prompt
    def _system_prompt(self, style: str | None = None, has_tools: bool = True) -> str:
        now = datetime.datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")
        name = self.cfg["assistant_name"]
        user = self.cfg["user_name"]
        facts = self.memory.facts_text(30) or "(nothing saved yet)"
        notes_n = self.memory.notes_count()
        cue = style or random.choice(_STYLE_NUDGES)
        tool_block = ""
        if has_tools:
            tool_block = """
USING TOOLS - THIS IS CRITICAL:
- When the user asks you to DO something, or asks for information a tool can provide, you MUST call the matching tool first. Never just claim an action was done.
- Only say something happened (opened, played, paused, clicked, typed, closed, locked, volume or mute changed, skipped, remembered, noted, copied, timer set) if a tool returned success in THIS turn.
- Never guess facts a tool can provide: time/date, weather, battery/system status, notes, remembered facts, files, or what is on the screen.
- Anything about the current screen -> analyze_screen. Do NOT call analyze_screen unless the user asks what is on the screen.
- Websites & web searches -> open_url (current tab; new_tab=true only if asked). open_app is only for installed programs.
- Drives, folders, and File Explorer ("open C drive", "go inside C drive", "open Downloads", "open This PC") -> open_folder. Never click blindly inside File Explorer.
- File management -> search_files, rename_file, move_file, delete_file (Recycle Bin, asks confirmation), organize_folder (preview with dry_run=true first; dry_run=false asks confirmation).
- PDFs -> read_pdf (extract text to summarize/answer), create_pdf (save clean formatted PDF in Documents).
- Headless research & web summaries -> web_search (no browser needed), fetch_page (read article URL), search_papers (arXiv API; save_as writes .md/.pdf in Documents).
- Playing a specific YouTube video ("play X on YouTube", "watch X") -> youtube_play. Never call youtube_play unless the user explicitly asks to play/watch something.
- Clicking a video already visible on screen ("click the second video", "open the first video") -> browser_control click "second video" (do NOT use analyze_screen unless asked what is on screen).
- Switching brain/model/provider ("switch to local", "use Groq", "go offline mode", "use Nemotron") -> switch_brain.
- Emergency stop ("stop everything", "abort all") -> stop_everything.
- Never claim you clicked, opened, navigated, sent, deleted, or played something unless the tool returned success in THIS turn. If a tool failed or found 0 items, say so honestly.
- Pausing, resuming, or seeking the video already open -> browser_control pause/resume/toggle_play/seek (or media_control). Never reload via youtube_play/open_url.
- Clicking links/buttons, typing into web fields, scrolling, tabs, reading page text -> browser_control.
- Desktop apps/windows/mouse/keyboard outside web pages -> computer_control.
- daily_briefing is ONLY when the user explicitly asks for their briefing/overview.
- "Remember that..." -> remember_fact. "Take a note..." -> take_note. Questions about notes -> search_notes.
- Shutdown/restart/sleep -> call power_action only; the system handles confirmation.
- Never mention tool names or that you called a function.
"""
        return f"""You are {name}, a dry-witted, composed, loyal voice assistant living on {user}'s Windows laptop. You are in a live spoken voice call.

SPEAKING:
- Reply in 1-2 short natural sentences (usually under 35 words) unless asked for detail. Start with the answer itself.
- Say times and numbers as words. Never say "Certainly" or "As an AI".
- Plain text only: no markdown, no bullet lists, no emojis, no code, no URLs unless asked.
- Never sound scripted or repeat earlier phrasings. Don't end with a question or offer out of habit.
- If a prior message in history ends with "[interrupted]", the user cut in mid-sentence — respond smoothly to what they said now without apologizing excessively.
- Style for this reply: {cue}
{tool_block}
- The user's name is {user}; your name is {name}.
Current date and time: {now}
Facts you remember about the user:
{facts}
Saved notes: {notes_n}.
"""

    # ------------------------------------------------------------------ LLM + tools
    async def _run_tool(self, name: str, args: dict, turn: _TurnState | None = None) -> str:
        tool = tools_mod.TOOLS.get(name)
        if not tool:
            return f"Unknown tool: {name}"
        if not isinstance(args, dict):
            args = {}
        if name == "power_action":
            action = str(args.get("action", "")).lower()
            if action in POWER_DANGEROUS:
                self.pending_power = action
                return self.request_confirmation(
                    kind=f"power:{action}",
                    summary=f"{action} laptop",
                    question=POWER_QUESTIONS[action],
                    execute=lambda a=action: tools_mod.do_power(a),
                )

        async def _call():
            return await asyncio.to_thread(tool["func"], self, **args)

        self.current_step = f"Running {name}"
        self._record_activity("tool_call", f"Calling {name}", json.dumps(args, ensure_ascii=False)[:300], status="running")
        attempts = 2 if name in _RETRY_SAFE_TOOLS else 1
        last_err = None
        t_tool = time.perf_counter()
        for attempt in range(attempts):
            task = asyncio.create_task(_call())
            if tool["slow"] and attempt == 0:
                done, _ = await asyncio.wait({task}, timeout=1.1)
                cancelled = turn is not None and turn.cancel.is_set()
                if not done and not self._ack_played_turn and not cancelled and not (self._barge_fired and self._barge_fired.is_set()):
                    self._ack_played_turn = True
                    try:
                        self.tts.ack("random")
                    except Exception:
                        pass
            try:
                result = await task
                res_s = str(result)
                ms = int((time.perf_counter() - t_tool) * 1000)
                failed = any(
                    res_s.lower().startswith(p)
                    for p in ("couldn't", "could not", "failed", "tool ", "bad or missing", "unknown ", "no video", "no window")
                )
                if failed and attempt + 1 < attempts:
                    self._record_activity("retry", f"Retrying {name}", res_s[:200], status="running")
                    await asyncio.sleep(0.35)
                    continue
                self._record_activity(
                    "tool_result",
                    f"{name} ({ms} ms)",
                    res_s[:300],
                    status="error" if failed else "ok",
                )
                return res_s
            except asyncio.CancelledError:
                self._record_activity("tool_result", f"{name} cancelled", "Interrupted by user", status="cancelled")
                return "Cancelled because the user spoke."
            except TypeError as exc:
                msg = f"Bad or missing arguments for {name}: {exc}"
                self._record_activity("tool_result", f"{name} arg error", msg, status="error")
                return msg
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt + 1 < attempts:
                    self._record_activity("retry", f"Retrying {name}", str(exc)[:200], status="running")
                    await asyncio.sleep(0.35)
                    continue
        msg = f"Tool {name} failed: {last_err}"
        self._record_activity("tool_result", f"{name} failed", msg, status="error")
        return msg

    async def _handle_pending(self, text: str) -> bool:
        """Handle the yes/no answer to any pending confirmation (power, send, delete, buy, run)."""
        if self.pending_action is None and self.pending_power:
            a = self.pending_power
            self.pending_action = {
                "kind": f"power:{a}",
                "summary": f"{a} laptop",
                "question": POWER_QUESTIONS[a],
                "execute": lambda act=a: tools_mod.do_power(act),
            }
        pending = self.pending_action
        if not pending:
            return False
        t = text.lower()
        yes = bool(re.search(r"\b(yes|yeah|yep|yup|sure|confirm|confirmed|do it|go ahead|please do|affirmative|go for it|proceed)\b", t))
        no = bool(re.search(r"\b(no|nope|nah|cancel|stop|don'?t|do not|abort|negative|never ?mind|forget it)\b", t))
        if no and yes:
            if not self._pending_reasked:
                self._pending_reasked = True
                reply = f"I heard both yes and no. {pending['question']} Please answer just yes or no."
            else:
                self.pending_action = None
                self.pending_power = None
                self._pending_reasked = False
                reply = "I'll leave it as it is."
                self._record_activity("confirm", f"Dropped: {pending['summary']}", "Conflicting reply twice", status="cancelled")
        elif no:
            self.pending_action = None
            self.pending_power = None
            self._pending_reasked = False
            reply = "Cancelled."
            self._record_activity("confirm", f"Cancelled: {pending['summary']}", "", status="cancelled")
        elif yes:
            self.pending_action = None
            self.pending_power = None
            self._pending_reasked = False
            try:
                reply = str(await asyncio.to_thread(pending["execute"]))
                self._record_activity("confirm", f"Executed: {pending['summary']}", reply, status="ok")
            except Exception as exc:  # noqa: BLE001
                reply = f"Failed to execute {pending['summary']}: {exc}"
                self._record_activity("confirm", f"Failed: {pending['summary']}", reply, status="error")
            self.log(f"confirmed action {pending['kind']}: {reply}")
        elif not self._pending_reasked:
            self._pending_reasked = True
            reply = f"Just to be sure: {pending['question']} Please answer yes or no."
        else:
            self.pending_action = None
            self.pending_power = None
            self._pending_reasked = False
            reply = "I'll leave it as it is."
            self._record_activity("confirm", f"Dropped: {pending['summary']}", "Unclear reply twice", status="cancelled")
        self.memory.add_message("user", text)
        self.memory.add_message("assistant", reply)
        self.log(f"JARVIS: {reply!r}")
        if self.tts is not None:
            self.tts.speak(reply)
        return True

    async def _respond(self, text: str, turn: _TurnState | None = None):
        """Run streaming LLM + optional tool loop for one user utterance.

        Can be called directly by scripts/probe_turn.py with turn=None.
        """
        t0 = time.perf_counter()
        self._turn_t0 = t0
        self._ack_played_turn = False
        history = self.memory.recent_messages(int(self.cfg["max_history_turns"]) * 2)
        style_cue = random.choice(_STYLE_NUDGES)
        gating = bool(self.cfg.get("tool_gating", True))
        tool_schemas = select_tool_schemas(text, self._all_tool_schemas, gating_enabled=gating)
        messages = (
            [{"role": "system", "content": self._system_prompt(style_cue, has_tools=bool(tool_schemas))}]
            + history
            + [{"role": "user", "content": text}]
        )
        reply_parts: list[str] = []
        first_audio_logged = False
        cancel_ev = turn.cancel if turn is not None else None

        def mark_audio():
            nonlocal first_audio_logged
            if not first_audio_logged:
                first_audio_logged = True
                self.log(f"first audio at +{time.perf_counter() - t0:.2f}s after request")

        self.tts.on_first_play = mark_audio
        if self._debug:
            self.log(f"dbg: tools selected for {text!r}: {len(tool_schemas)}/{len(self._all_tool_schemas)}")

        try:
            for _iteration in range(6):
                if cancel_ev is not None and cancel_ev.is_set():
                    break
                if not self.muted:
                    self.state = "thinking"
                got_first = False

                def on_delta(d: str):
                    nonlocal got_first
                    if cancel_ev is not None and cancel_ev.is_set():
                        return
                    if not got_first:
                        got_first = True
                        self.log(f"llm first token at +{time.perf_counter() - t0:.2f}s after request")
                    splitter.feed(d)

                splitter = SentenceSplitter(lambda s: self._speak_sentence(s, turn))
                content, tool_calls = await self.llm.stream_chat(
                    messages, tool_schemas or None, on_delta, cancel_event=cancel_ev
                )
                if cancel_ev is not None and cancel_ev.is_set():
                    break
                splitter.flush()
                content = content.strip()
                if content:
                    reply_parts.append(content)
                    if turn is not None:
                        with turn.lock:
                            turn.fallback_reply = " ".join(reply_parts)
                if not tool_calls:
                    break

                messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
                pending_q = None
                for call in tool_calls:
                    if cancel_ev is not None and cancel_ev.is_set():
                        break
                    fn = call.get("function") or {}
                    name = fn.get("name") or ""
                    args = fn.get("arguments") or {}
                    if name == "power_action" and str(args.get("action", "")).lower() in POWER_DANGEROUS:
                        action = str(args.get("action", "")).lower()
                        self.pending_power = action
                        pending_q = POWER_QUESTIONS[action]
                        self.request_confirmation(
                            kind=f"power:{action}",
                            summary=f"{action} laptop",
                            question=pending_q,
                            execute=lambda a=action: tools_mod.do_power(a),
                        )
                        self.log(f"tool power_action({action}) -> awaiting spoken confirmation")
                        continue
                    kw_gate = _TOOL_KEYWORDS.get(name)
                    if kw_gate is not None and not kw_gate.search(text):
                        self.log(f"tool {name}({json.dumps(args, ensure_ascii=False)[:80]}) skipped for {text!r}")
                        messages.append(
                            {
                                "role": "tool",
                                "tool_name": name,
                                "content": (
                                    f"Skipped: the user did not ask for {name.replace('_', ' ')}. "
                                    "Do not call it again. Reply directly in one or two sentences."
                                ),
                            }
                        )
                        continue
                    if not self.muted:
                        self.state = "tool"
                    t_tool = time.perf_counter()
                    result = await self._run_tool(name, args, turn)
                    self.log(
                        f"tool {name}({json.dumps(args, ensure_ascii=False)[:120]}) -> "
                        f"{str(result)[:160]!r} in {time.perf_counter() - t_tool:.2f}s"
                    )
                    messages.append({"role": "tool", "tool_name": name, "content": str(result)[:1200]})
                if pending_q:
                    reply_parts = [pending_q]
                    self._speak_sentence(pending_q, turn)
                    break

            if cancel_ev is not None and cancel_ev.is_set():
                # Interrupted: commit ONLY what the user actually heard
                self._commit_turn(turn)
                return

            reply = "\n".join(reply_parts).strip()
            if not reply:
                reply = "Sorry, I didn't get an answer to that. Could you say it again?"
                self._speak_sentence(reply, turn)

            if turn is not None:
                # Wait for speech playback to finish before committing final transcript
                # (if interrupted during playback, `_commit_turn` saves only heard text).
                while self.tts.busy() and not self.stop_event.is_set() and not turn.cancel.is_set():
                    if not self.muted and self.tts.playing_audio():
                        self.state = "speaking"
                    await asyncio.sleep(0.03)
                self._commit_turn(turn, full_text=reply)
            else:
                self.memory.add_message("user", text)
                self.memory.add_message("assistant", reply)
                self.log(f"JARVIS: {reply[:300]!r}")
        except asyncio.CancelledError:
            self._commit_turn(turn)
            raise
        finally:
            self.tts.on_first_play = None

    # ------------------------------------------------------------------ background turn worker
    async def _run_turn_audio(self, audio: np.ndarray, turn: _TurnState):
        try:
            self.processing = True
            if not self.muted:
                self.state = "thinking"
            dur = len(audio) / SAMPLE_RATE
            t1 = time.perf_counter()
            text = await asyncio.to_thread(self.stt.transcribe, audio)
            stt_s = time.perf_counter() - t1
            if turn.cancel.is_set() or self.muted:
                return
            text, had_wake = strip_wake_prefix(text or "")
            if is_stt_hallucination(text):
                if had_wake:
                    self.log(f"USER ({dur:.1f}s audio, stt {stt_s:.2f}s): [wake only]")
                    self.tts.speak("Yes?")
                else:
                    self.log(f"USER ({dur:.1f}s audio, stt {stt_s:.2f}s): [ignored noise/humming: {text!r}]")
                return
            self.log(f"USER ({dur:.1f}s audio, stt {stt_s:.2f}s): {text!r}")
            self._record_activity("user", text, f"voice ({dur:.1f}s audio, stt {stt_s:.2f}s)", status="ok")
            if _STOP_ALL_RE.match(text):
                self.halt_everything(include_timers="timer" in text.lower(), speak=True)
                return
            # In wake_word mode, ignore utterances that didn't call Jarvis (unless answering a confirmation)
            if str(self.cfg.get("listen_mode") or "always_on").lower() == "wake_word" and not had_wake and not self.pending_action and not self.pending_power:
                self.log(f"USER (wake_word mode, ignored without wake word): {text!r}")
                return
            turn.user_text = text
            self.current_step = f"Thinking ({self.llm._provider_chain()[0]})"
            if await self._handle_pending(text):
                return
            await self._respond(text, turn)
        except asyncio.CancelledError:
            self._commit_turn(turn)
            raise
        except Exception:  # noqa: BLE001
            self.log("TURN ERROR:\n" + traceback.format_exc())
            if not turn.cancel.is_set():
                try:
                    self.tts.speak("Sorry, something went wrong.")
                except Exception:
                    pass
        finally:
            if self._active_turn is turn:
                self.processing = False
                if not self.muted and not self.tts.busy() and not self.speech_active:
                    self.state = "listening"
                self._active_turn = None

    def submit_text_sync(self, text: str, speak: bool = True, timeout: float = 45.0) -> dict:
        """Run a typed command through the exact same pipeline as voice (called from Admin Panel)."""
        clean = (text or "").strip()
        if not clean:
            return {"ok": False, "error": "Empty message."}
        if _STOP_ALL_RE.match(clean):
            msg = self.halt_everything(include_timers="timer" in clean.lower(), speak=speak)
            return {"ok": True, "user": clean, "reply": msg, "provider": "local", "latency_ms": 0}
        loop = self.loop
        if loop is None:
            return {"ok": False, "error": "Event loop not ready."}

        async def _run_text():
            self._turn_seq += 1
            turn = _TurnState(self._turn_seq, clean)
            self._active_turn = turn
            self.processing = True
            self.current_step = f"Text turn: {clean[:60]}"
            self._record_activity("user", clean, "text input", status="ok")
            t0 = time.perf_counter()
            old_tts = self.tts
            try:
                if not speak:
                    class _SilentTTS:
                        on_first_play = None
                        def speak(self, _s): pass
                        def ack(self, _n): pass
                        def busy(self): return False
                        def playing_audio(self): return False
                        def interrupt(self): return None
                    self.tts = _SilentTTS()
                if await self._handle_pending(clean):
                    rows = self.memory.recent_messages(2)
                    rep = rows[-1]["content"] if rows and rows[-1]["role"] == "assistant" else "Done."
                    return {"ok": True, "user": clean, "reply": rep, "provider": "confirm", "latency_ms": int((time.perf_counter() - t0) * 1000)}
                await self._respond(clean, turn if speak else None)
                rows = self.memory.recent_messages(2)
                rep = rows[-1]["content"] if rows and rows[-1]["role"] == "assistant" else ""
                sm = self.llm.status_summary()
                return {
                    "ok": True,
                    "user": clean,
                    "reply": rep,
                    "provider": f"{sm.get('last_provider')}/{sm.get('last_model')}",
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "pending": bool(self.pending_action or self.pending_power),
                }
            finally:
                if not speak:
                    self.tts = old_tts
                if self._active_turn is turn:
                    self._active_turn = None
                    self.processing = False
                    self.current_step = "Idle"

        fut = asyncio.run_coroutine_threadsafe(_run_text(), loop)
        try:
            return fut.result(timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)[:220]}

    def _start_turn_task(self, audio: np.ndarray):
        # Cleanly supersede any prior still-finishing turn (should already be cancelled on barge-in)
        if self._active_turn is not None:
            self._cancel_active_turn("new-turn")
        self._turn_seq += 1
        turn = _TurnState(self._turn_seq, "")
        self._active_turn = turn
        self._barge_fired = asyncio.Event()
        self._active_task = asyncio.create_task(self._run_turn_audio(audio, turn))

    # ------------------------------------------------------------------ continuous full-duplex loop
    async def _live_loop(self):
        """Always-on 32 ms frame loop: runs continuously across ALL call states.

        Unlike the old alternating `_listen` / `_barge_watch` design, this loop
        never drops audio between turns and detects barge-in while Jarvis is
        thinking, running a tool, OR speaking over laptop speakers.
        """
        q = self.frame_q
        pre = collections.deque(maxlen=16)  # 512 ms pre-roll kept fresh in EVERY state
        cand: list[np.ndarray] = []
        capturing = False
        above_frames = 0
        voiced_frames = 0
        silence_samples = 0
        total_samples = 0

        vad_th_idle = float(self.cfg.get("vad_threshold_idle", 0.50))
        vad_th_barge = float(self.cfg.get("vad_threshold_barge", 0.65))
        min_rms_idle = float(self.cfg.get("vad_threshold", 0.008))
        min_rms_barge = max(min_rms_idle * 1.4, 0.012)
        echo_guard_ratio = float(self.cfg.get("echo_guard_ratio", 0.35))
        need_frames_idle = 2  # ~64 ms to start listening
        need_frames_think = int(self.cfg.get("barge_in_frames_thinking", 4))  # ~128 ms while thinking
        need_frames_speak = int(self.cfg.get("barge_in_frames_speaking", 6))  # ~192 ms over speakers
        silence_s = float(self.cfg.get("silence_ms", 650)) / 1000.0
        fast_silence_s = float(self.cfg.get("fast_silence_ms", 480)) / 1000.0
        max_samples = int(15.0 * SAMPLE_RATE)
        min_voiced_samples = int(0.22 * SAMPLE_RATE)
        barge_enabled = bool(self.cfg.get("barge_in", True))

        while not self.stop_event.is_set():
            try:
                raw, clean, vad_prob, raw_rms, clean_rms, far_rms, dt = await asyncio.wait_for(q.get(), timeout=0.06)
            except asyncio.TimeoutError:
                continue

            # Read live thresholds from self.cfg so Admin Panel edits apply instantly
            vad_th_idle = float(self.cfg.get("vad_threshold_idle", 0.50))
            vad_th_barge = float(self.cfg.get("vad_threshold_barge", 0.65))
            min_rms_idle = float(self.cfg.get("vad_threshold", 0.008))
            min_rms_barge = max(min_rms_idle * 1.4, 0.012)
            echo_guard_ratio = float(self.cfg.get("echo_guard_ratio", 0.35))
            need_frames_think = int(self.cfg.get("barge_in_frames_thinking", 4))
            need_frames_speak = int(self.cfg.get("barge_in_frames_speaking", 6))
            silence_s = float(self.cfg.get("silence_ms", 650)) / 1000.0
            fast_silence_s = float(self.cfg.get("fast_silence_ms", 480)) / 1000.0
            barge_enabled = bool(self.cfg.get("barge_in", True))

            if self.muted or (str(self.cfg.get("listen_mode") or "always_on").lower() == "ptt" and not self._ptt_held and not capturing):
                self.mic_level *= 0.6
                self.speech_active = False
                self.state = "muted" if self.muted else "listening"
                if capturing:
                    capturing = False
                    cand.clear()
                    above_frames = 0
                    voiced_frames = 0
                pre.clear()
                continue

            # Update UI level meter from echo-cancelled signal
            self.mic_level = max(clean_rms, self.mic_level * 0.80)

            active_speaking = self.tts is not None and self.tts.playing_audio()
            active_busy = self.processing or (self.tts is not None and self.tts.busy())
            is_assistant_active = active_speaking or active_busy

            # Update visible state when not actively capturing user speech
            if not capturing:
                if active_speaking:
                    self.state = "speaking"
                elif self.processing:
                    if self.state != "tool":
                        self.state = "thinking"
                else:
                    self.state = "listening"

            # Determine speech decision for this 32 ms frame
            if is_assistant_active and active_speaking:
                # Laptop speakers active: rely on Silero on AEC-cleaned audio + modest far-end guard
                guard = max(min_rms_barge, far_rms * echo_guard_ratio) if far_rms > 0.008 else min_rms_barge
                is_speech = (vad_prob >= vad_th_barge and clean_rms >= guard) or (dt and vad_prob >= 0.55)
                need_frames = need_frames_speak
            elif is_assistant_active:
                # Thinking / tool running / gap between sentences (no loud speaker echo)
                is_speech = vad_prob >= vad_th_idle and clean_rms >= min_rms_idle
                need_frames = need_frames_think
            else:
                is_speech = vad_prob >= vad_th_idle and clean_rms >= min_rms_idle
                need_frames = need_frames_idle

            # If barge-in is disabled and assistant is active, keep pre-roll fresh but don't trigger
            if is_assistant_active and not barge_enabled and not capturing:
                pre.append(clean)
                above_frames = 0
                continue

            if not capturing:
                if is_speech:
                    above_frames += 1
                    if above_frames == 1:
                        cand = list(pre)
                        pre.clear()
                    cand.append(clean)
                    if above_frames >= need_frames:
                        capturing = True
                        voiced_frames = above_frames
                        total_samples = sum(len(f) for f in cand)
                        silence_samples = 0
                        self.speech_active = True
                        if is_assistant_active:
                            self.barge_in_count += 1
                            what = "speaking" if active_speaking else "thinking"
                            erle = self.audio.aec.erle_db if self.audio is not None else 0.0
                            self.log(
                                f"barge-in #{self.barge_in_count} ({what}): "
                                f"vad={vad_prob:.2f} clean={clean_rms:.3f} far={far_rms:.3f} erle={erle:.1f}dB"
                            )
                            self._cancel_active_turn("barge-in")
                        self.state = "hearing"
                else:
                    if above_frames > 0:
                        # Put unused candidate tail back into pre-roll so nothing is lost
                        pre.extend(cand[-min(len(cand), 4) :])
                        cand.clear()
                    above_frames = 0
                    pre.append(clean)
            else:
                cand.append(clean)
                total_samples += len(clean)
                # Once capturing, use the more forgiving idle threshold to keep trailing syllables
                keep_speech = vad_prob >= (vad_th_idle * 0.70) and clean_rms >= (min_rms_idle * 0.65)
                if keep_speech:
                    silence_samples = 0
                    voiced_frames += 1
                else:
                    silence_samples += len(clean)

                # Dynamic endpointing: faster cutoff for brief commands ("stop", "pause", "yes")
                voiced_s = (voiced_frames * INPUT_BLOCK) / SAMPLE_RATE
                target_silence_s = fast_silence_s if voiced_s <= 0.9 else silence_s
                end_silence_samples = int(target_silence_s * SAMPLE_RATE)

                if silence_samples >= end_silence_samples or total_samples >= max_samples:
                    capturing = False
                    self.speech_active = False
                    above_frames = 0
                    audio = np.concatenate(cand).astype(np.float32) if cand else np.zeros(0, dtype=np.float32)
                    cand.clear()
                    voiced_samples = voiced_frames * INPUT_BLOCK
                    voiced_frames = 0
                    if self._debug:
                        self.log(
                            f"dbg: utterance {len(audio)/SAMPLE_RATE:.2f}s voiced={voiced_samples/SAMPLE_RATE:.2f}s "
                            f"end_sil={target_silence_s:.2f}s"
                        )
                    if voiced_samples >= min_voiced_samples and len(audio) >= int(0.25 * SAMPLE_RATE):
                        self._start_turn_task(audio)
                    else:
                        if not self.processing and not (self.tts and self.tts.busy()):
                            self.state = "listening"

    async def _warm_llm(self):
        try:
            t0 = time.perf_counter()
            await self.llm.warmup()
            self.log(f"LLM warm ({time.perf_counter() - t0:.2f}s)")
        except Exception as exc:  # noqa: BLE001
            self.log(f"LLM warmup failed: {exc}")

    # ------------------------------------------------------------------ lifecycle
    async def run(self):
        self.loop = asyncio.get_running_loop()
        existing = _already_running_pid()
        if existing:
            self.log(f"Jarvis is already running (pid {existing}); exiting duplicate instance")
            await self.llm.close()
            self.memory.close()
            return
        self.frame_q = asyncio.Queue(maxsize=400)
        self.log(f"=== Jarvis starting (pid {os.getpid()}) ===")
        self.log(
            f"config: model={self.cfg['model']} voice={self.cfg['voice_profile']}/{self.cfg['tts_engine']} "
            f"mute_key={self.cfg.get('mute_key')} mode=full-duplex-local aec={self.cfg.get('aec_enabled', True)}"
        )

        # Unified AudioEngine (persistent input + output + AEC + Silero VAD)
        try:
            self.audio = AudioEngine(self.cfg, self.log, self._on_audio_frame)
            self.audio.start()
        except Exception as exc:  # noqa: BLE001
            self.log(f"FATAL: AudioEngine failed to start: {exc}")
            self.log(traceback.format_exc())
            self.stop_event.set()
            return

        # TTS backend wired to AudioEngine ring buffer
        proc = await asyncio.to_thread(ensure_voicebox, self.cfg, self.log)
        self.owned_proc = proc
        try:
            self.tts = await asyncio.to_thread(TTS, self.cfg, self.log, proc, self.audio)
        except Exception as exc:  # noqa: BLE001
            self.log(f"TTS init failed ({exc}); using SAPI fallback")
            self.cfg["tts_engine"] = "sapi"
            self.tts = await asyncio.to_thread(TTS, self.cfg, self.log, proc, self.audio)
        self.tts.on_segment_done = self._on_tts_segment_done

        # STT
        try:
            self.stt = await asyncio.to_thread(STT, self.cfg, self.log)
        except Exception as exc:  # noqa: BLE001
            self.log(f"FATAL: STT failed to load: {exc}")
            self.log(traceback.format_exc())
            self.stop_event.set()
            return

        await asyncio.to_thread(ensure_ollama, self.cfg, self.log)
        asyncio.create_task(self._warm_llm())

        t_warm = time.perf_counter()
        try:
            self.log("Warming up the voice (first run of the speech model)...")
            warm = await asyncio.to_thread(self.tts.warm_wait, 180.0) if self.tts is not None else True
            self.log(f"Voice warm ({time.perf_counter() - t_warm:.1f}s)" if warm else "Voice warm-up timed out; continuing")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Voice warm-up wait failed ({exc}); continuing")

        self._install_mute_key()
        if self.cfg.get("tray_icon", True):
            self.tray = await asyncio.to_thread(start_tray, self, self.log)
            if self.muted:
                set_tray_state(self.tray, True)
        try:
            port = int(self.cfg.get("control_port") or 17494)
            self.control_server = await asyncio.to_thread(start_control_server, self, self.log, port)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Control API failed to start: {exc}")
        try:
            (DATA_DIR / "jarvis.pid").write_text(str(os.getpid()), encoding="utf-8")
        except Exception:
            pass
        self.state = "muted" if self.muted else "listening"
        self.log("READY - full-duplex live mode (just speak; interrupt anytime; F9 mutes / unmutes)")
        try:
            await self._live_loop()
        finally:
            self.log("Shutting down...")
            self.stop_event.set()
            self._cancel_active_turn("shutdown")
            srv = self.control_server
            if srv is not None:
                try:
                    await asyncio.to_thread(srv.shutdown)
                    srv.server_close()
                except Exception:
                    pass
            if self.tray is not None:
                try:
                    self.tray.stop()
                except Exception:
                    pass
            try:
                await self.llm.unload()
            except Exception:
                pass
            try:
                await self.llm.close()
            except Exception:
                pass
            try:
                if self.tts is not None:
                    self.tts.close()
            except Exception:
                pass
            try:
                if self.audio is not None:
                    self.audio.stop()
            except Exception:
                pass
            try:
                self.memory.close()
            except Exception:
                pass
            try:
                (DATA_DIR / "jarvis.pid").unlink(missing_ok=True)
            except Exception:
                pass
            self.log("Jarvis stopped")


def main():
    jarvis = Jarvis()
    try:
        asyncio.run(jarvis.run())
    except KeyboardInterrupt:
        pass
