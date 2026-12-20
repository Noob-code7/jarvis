"""Full-duplex local audio engine for Jarvis:
- Single persistent 16 kHz input stream (32 ms frames = 512 samples)
- Single persistent 24 kHz output stream with lock-free-style ring buffer,
  gapless playback, exact per-segment completion callbacks, and smooth
  25 ms fade-out interruption (zero clicks / pops)
- Playback reference buffer resampled 24 kHz -> 16 kHz for real-time AEC
- Partitioned-Block Frequency-Domain NLMS Acoustic Echo Canceller (PBFDAF)
  with bulk-delay estimation & double-talk detection (tuned for laptop speakers)
- Bundled Silero VAD v6 (ONNX Runtime CPU) for accurate speech detection
"""
from __future__ import annotations

import collections
import io
import math
import pathlib
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd
import soundfile as sf
from scipy import signal

INPUT_SR = 16000
OUTPUT_SR = 24000
INPUT_BLOCK = 512  # 32 ms @ 16 kHz (matches Silero VAD v6 natively)
OUTPUT_BLOCK = 768  # 32 ms @ 24 kHz


def _rms(x: np.ndarray) -> float:
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float32))) + 1e-12)


# ---------------------------------------------------------------------------
# Silero VAD v6 (reuses the ONNX model already shipped with faster-whisper)
# ---------------------------------------------------------------------------
class SileroVAD:
    """Streaming neural voice-activity detector on 512-sample 16 kHz float32 frames."""

    def __init__(self, log: Callable[[str], None] | None = None):
        self._log = log or (lambda _m: None)
        self._session = None
        self._mode = "none"
        self._h = None
        self._c = None
        self._ctx = np.zeros(64, dtype=np.float32)
        self._sr = np.array(INPUT_SR, dtype=np.int64)
        self._load()

    @property
    def available(self) -> bool:
        return self._session is not None

    def _load(self):
        import onnxruntime as ort

        candidates: list[tuple[str, pathlib.Path]] = []
        try:
            import faster_whisper

            candidates.append(
                ("v6", pathlib.Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx")
            )
        except Exception:
            pass
        try:
            import openwakeword

            candidates.append(
                ("v4", pathlib.Path(openwakeword.__file__).parent / "resources" / "models" / "silero_vad.onnx")
            )
        except Exception:
            pass

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        for mode, path in candidates:
            if not path.exists():
                continue
            try:
                sess = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
                self._session = sess
                self._mode = mode
                self.reset()
                self._log(f"VAD ready: Silero {mode} ({path.name})")
                return
            except Exception as exc:  # noqa: BLE001
                self._log(f"VAD load failed for {path.name}: {exc}")
        self._log("VAD unavailable; falling back to energy gate")

    def reset(self):
        self._ctx = np.zeros(64, dtype=np.float32)
        if self._mode == "v6":
            self._h = np.zeros((1, 1, 128), dtype=np.float32)
            self._c = np.zeros((1, 1, 128), dtype=np.float32)
        elif self._mode == "v4":
            self._h = np.zeros((2, 1, 64), dtype=np.float32)
            self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def process(self, frame_512: np.ndarray) -> float:
        if self._session is None:
            return 0.0
        x = np.asarray(frame_512, dtype=np.float32)
        if x.size != INPUT_BLOCK:
            if x.size < INPUT_BLOCK:
                x = np.pad(x, (0, INPUT_BLOCK - x.size))
            else:
                x = x[:INPUT_BLOCK]
        x = np.clip(x, -1.0, 1.0)
        try:
            if self._mode == "v6":
                inp = np.concatenate([self._ctx, x]).reshape(1, 576).astype(np.float32)
                self._ctx = x[-64:].copy()
                probs, hn, cn = self._session.run(
                    None, {"input": inp, "h": self._h, "c": self._c}
                )
                self._h, self._c = hn, cn
                return float(np.ravel(probs)[0])
            else:
                inp = x.reshape(1, INPUT_BLOCK).astype(np.float32)
                out, hn, cn = self._session.run(
                    None, {"input": inp, "sr": self._sr, "h": self._h, "c": self._c}
                )
                self._h, self._c = hn, cn
                return float(np.ravel(out)[0])
        except Exception:
            return 0.0


# ---------------------------------------------------------------------------
# Acoustic Echo Canceller (PBFDAF / Multi-Delay Block NLMS)
# Designed for laptop speakers + built-in mic array (Windows Realtek/AMD).
# ---------------------------------------------------------------------------
class AcousticEchoCanceller:
    """Partitioned-block frequency-domain NLMS echo canceller (16 kHz, 512-sample blocks).

    Uses an overlap-save FFT (N=1024, hop=512 = 32 ms) with `n_parts` partitions
    (default 8 -> 256 ms impulse-response tail) plus a light bulk-delay tracker
    (0..288 ms) and double-talk protection (freezes weight updates when the user
    speaks over the speakers so near-end speech never corrupts the echo filter).
    """

    def __init__(self, block_size: int = INPUT_BLOCK, filter_ms: int = 256, max_delay_ms: int = 288):
        self.B = int(block_size)
        self.N = self.B * 2  # FFT size (1024)
        self.F = self.N // 2 + 1  # rfft bins (513)
        self.n_parts = max(2, min(16, int(math.ceil((filter_ms / 1000.0 * INPUT_SR) / self.B))))
        self.max_delay_blocks = max(1, int(math.ceil((max_delay_ms / 1000.0 * INPUT_SR) / self.B)))

        self._W = np.zeros((self.n_parts, self.F), dtype=np.complex64)
        self._X_buf = np.zeros((self.n_parts, self.F), dtype=np.complex64)
        self._ref_prev = np.zeros(self.B, dtype=np.float32)
        self._power = np.full(self.F, 1e-4, dtype=np.float32)

        # Ring of recent far-end blocks for bulk-delay alignment
        self._ref_ring_len = self.max_delay_blocks + 6
        self._ref_ring: collections.deque[np.ndarray] = collections.deque(
            [np.zeros(self.B, dtype=np.float32) for _ in range(self._ref_ring_len)],
            maxlen=self._ref_ring_len,
        )
        self._delay_blocks = 0  # estimated integer-block bulk delay
        self._delay_checked = False
        self._delay_frames_active = 0
        self._corr_ref: list[np.ndarray] = []
        self._corr_mic: list[np.ndarray] = []
        self._erle_db = 0.0
        self._adapt_enabled = True
        self._dt_hold = 0  # double-talk freeze hangover frames

    @property
    def erle_db(self) -> float:
        return self._erle_db

    @property
    def delay_blocks(self) -> int:
        return self._delay_blocks

    def reset(self):
        self._W.fill(0)
        self._X_buf.fill(0)
        self._ref_prev.fill(0)
        self._power.fill(1e-4)
        self._erle_db = 0.0
        self._dt_hold = 0
        self._corr_ref.clear()
        self._corr_mic.clear()
        self._delay_frames_active = 0
        self._delay_checked = False

    def _estimate_delay(self):
        if len(self._corr_ref) < 6 or len(self._corr_mic) < 6:
            return
        ref = np.concatenate(self._corr_ref)
        mic = np.concatenate(self._corr_mic)
        # Downsample by 4 for cheap envelope/waveform correlation
        r4 = ref[::4] - np.mean(ref[::4])
        m4 = mic[::4] - np.mean(mic[::4])
        r_norm = float(np.linalg.norm(r4))
        m_norm = float(np.linalg.norm(m4))
        if r_norm < 1e-3 or m_norm < 1e-3:
            return
        max_lag = min(len(r4) - 1, (self.max_delay_blocks * self.B) // 4)
        # FFT cross-correlation of mic vs ref (lag >= 0 means mic lags ref)
        n_fft = 1 << int(math.ceil(math.log2(len(r4) + len(m4))))
        R = np.fft.rfft(r4, n=n_fft)
        M = np.fft.rfft(m4, n=n_fft)
        cc = np.fft.irfft(M * np.conj(R), n=n_fft)[:max_lag]
        best_lag4 = int(np.argmax(np.abs(cc)))
        peak = float(np.abs(cc[best_lag4])) / (r_norm * m_norm + 1e-12)
        if peak >= 0.10:
            # Leave ~1 block of causal margin inside the adaptive filter tail
            est_blocks = max(0, (best_lag4 * 4) // self.B - 1)
            est_blocks = min(est_blocks, self.max_delay_blocks)
            if est_blocks != self._delay_blocks:
                self._delay_blocks = est_blocks
                self._W.fill(0)
                self._X_buf.fill(0)
        self._delay_checked = True
        self._corr_ref.clear()
        self._corr_mic.clear()

    def process(self, mic_block: np.ndarray, ref_block: np.ndarray) -> tuple[np.ndarray, bool]:
        """Cancel far-end `ref_block` echo from `mic_block`.

        Returns (cleaned_mic_512_f32, double_talk_detected).
        """
        mic = np.asarray(mic_block, dtype=np.float32)
        ref = np.asarray(ref_block, dtype=np.float32)
        if mic.size != self.B:
            mic = np.pad(mic, (0, max(0, self.B - mic.size)))[: self.B]
        if ref.size != self.B:
            ref = np.pad(ref, (0, max(0, self.B - ref.size)))[: self.B]

        self._ref_ring.append(ref.copy())
        ref_rms = _rms(ref)
        mic_rms = _rms(mic)

        # Accumulate short window on active playback to estimate bulk OS/acoustic delay
        if not self._delay_checked:
            if ref_rms > 0.008:
                self._delay_frames_active += 1
                self._corr_ref.append(ref.copy())
                self._corr_mic.append(mic.copy())
                if self._delay_frames_active >= 10:
                    self._estimate_delay()
            elif self._delay_frames_active > 0 and self._delay_frames_active < 10:
                self._corr_ref.append(ref.copy())
                self._corr_mic.append(mic.copy())

        # Select delay-aligned reference block
        idx = len(self._ref_ring) - 1 - self._delay_blocks
        idx = max(0, min(len(self._ref_ring) - 1, idx))
        ref_aligned = self._ref_ring[idx]
        ref_al_rms = _rms(ref_aligned)

        # If speaker is essentially silent, skip weight update and return mic cleanly
        if ref_al_rms < 0.0015 and ref_rms < 0.0015:
            # Keep delay buffer shifting with silence
            self._ref_prev = ref_aligned
            self._erle_db *= 0.95
            self._dt_hold = max(0, self._dt_hold - 1)
            return mic, False

        # Overlap-save input spectrum
        x_cat = np.concatenate([self._ref_prev, ref_aligned])
        self._ref_prev = ref_aligned
        X = np.fft.rfft(x_cat, n=self.N).astype(np.complex64)

        self._X_buf[1:] = self._X_buf[:-1]
        self._X_buf[0] = X

        # Predict echo
        Y = np.sum(self._W * self._X_buf, axis=0)
        y_full = np.fft.irfft(Y, n=self.N).astype(np.float32)
        y_hat = y_full[self.B :]

        # Error (echo-cancelled near-end signal)
        e = mic - y_hat
        e_rms = _rms(e)
        y_rms = _rms(y_hat)

        # Double-talk detection (energy-based + Geigel-inspired near-end excess)
        # On laptop speakers, pure echo energy rarely exceeds mic_rms > 0.75*ref_al_rms
        # once aligned; if error jumps strongly above predicted echo or mic greatly
        # exceeds far-end, treat as double-talk and freeze weight updates.
        dt = False
        if mic_rms > max(0.014, ref_al_rms * 1.15) and e_rms > max(0.012, y_rms * 1.15):
            dt = True
        elif self._erle_db > 5.0 and e_rms > max(0.016, mic_rms * 0.78) and mic_rms > 0.018:
            dt = True

        if dt:
            self._dt_hold = 6  # ~192 ms hangover
        elif self._dt_hold > 0:
            self._dt_hold -= 1

        # Smooth ERLE estimate (how much echo we cancelled)
        if not dt and ref_al_rms > 0.005 and e_rms > 1e-6:
            inst_erle = 20.0 * math.log10(max(mic_rms, 1e-6) / max(e_rms, 1e-6))
            inst_erle = max(-3.0, min(30.0, inst_erle))
            self._erle_db = 0.90 * self._erle_db + 0.10 * inst_erle

        # Frequency-domain NLMS weight update (only when far-end is active & no double-talk)
        if self._adapt_enabled and self._dt_hold == 0 and ref_al_rms > 0.002:
            # Update power spectrum estimate using all partitions
            px = np.sum(np.abs(self._X_buf) ** 2, axis=0) / float(self.n_parts)
            self._power = 0.85 * self._power + 0.15 * px

            e_pad = np.concatenate([np.zeros(self.B, dtype=np.float32), e])
            E = np.fft.rfft(e_pad, n=self.N).astype(np.complex64)

            mu = 0.30 / float(self.n_parts)
            norm = (self._power + 5e-4).astype(np.float32)
            # Soft clip error update to prevent divergence on sudden spikes
            step = (mu * E) / norm
            for p in range(self.n_parts):
                grad = np.fft.irfft(step * np.conj(self._X_buf[p]), n=self.N).astype(np.float32)
                # Constrain gradient to first B samples (causal overlap-save)
                grad[self.B :] = 0.0
                self._W[p] += np.fft.rfft(grad, n=self.N).astype(np.complex64)

        # Light numerical guard against filter blow-up
        if not np.isfinite(e_rms) or e_rms > max(2.0, mic_rms * 4.0 + 0.25):
            self._W.fill(0)
            self._erle_db = 0.0
            return mic, dt

        return np.clip(e, -1.0, 1.0).astype(np.float32), dt


# ---------------------------------------------------------------------------
# Output segment queued into the persistent OutputStream ring buffer
# ---------------------------------------------------------------------------
class _OutSegment:
    __slots__ = ("gen", "text", "samples", "pos", "on_start", "on_done", "started", "fade_in", "fade_out")

    def __init__(
        self,
        gen: int,
        text: str,
        samples: np.ndarray,
        on_start: Callable[[], None] | None = None,
        on_done: Callable[[int, str, bool, float], None] | None = None,
        lead_ms: float = 10.0,
        tail_ms: float = 35.0,
    ):
        self.gen = gen
        self.text = text
        self.on_start = on_start
        self.on_done = on_done
        self.started = False
        self.pos = 0
        a = np.asarray(samples, dtype=np.float32)
        if a.ndim > 1:
            a = a.mean(axis=1)
        a = np.clip(a, -1.0, 1.0).copy()
        # Short edge fades avoid clicks without adding sluggish inter-sentence gaps
        fi = min(int(OUTPUT_SR * 0.006), len(a) // 2)
        fo = min(int(OUTPUT_SR * 0.015), len(a) // 2)
        if fi > 0:
            a[:fi] *= np.linspace(0.0, 1.0, fi, endpoint=False, dtype=np.float32)
        if fo > 0:
            a[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
        lead = np.zeros(int(OUTPUT_SR * max(0.0, lead_ms) / 1000.0), dtype=np.float32)
        tail = np.zeros(int(OUTPUT_SR * max(0.0, tail_ms) / 1000.0), dtype=np.float32)
        self.samples = np.concatenate([lead, a, tail]) if a.size else tail
        self.fade_in = fi
        self.fade_out = fo


# ---------------------------------------------------------------------------
# Unified Full-Duplex AudioEngine
# ---------------------------------------------------------------------------
class AudioEngine:
    """Single persistent input + output engine with AEC, Silero VAD, and gapless playback."""

    def __init__(
        self,
        cfg: dict,
        log: Callable[[str], None],
        on_frame: Callable[[np.ndarray, np.ndarray, float, float, float, float, bool], None],
    ):
        self.cfg = cfg
        self.log = log
        self._on_frame = on_frame
        self._in_dev = None
        self._out_dev = None
        self._in_stream: sd.InputStream | None = None
        self._out_stream: sd.OutputStream | None = None
        self._running = False

        # Playback ring state
        self._out_lock = threading.Lock()
        self._out_q: collections.deque[_OutSegment] = collections.deque()
        self._cur: _OutSegment | None = None
        self._fade_out_buf: np.ndarray | None = None
        self._fade_out_pos = 0
        self._playing = False
        self._out_gen = 0
        self._pending_segs = 0
        self._idle_ev = threading.Event()
        self._idle_ev.set()
        self._last_far_rms = 0.0

        # 16 kHz far-end playback reference FIFO (written by output callback, read by input callback)
        self._ref_lock = threading.Lock()
        self._ref_fifo: collections.deque[float] = collections.deque(maxlen=INPUT_SR * 2)
        self._far_rms_smooth = 0.0

        # Callback notifications happen off the audio thread
        self._evt_q: collections.deque[Callable[[], None]] = collections.deque()
        self._evt_ev = threading.Event()
        self._evt_thread: threading.Thread | None = None

        # AEC + Silero VAD
        self.aec_enabled = bool(cfg.get("aec_enabled", True))
        self.aec = AcousticEchoCanceller(
            block_size=INPUT_BLOCK,
            filter_ms=int(cfg.get("aec_filter_ms", 256)),
        )
        self.vad_engine = str(cfg.get("vad_engine", "silero")).lower()
        self.vad = SileroVAD(log=self.log) if self.vad_engine == "silero" else None

        self._last_in_status_log = 0.0
        self._last_out_status_log = 0.0

    def _resolve_device(self, spec, want_input: bool):
        if spec is None:
            return None
        if isinstance(spec, int):
            return spec
        spec_l = str(spec).lower()
        for idx, d in enumerate(sd.query_devices()):
            ch = d["max_input_channels"] if want_input else d["max_output_channels"]
            if ch > 0 and spec_l in d["name"].lower():
                return idx
        self.log(f"Audio device {spec!r} not found; using default")
        return None

    def _evt_loop(self):
        while self._running or self._evt_q:
            if not self._evt_q:
                self._evt_ev.wait(0.05)
                self._evt_ev.clear()
                continue
            try:
                fn = self._evt_q.popleft()
            except IndexError:
                continue
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                self.log(f"audio event cb error: {exc}")

    def _post_evt(self, fn: Callable[[], None] | None):
        if fn is None:
            return
        self._evt_q.append(fn)
        self._evt_ev.set()

    def start(self):
        self._in_dev = self._resolve_device(self.cfg.get("input_device"), True)
        self._out_dev = self._resolve_device(self.cfg.get("output_device"), False)
        self._running = True
        self._evt_thread = threading.Thread(target=self._evt_loop, name="audio-events", daemon=True)
        self._evt_thread.start()

        out_kw = dict(
            samplerate=OUTPUT_SR,
            channels=1,
            dtype="float32",
            blocksize=OUTPUT_BLOCK,
            callback=self._out_cb,
        )
        if self._out_dev is not None:
            out_kw["device"] = self._out_dev
        self._out_stream = sd.OutputStream(**out_kw)
        self._out_stream.start()

        in_kw = dict(
            samplerate=INPUT_SR,
            channels=1,
            dtype="float32",
            blocksize=INPUT_BLOCK,
            callback=self._in_cb,
        )
        if self._in_dev is not None:
            in_kw["device"] = self._in_dev
        self._in_stream = sd.InputStream(**in_kw)
        self._in_stream.start()
        self.log(
            f"AudioEngine running: in={INPUT_SR}Hz/{INPUT_BLOCK} out={OUTPUT_SR}Hz/{OUTPUT_BLOCK} "
            f"aec={'on' if self.aec_enabled else 'off'} vad={'silero' if (self.vad and self.vad.available) else 'energy'}"
        )

    def stop(self):
        self._running = False
        self._evt_ev.set()
        for s in (self._in_stream, self._out_stream):
            if s is not None:
                try:
                    s.stop()
                    s.close()
                except Exception:
                    pass
        self._in_stream = None
        self._out_stream = None
        if self._evt_thread is not None:
            self._evt_thread.join(timeout=1.5)
            self._evt_thread = None

    # ---------- output callback (24 kHz) ----------
    def _out_cb(self, outdata, frames, time_info, status):
        if status:
            now = time.monotonic()
            if now - self._last_out_status_log > 5.0:
                self._last_out_status_log = now
                self.log(f"speaker callback status: {status}")

        buf = np.zeros(frames, dtype=np.float32)
        filled = 0

        with self._out_lock:
            # First finish any active interrupt fade-out ramp (smooth 25 ms stop)
            if self._fade_out_buf is not None:
                rem = len(self._fade_out_buf) - self._fade_out_pos
                take = min(frames - filled, rem)
                if take > 0:
                    buf[filled : filled + take] = self._fade_out_buf[self._fade_out_pos : self._fade_out_pos + take]
                    self._fade_out_pos += take
                    filled += take
                if self._fade_out_pos >= len(self._fade_out_buf):
                    self._fade_out_buf = None
                    self._fade_out_pos = 0

            while filled < frames:
                if self._cur is None:
                    while self._out_q and self._out_q[0].gen < self._out_gen:
                        stale = self._out_q.popleft()
                        self._pending_segs = max(0, self._pending_segs - 1)
                        cb = stale.on_done
                        if cb is not None:
                            self._post_evt(lambda c=cb, g=stale.gen, t=stale.text: c(g, t, False, 0.0))
                    if not self._out_q:
                        break
                    self._cur = self._out_q.popleft()
                seg = self._cur
                if seg.gen < self._out_gen:
                    self._cur = None
                    self._pending_segs = max(0, self._pending_segs - 1)
                    cb = seg.on_done
                    if cb is not None:
                        self._post_evt(lambda c=cb, g=seg.gen, t=seg.text: c(g, t, False, 0.0))
                    continue
                if not seg.started:
                    seg.started = True
                    if seg.on_start is not None:
                        self._post_evt(seg.on_start)
                rem = len(seg.samples) - seg.pos
                take = min(frames - filled, rem)
                if take > 0:
                    buf[filled : filled + take] = seg.samples[seg.pos : seg.pos + take]
                    seg.pos += take
                    filled += take
                if seg.pos >= len(seg.samples):
                    self._cur = None
                    self._pending_segs = max(0, self._pending_segs - 1)
                    cb = seg.on_done
                    if cb is not None:
                        self._post_evt(lambda c=cb, g=seg.gen, t=seg.text: c(g, t, True, 1.0))

            self._playing = (self._cur is not None) or (self._fade_out_buf is not None)
            if not self._playing and not self._out_q and self._pending_segs == 0:
                self._idle_ev.set()

        outdata[:, 0] = buf

        # Push downsampled 16 kHz far-end reference for AEC (24k -> 16k exact 2:3 ratio)
        block_rms = _rms(buf)
        if block_rms > 1e-5:
            ref_16k = signal.resample_poly(buf, 2, 3).astype(np.float32)
        else:
            ref_16k = np.zeros(int(round(frames * 2 / 3)), dtype=np.float32)
        with self._ref_lock:
            self._ref_fifo.extend(ref_16k.tolist())
            self._far_rms_smooth = max(block_rms, self._far_rms_smooth * 0.85)
        self._last_far_rms = block_rms

    # ---------- input callback (16 kHz) ----------
    def _in_cb(self, indata, frames, time_info, status):
        if status:
            now = time.monotonic()
            if now - self._last_in_status_log > 5.0:
                self._last_in_status_log = now
                self.log(f"mic callback status: {status}")

        raw = indata[:, 0].copy().astype(np.float32)
        # Pull matching number of 16 kHz far-end reference samples
        with self._ref_lock:
            avail = len(self._ref_fifo)
            if avail >= frames:
                # Keep latency tight if reference FIFO ever grew too far ahead
                excess = avail - max(frames * 4, INPUT_BLOCK * 4)
                for _ in range(max(0, excess)):
                    self._ref_fifo.popleft()
                ref = np.fromiter((self._ref_fifo.popleft() for _ in range(frames)), dtype=np.float32, count=frames)
            elif avail > 0:
                ref = np.zeros(frames, dtype=np.float32)
                for i in range(avail):
                    ref[i] = self._ref_fifo.popleft()
            else:
                ref = np.zeros(frames, dtype=np.float32)
            far_rms = self._far_rms_smooth

        raw_rms = _rms(raw)
        if self.aec_enabled:
            clean, dt = self.aec.process(raw, ref)
        else:
            clean, dt = raw, False
        clean_rms = _rms(clean)

        vad_prob = self.vad.process(clean) if (self.vad and self.vad.available) else (1.0 if clean_rms >= float(self.cfg.get("vad_threshold", 0.010)) else 0.0)
        try:
            self._on_frame(raw, clean, vad_prob, raw_rms, clean_rms, far_rms, dt)
        except Exception:
            pass

    # ---------- public playback API ----------
    def enqueue_wav(
        self,
        wav_bytes: bytes,
        gen: int,
        text: str = "",
        on_start: Callable[[], None] | None = None,
        on_done: Callable[[int, str, bool, float], None] | None = None,
        lead_ms: float = 10.0,
        tail_ms: float = 35.0,
    ) -> bool:
        try:
            a, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Audio decode failed: {exc}")
            if on_done is not None:
                self._post_evt(lambda: on_done(gen, text, False, 0.0))
            return False
        if a.ndim > 1:
            a = a.mean(axis=1)
        if sr != OUTPUT_SR and len(a) > 0:
            g = math.gcd(int(sr), OUTPUT_SR)
            a = signal.resample_poly(a, OUTPUT_SR // g, int(sr) // g).astype(np.float32)
        seg = _OutSegment(gen, text, a, on_start=on_start, on_done=on_done, lead_ms=lead_ms, tail_ms=tail_ms)
        with self._out_lock:
            if gen < self._out_gen:
                if on_done is not None:
                    self._post_evt(lambda: on_done(gen, text, False, 0.0))
                return False
            self._out_q.append(seg)
            self._pending_segs += 1
            self._idle_ev.clear()
        return True

    def interrupt(self, new_gen: int | None = None, fade_ms: float = 25.0) -> tuple[str, float] | None:
        """Immediately fade out active audio and drop all queued segments from older gens.

        Returns (text, ratio_played) for the segment that was actively playing, if any.
        """
        dropped: list[tuple[Callable, int, str, float]] = []
        active_info: tuple[str, float] | None = None
        with self._out_lock:
            if new_gen is None:
                self._out_gen += 1
            else:
                self._out_gen = max(self._out_gen + 1, int(new_gen))
            cur = self._cur
            self._cur = None
            if cur is not None:
                # Build a smooth linear fade-out from the next remaining samples
                fade_n = max(16, int(OUTPUT_SR * fade_ms / 1000.0))
                rem = cur.samples[cur.pos : cur.pos + fade_n]
                if rem.size > 0:
                    ramp = np.linspace(1.0, 0.0, rem.size, dtype=np.float32)
                    self._fade_out_buf = (rem * ramp).astype(np.float32)
                    self._fade_out_pos = 0
                ratio = min(1.0, max(0.0, float(cur.pos) / max(1.0, float(len(cur.samples)))))
                if cur.text:
                    active_info = (cur.text, ratio)
                if cur.on_done is not None:
                    dropped.append((cur.on_done, cur.gen, cur.text, ratio))
            while self._out_q:
                seg = self._out_q.popleft()
                if seg.on_done is not None:
                    dropped.append((seg.on_done, seg.gen, seg.text, 0.0))
            self._pending_segs = 0
            self._playing = False
            self._idle_ev.set()
        for cb, g, t, r in dropped:
            self._post_evt(lambda c=cb, gg=g, tt=t, rr=r: c(gg, tt, False, rr))
        return active_info

    def playing_audio(self) -> bool:
        return bool(self._playing)

    def busy(self) -> bool:
        return not self._idle_ev.is_set()

    def far_end_rms(self) -> float:
        return float(self._far_rms_smooth)

    def wait_idle(self, timeout: float | None = None) -> bool:
        return self._idle_ev.wait(timeout)

    def reset_vad(self):
        if self.vad is not None:
            self.vad.reset()
