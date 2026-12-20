"""Acoustic loopback probe: play speech fixtures through the speakers while Jarvis listens.

Run with Jarvis already running (and no other app holding the microphone). It plays
"Hey Jarvis." then a question, then simply watches for Jarvis's reply (in the log).
"""
import io
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PROBE = ROOT / "data" / "probe"
LOG = ROOT / "data" / "logs" / "jarvis.log"

PTT = "--ptt" in sys.argv
_args = [a for a in sys.argv[1:] if a != "--ptt"]
wake = _args[0] if len(_args) > 0 else "wake_hey"
question = _args[1] if len(_args) > 1 else "q_time"

try:
    from pycaw.pycaw import AudioUtilities

    ev = AudioUtilities.GetSpeakers().EndpointVolume
    original_vol = ev.GetMasterVolumeLevelScalar()
    target = max(original_vol, 0.85)
    ev.SetMasterVolumeLevelScalar(target, None)
    print(f"volume {original_vol * 100:.0f}% -> {target * 100:.0f}%")
except Exception as exc:  # noqa: BLE001
    ev = None
    original_vol = 0.64
    print("volume not changed:", exc)


def play(name):
    a, sr = sf.read(PROBE / f"{name}.wav", dtype="float32")
    print(f"  play {name} ({len(a) / sr:.2f}s) at {time.strftime('%H:%M:%S')}")
    import sounddevice as sd

    sd.play(a, sr)
    sd.wait()


def log_tail(start_offset):
    try:
        text = LOG.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    return text[start_offset:]


try:
    offset = LOG.stat().st_size if LOG.exists() else 0
    time.sleep(0.5)
    if PTT:
        # push-to-talk: hold F9, "speak" the question, release
        import ctypes

        user32 = ctypes.windll.user32
        VK_F9, KEYUP = 0x78, 0x0002
        print(f"  hold F9 at {time.strftime('%H:%M:%S')}")
        user32.keybd_event(VK_F9, 0, 0, 0)
        time.sleep(0.15)
        play(question)
        time.sleep(0.25)
        user32.keybd_event(VK_F9, 0, KEYUP, 0)
        print(f"  released F9 at {time.strftime('%H:%M:%S')}")
    else:
        play(wake)
        time.sleep(1.15)
        play(question)
    print("  waiting for Jarvis to respond...")
    deadline = time.time() + 25
    seen = ""
    while time.time() < deadline:
        time.sleep(0.5)
        fresh = log_tail(offset)
        if "tts synth" in fresh and "JARVIS:" in fresh:
            # give playback a moment to finish
            time.sleep(3.5)
            fresh = log_tail(offset)
            break
    seen = log_tail(offset).strip()
    print("---- jarvis.log (new lines) ----")
    print(seen if seen else "(no new log lines)")
finally:
    if ev is not None:
        ev.SetMasterVolumeLevelScalar(original_vol, None)
        print(f"volume restored to {original_vol * 100:.0f}%")
