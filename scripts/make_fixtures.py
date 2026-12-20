"""Generate speech fixtures (in the cloned Jarvis voice) for live wake-word / PTT tests."""
import io
import os
import sys
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "data" / "probe"
BASE = "http://127.0.0.1:17493"

CLIPS = {
    "wake_hey": "Hey Jarvis.",
    "q_time": "What time is it?",
    "q_battery": "What's my battery at?",
    "q_note": "Take a note: buy batteries tomorrow.",
    "q_volume": "Set the volume to forty percent.",
    "q_screen": "What's on my screen right now?",
    "q_youtube": "Open YouTube for me in Google Chrome.",
}
PROFILE = os.environ.get("JARVIS_PROFILE", "Justin")


def main():
    profiles = httpx.get(BASE + "/profiles", timeout=20).json()
    pid = next(p["id"] for p in profiles if p["name"].lower() == PROFILE.lower())
    for name in (sys.argv[1:] or list(CLIPS)):
        text = CLIPS[name]
        r = httpx.post(
            BASE + "/generate/stream",
            json={"profile_id": pid, "text": text, "engine": "luxtts", "require_downloaded": True, "normalize": True},
            timeout=120,
        )
        r.raise_for_status()
        a, sr = sf.read(io.BytesIO(r.content), dtype="float32")
        (OUT / f"{name}.wav").write_bytes(r.content)
        # STT-verify what the clip actually says
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        if "stt" not in globals():
            from faster_whisper import WhisperModel

            stt = WhisperModel("base.en", device="cpu", compute_type="int8")
        # resample to 16k mono for whisper
        n16 = int(len(a) / sr * 16000)
        x16 = np.interp(np.linspace(0, len(a) - 1, n16), np.arange(len(a)), a).astype(np.float32)
        segs, _ = stt.transcribe(x16, beam_size=1, language="en", vad_filter=False)
        heard = " ".join(s.text.strip() for s in segs)
        print(f"{name:10s} {len(a) / sr:4.1f}s -> STT heard: {heard!r}")


if __name__ == "__main__":
    main()
