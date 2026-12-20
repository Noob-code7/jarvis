"""Lab: run LuxTTS (ZipVoice-distill) directly from Voicebox's bundled runtime.

Tests whether we can synthesize the cloned 'Justin' voice at a controllable speed
without Voicebox's fixed-ratio truncation.  No audio is played.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTERNAL = Path(os.environ["APPDATA"]) / "sh.voicebox.app" / "backends" / "cuda" / "_internal"
CACHE = Path(os.environ["APPDATA"]) / "sh.voicebox.app" / "cache"
OUT = ROOT / "data" / "probe" / "voice"
OUT.mkdir(parents=True, exist_ok=True)

# make the bundled DLLs findable, then expose the bundled packages *after* our venv
for d in (INTERNAL, INTERNAL / "torch" / "lib"):
    if d.is_dir():
        os.add_dll_directory(str(d))
        os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
sys.path.append(str(INTERNAL))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import torch  # noqa: E402

print("torch", torch.__version__, "cuda", torch.cuda.is_available(), "numpy", np.__version__, flush=True)


def find_snapshot() -> Path:
    hub = Path.home() / ".cache" / "huggingface" / "hub"
    snaps = sorted((hub / "models--YatharthS--LuxTTS" / "snapshots").glob("*"))
    for s in snaps:
        if (s / "model.pt").exists():
            return s
    raise SystemExit("LuxTTS snapshot not found")


def load_luxtts(model_path: Path):
    from torch.nn.utils import parametrize
    from zipvoice.models.zipvoice_distill import ZipVoiceDistill
    from zipvoice.tokenizer.tokenizer import EmiliaTokenizer
    from zipvoice.utils.checkpoint import load_checkpoint
    from linacodec.vocoder.vocos import Vocos

    tok = EmiliaTokenizer(token_file=str(model_path / "tokens.txt"))
    cfg = json.loads((model_path / "config.json").read_text())
    model = ZipVoiceDistill(**cfg["model"], vocab_size=tok.vocab_size, pad_id=tok.pad_id)
    load_checkpoint(filename=str(model_path / "model.pt"), model=model, strict=True)
    model = model.to("cuda").eval()

    vocos = Vocos.from_hparams(str(model_path / "vocoder" / "config.yaml")).to("cuda")
    parametrize.remove_parametrizations(vocos.upsampler.upsample_layers[0], "weight")
    parametrize.remove_parametrizations(vocos.upsampler.upsample_layers[1], "weight")
    vocos.load_state_dict(torch.load(str(model_path / "vocoder" / "vocos.bin"), map_location="cuda"))
    vocos.freq_range = 12000
    return model, vocos, tok


def synth(model, vocos, tok, prompt, text, speed=1.0, num_step=4, guidance=3.0, t_shift=0.5, target_rms=0.1):
    tokens = tok.texts_to_token_ids([text])
    t0 = time.perf_counter()
    with torch.inference_mode():
        pred, _, _, _ = model.sample(
            tokens=tokens,
            prompt_tokens=prompt["prompt_tokens"],
            prompt_features=prompt["prompt_features"],
            prompt_features_lens=prompt["prompt_features_lens"],
            speed=speed,
            t_shape=None,
            t_shift=t_shift,
            duration="predict",
            num_step=num_step,
            guidance_scale=guidance,
        ) if False else model.sample(
            tokens=tokens,
            prompt_tokens=prompt["prompt_tokens"],
            prompt_features=prompt["prompt_features"],
            prompt_features_lens=prompt["prompt_features_lens"],
            speed=speed,
            t_shift=t_shift,
            duration="predict",
            num_step=num_step,
            guidance_scale=guidance,
        )
        pred = pred.permute(0, 2, 1) / 0.1
        wav = vocos.decode(pred).squeeze(1).clamp(-1, 1)
        prms = float(prompt["prompt_rms"])
        if prms < target_rms:
            wav = wav * (prms / target_rms)
    dt = time.perf_counter() - t0
    a = wav.detach().float().cpu().numpy().reshape(-1)
    return a, dt


def analyze(a: np.ndarray, sr: int, label: str):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from faster_whisper import WhisperModel

    win = int(0.01 * sr)
    e = np.array([float(np.sqrt(np.mean(a[i:i + win] ** 2))) for i in range(0, len(a) - win + 1, win)])
    db = 20 * np.log10(np.maximum(e, 1e-6))
    pk = float(db.max())
    idx = np.where(db > pk - 35)[0]
    onset = idx[0] * 0.01 if len(idx) else -1
    send = (idx[-1] + 1) * 0.01 if len(idx) else -1
    tail = [round(float(v)) for v in db[-6:]]
    head = [round(float(v)) for v in db[:8]]
    n = int(len(a) / sr * 16000)
    x = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
    segs, _ = _STT.transcribe(x, beam_size=1, language="en", vad_filter=False)
    text = " ".join(s.text.strip() for s in segs)
    print(
        f"{label:28s} dur={len(a)/sr:5.2f}s peak={np.max(np.abs(a)):.2f} onset={onset:.2f}s "
        f"speechend={send:.2f}s tail_sil={len(a)/sr-send:.2f}s head={head} tail={tail} stt={text!r}",
        flush=True,
    )


if __name__ == "__main__":
    from faster_whisper import WhisperModel

    _STT = WhisperModel("base.en", device="cpu", compute_type="int8")
    snap = find_snapshot()
    print("snapshot:", snap, flush=True)
    t0 = time.perf_counter()
    model, vocos, tok = load_luxtts(snap)
    print(f"models loaded in {time.perf_counter()-t0:.1f}s vram={torch.cuda.memory_allocated()/2**20:.0f}MB", flush=True)

    prompt_file = CACHE / "luxtts_58deaa36da5e7da7be596b4297cce810.prompt"
    prompt = torch.load(str(prompt_file), map_location="cuda", weights_only=False)
    print("prompt keys:", {k: (type(v).__name__, getattr(v, "shape", len(v) if hasattr(v, "__len__") else v)) for k, v in prompt.items()}, flush=True)

    texts = [
        "What time is it? It is ten fifteen PM.",
        "My name is Jarvis.",
        "Good evening, Justin. How can I help you today?",
        "Done.",
    ]
    for speed in (1.3, 1.1, 1.0, 0.9, 0.8):
        for text in texts:
            a, dt = synth(model, vocos, tok, prompt, text, speed=speed)
            print(f"speed={speed} gen={dt:.2f}s", end=" ", flush=True)
            analyze(a, 48000, repr(text[:26]))
            if text == texts[0]:
                sf.write(OUT / f"local_s{speed}_time.wav", a, 48000, subtype="PCM_16")
    print("done", flush=True)
