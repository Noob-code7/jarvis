"""TTS: Voicebox HTTP backend (Kokoro / Qwen3-TTS / LuxTTS engines), synth->play
pipeline, cached acknowledgements, SAPI fallback, and Voicebox process management."""
from __future__ import annotations

import io
import os
import queue
import random
import subprocess
import threading
import time
from pathlib import Path

import httpx
import numpy as np
import sounddevice as sd
import soundfile as sf

from .config import CACHE_DIR, LOG_DIR

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# --------------------------------------------------------------------------
# Voicebox backend lifecycle
# --------------------------------------------------------------------------
def _health(url: str, timeout: float = 2.0) -> dict | None:
    try:
        r = httpx.get(url + "/health", timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


_open_log_handles = []


def ensure_voicebox(cfg: dict, log) -> subprocess.Popen | None:
    """Make sure a healthy Voicebox backend is reachable. Returns the process if we spawned it."""
    url = cfg["voicebox_url"].rstrip("/")
    h = _health(url)
    if h and h.get("status") == "healthy":
        log(f"Voicebox already running (gpu={h.get('gpu_type') or 'none'})")
        return None
    exe = Path(cfg["voicebox_exe"])
    if not exe.exists():
        log(f"Voicebox exe not found: {exe}")
        return None
    args = [str(exe), "--port", str(cfg["voicebox_port"]), "--data-dir", cfg["voicebox_data_dir"]]
    log(f"Starting Voicebox backend: {exe.name} on port {cfg['voicebox_port']}")
    out = open(LOG_DIR / "voicebox.out.log", "ab")
    err = open(LOG_DIR / "voicebox.err.log", "ab")
    try:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            creationflags=NO_WINDOW,
            close_fds=True,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"Failed to start Voicebox: {exc}")
        return None
    finally:
        # Child process inherits its own OS handles; close parent copies immediately.
        for fh in (out, err):
            try:
                fh.close()
            except Exception:
                pass
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log(f"Voicebox exited early with code {proc.returncode}")
            return None
        h = _health(url, timeout=1.5)
        if h and h.get("status") == "healthy":
            log(f"Voicebox ready (gpu={h.get('gpu_type') or 'none'}) pid={proc.pid}")
            return proc
        time.sleep(1.5)
    log("Voicebox did not become healthy in time")
    try:
        proc.terminate()
    except Exception:
        pass
    return None


def make_tone_wav(tones: list[tuple[float, float]], sr: int = 24000, amp: float = 0.10) -> bytes:
    """Build a small WAV from (frequency_hz, duration_s) tones with short fades."""
    parts = []
    for freq, dur in tones:
        n = int(sr * dur)
        t = np.arange(n, dtype=np.float32) / sr
        wave = np.sin(2 * np.pi * freq * t).astype(np.float32) * amp
        fade = min(int(sr * 0.01), n // 2)
        if fade > 0:
            wave[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
            wave[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        parts.append(wave)
    audio = np.concatenate(parts) if parts else np.zeros(1, dtype=np.float32)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# --------------------------------------------------------------------------
# TTS
# --------------------------------------------------------------------------
CONTROL_CHARS = str.maketrans({"\u2014": ", ", "\u2013": ", ", "\u2026": ". ", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def pad_and_fade(a: np.ndarray, sr: int, lead_ms: float = 80.0, tail_ms: float = 180.0) -> np.ndarray:
    """Add short silence before/after a clip and micro-fades at the edges.

    Windows output streams take tens of milliseconds to open/close and can drop
    the first and last frames; padding absorbs that so speech edges are never
    clipped, and the fades remove the click of an abrupt start/stop.
    """
    if a.ndim > 1:
        a = a.mean(axis=1)
    a = np.asarray(a, dtype=np.float32)
    if len(a) == 0:
        return np.zeros(int(sr * (lead_ms + tail_ms) / 1000.0), dtype=np.float32) + 0.0
    a = a.copy()
    fade_in = min(int(sr * 0.006), len(a) // 2)
    fade_out = min(int(sr * 0.025), len(a) // 2)
    if fade_in > 0:
        a[:fade_in] *= np.linspace(0.0, 1.0, fade_in, endpoint=False, dtype=np.float32)
    if fade_out > 0:
        a[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)
    lead = np.zeros(int(sr * lead_ms / 1000.0), dtype=np.float32)
    tail = np.zeros(int(sr * tail_ms / 1000.0), dtype=np.float32)
    return np.concatenate([lead, a, tail])


def sanitize_for_tts(text: str) -> str:
    s = (
        text.replace("°C", " degrees Celsius")
        .replace("°F", " degrees Fahrenheit")
        .replace("°", " degrees")
        .replace("€", " euros ")
        .replace("£", " pounds ")
        .replace("₹", " rupees ")
    )
    out = []
    for ch in s:
        if ch in "*_#`>|~":
            out.append(" ")
        else:
            out.append(ch)
    s = "".join(out).translate(CONTROL_CHARS)
    s = s.replace("[", "(").replace("]", ")")
    # drop emoji / exotic symbols that TTS shouldn't voice
    s = "".join(ch if ord(ch) < 0x2100 else " " for ch in s)
    return " ".join(s.split()).strip()


ACK_TEXTS = {
    "one_second": "One second.",
    "on_it": "On it.",
    "hang_on": "Hang on a moment.",
    "let_me_check": "Let me check.",
    "done": "Done.",
}
# Fillers played only when a slow tool really takes a while (>1.1 s); rotated so
# Jarvis doesn't say "One second." every single time.
THINK_ACKS = ("one_second", "on_it", "hang_on", "let_me_check")


class TTS:
    def __init__(self, cfg: dict, log, owned_proc: subprocess.Popen | None = None, audio_engine=None):
        self.cfg = cfg
        self.log = log
        self.base = cfg["voicebox_url"].rstrip("/")
        self.engine = cfg["tts_engine"]
        self.model_size = cfg.get("tts_model_size") or None
        self.profile_name = cfg["voice_profile"]
        self.profile_id: str | None = None
        self.owned_proc = owned_proc
        self.audio_engine = audio_engine

        self._synth_q: queue.Queue = queue.Queue()
        self._audio_q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._pending = 0
        self._idle = threading.Event()
        self._idle.set()
        self._closing = False
        self._acks: dict[str, bytes] = {}
        self._last_ack: str | None = None
        self.on_first_play = None  # optional callback, cleared after first playback
        self.on_segment_done = None  # optional callback(gen, text, completed, ratio)
        self._fallback_sapi = False
        self._gen = 0  # bumped by interrupt(): queued/playing audio from an older gen is dropped
        self._playing = False  # True only while sound is actually playing through the speakers
        self._warm_done = threading.Event()  # set when the voice model is warm and can speak fast

        self._resolve_profile()
        self._load_acks()
        self._synth_thread = threading.Thread(target=self._synth_loop, name="tts-synth", daemon=True)
        self._play_thread = threading.Thread(target=self._play_loop, name="tts-play", daemon=True)
        self._synth_thread.start()
        self._play_thread.start()

        threading.Thread(target=self._warmup, name="tts-warmup", daemon=True).start()

    # ---------- setup ----------
    def _resolve_profile(self):
        for attempt in range(3):
            try:
                r = httpx.get(self.base + "/profiles", timeout=8)
                r.raise_for_status()
                profiles = r.json()
                for p in profiles:
                    if p.get("name", "").lower() == self.profile_name.lower() or p.get("id") == self.profile_name:
                        self.profile_id = p["id"]
                        self.log(f"TTS voice: {p['name']} ({p.get('voice_type')}) engine={self.engine}")
                        return
                names = ", ".join(p.get("name", "?") for p in profiles)
                raise RuntimeError(f"Voice profile {self.profile_name!r} not found. Available: {names}")
            except Exception as exc:  # noqa: BLE001
                if attempt == 2:
                    self.log(f"TTS profile lookup failed: {exc}; using SAPI fallback")
                    self._fallback_sapi = True
                    return
                time.sleep(1.0)

    def _load_acks(self):
        for name in ACK_TEXTS:
            p = CACHE_DIR / f"ack_{name}.wav"
            if p.exists() and p.stat().st_size > 1000:
                self._acks[name] = p.read_bytes()
        if self._acks:
            self.log(f"Loaded cached acks: {', '.join(sorted(self._acks))}")

    def _warmup(self):
        """Warm the TTS model and pre-generate acknowledgement clips."""
        try:
            if self._fallback_sapi:
                return
            try:
                t0 = time.perf_counter()
                self._synth("Systems online.")
                self.log(f"TTS warmup done in {time.perf_counter() - t0:.2f}s")
            except Exception as exc:  # noqa: BLE001
                self.log(f"TTS warmup failed ({exc}); will try SAPI fallback when needed")
            for name, text in ACK_TEXTS.items():
                if name in self._acks:
                    continue
                try:
                    wav = self._synth(text)
                    (CACHE_DIR / f"ack_{name}.wav").write_bytes(wav)
                    self._acks[name] = wav
                    self.log(f"Generated cached ack: {name}")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"Ack cache {name} failed: {exc}")
                    break
        finally:
            self._warm_done.set()

    def warm_wait(self, timeout: float | None = None) -> bool:
        """Block until the first (slow) synthesis has finished; True when warm."""
        return self._warm_done.wait(timeout)

    # ---------- synthesis ----------
    def _synth(self, text: str) -> bytes:
        if self._fallback_sapi:
            return self._sapi_synth(text)
        payload = {
            "profile_id": self.profile_id,
            "text": text,
            "engine": self.engine,
            "require_downloaded": True,
            "normalize": True,
        }
        if self.model_size:
            payload["model_size"] = self.model_size
        try:
            r = httpx.post(self.base + "/generate/stream", json=payload, timeout=httpx.Timeout(connect=3.0, read=120.0, write=10.0, pool=5.0))
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            if len(r.content) < 100:
                raise RuntimeError("empty audio")
            return r.content
        except Exception as exc:  # noqa: BLE001
            self.log(f"Voicebox synth failed ({exc}); using SAPI for this line")
            return self._sapi_synth(text)

    def _sapi_synth(self, text: str) -> bytes:
        tmp = CACHE_DIR / f"sapi_{os.getpid()}_{int(time.time() * 1000)}.wav"
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 1; "
            f"$s.SetOutputToWaveFile('{tmp}'); "
            "$t = [Console]::In.ReadToEnd(); "
            "$s.Speak($t); $s.Dispose()"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                input=text,
                text=True,
                capture_output=True,
                timeout=40,
                creationflags=NO_WINDOW,
            )
            data = tmp.read_bytes()
            return data
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    # ---------- pipeline threads ----------
    def _synth_loop(self):
        while True:
            job = self._synth_q.get()
            if job is None:
                self._audio_q.put(None)
                return
            gen, text = job
            with self._lock:
                if gen != self._gen:
                    continue  # interrupted before synthesis started
            try:
                clean = sanitize_for_tts(text)
                if not clean:
                    self._finish_one(gen)
                    continue
                t0 = time.perf_counter()
                wav = self._synth(clean)
                dur = 0.0
                try:
                    a, sr = sf.read(io.BytesIO(wav), dtype="float32")
                    dur = len(a) / sr
                except Exception:
                    pass
                self.log(f"tts synth {time.perf_counter() - t0:.2f}s ({dur:.1f}s audio): {clean[:60]!r}")
                with self._lock:
                    if gen != self._gen:
                        continue  # interrupted while synthesizing: throw the clip away
                if self.audio_engine is not None:
                    self._audio_q.put((gen, wav, 10.0, 40.0, text))
                else:
                    self._audio_q.put((gen, wav, 80.0, 180.0, text))
            except Exception as exc:  # noqa: BLE001
                self.log(f"TTS synth error: {exc}")
                self._finish_one(gen)

    def _fire_first_play(self):
        cb = self.on_first_play
        if cb is not None:
            self.on_first_play = None
            try:
                cb()
            except Exception:
                pass

    def _on_engine_done(self, gen: int, text: str, completed: bool, ratio: float):
        cb = self.on_segment_done
        if cb is not None and text:
            try:
                cb(gen, text, completed, ratio)
            except Exception:
                pass
        self._finish_one(gen)

    def _play_loop(self):
        while True:
            item = self._audio_q.get()
            if item is None:
                return
            if len(item) == 5:
                gen, wav, lead_ms, tail_ms, text = item
            else:
                gen, wav, lead_ms, tail_ms = item
                text = ""
            with self._lock:
                if gen != self._gen:
                    continue  # interrupted before playback started
            # Fast gapless path via persistent OutputStream ring buffer + AEC reference
            if self.audio_engine is not None:
                ok = self.audio_engine.enqueue_wav(
                    wav,
                    gen=gen,
                    text=text,
                    on_start=self._fire_first_play,
                    on_done=self._on_engine_done,
                    lead_ms=lead_ms,
                    tail_ms=tail_ms,
                )
                if not ok:
                    self._finish_one(gen)
                continue
            # Legacy fallback (used by standalone probe scripts without AudioEngine)
            with self._lock:
                if gen != self._gen:
                    continue
                self._playing = True
            try:
                a, sr = sf.read(io.BytesIO(wav), dtype="float32")
                a = pad_and_fade(a, sr, lead_ms, tail_ms)
                self._fire_first_play()
                sd.play(a, sr)
                with self._lock:
                    if gen != self._gen:
                        try:
                            sd.stop()
                        except Exception:
                            pass
                        continue
                sd.wait()
                time.sleep(0.06)  # let the final device buffer flush before the stream closes
            except Exception as exc:  # noqa: BLE001
                self.log(f"TTS playback error: {exc}")
            finally:
                with self._lock:
                    self._playing = False
                cb = self.on_segment_done
                if cb is not None and text:
                    try:
                        cb(gen, text, gen == self._gen, 1.0 if gen == self._gen else 0.0)
                    except Exception:
                        pass
                self._finish_one(gen)

    def _finish_one(self, gen=None):
        with self._lock:
            if gen is not None and gen != self._gen:
                return  # its turn was cancelled; pending was already reset
            self._pending = max(0, self._pending - 1)
            if self._pending == 0:
                self._idle.set()

    def _enqueue(self, item):
        with self._lock:
            self._pending += 1
            self._idle.clear()
            gen = self._gen
        self._synth_q.put((gen, item))

    # ---------- public API ----------
    def speak(self, text: str):
        if not text or not text.strip():
            return
        self._enqueue(text)

    def play_bytes(self, wav: bytes, lead_ms: float = 0.0, tail_ms: float = 60.0):
        with self._lock:
            self._pending += 1
            self._idle.clear()
            gen = self._gen
        self._audio_q.put((gen, wav, lead_ms, tail_ms, ""))

    def playing_audio(self) -> bool:
        """True while a clip is actually coming out of the speakers (not just queued)."""
        if self.audio_engine is not None:
            return self.audio_engine.playing_audio()
        return bool(self._playing)

    def interrupt(self) -> tuple[str, float] | None:
        """Stop speaking right now and drop everything still queued (barge-in).

        Safe to call from any thread. Returns (text, ratio_played) for the
        actively interrupted segment when using AudioEngine.
        """
        with self._lock:
            self._gen += 1
            new_gen = self._gen
            self._pending = 0
            self._idle.set()
            was_playing = self._playing
        for q in (self._synth_q, self._audio_q):
            while True:
                try:
                    it = q.get_nowait()
                except queue.Empty:
                    break
                if it is None:  # keep a pending close() signal alive
                    q.put(None)
        if self.audio_engine is not None:
            fade_ms = float(self.cfg.get("interrupt_fade_ms", 25.0))
            return self.audio_engine.interrupt(new_gen=new_gen, fade_ms=fade_ms)
        elif was_playing:
            try:
                sd.stop()
            except Exception:
                pass
        return None

    def ack(self, name: str):
        if name in ("random", "think", "think_ack", ""):
            choices = [n for n in THINK_ACKS if n != self._last_ack and n in self._acks] or [n for n in THINK_ACKS if n in self._acks]
            if not choices:
                return
            name = random.choice(choices)
        data = self._acks.get(name)
        if data:
            self._last_ack = name
            lead, tail = (10.0, 35.0) if self.audio_engine is not None else (80.0, 180.0)
            self.play_bytes(data, lead_ms=lead, tail_ms=tail)

    def busy(self) -> bool:
        if self.audio_engine is not None:
            return (not self._idle.is_set()) or self.audio_engine.busy()
        return not self._idle.is_set()

    def wait_idle(self, timeout: float | None = None) -> bool:
        if self.audio_engine is not None:
            t0 = time.monotonic()
            if not self._idle.wait(timeout):
                return False
            rem = None if timeout is None else max(0.0, timeout - (time.monotonic() - t0))
            return self.audio_engine.wait_idle(rem)
        return self._idle.wait(timeout)

    def close(self):
        self._closing = True
        try:
            self._synth_q.put(None)
        except Exception:
            pass
        self._synth_thread.join(timeout=2)
        self._play_thread.join(timeout=2)
        if self.owned_proc is not None:
            try:
                self.owned_proc.terminate()
                self.owned_proc.wait(timeout=5)
            except Exception:
                try:
                    self.owned_proc.kill()
                except Exception:
                    pass
