"""Speech-to-text using faster-whisper on pre-decoded 16 kHz float32 audio."""
from __future__ import annotations

import os


class STT:
    def __init__(self, cfg: dict, log):
        self.cfg = cfg
        self.log = log
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from faster_whisper import WhisperModel

        self.model = WhisperModel(
            cfg["stt_model"], device=cfg["stt_device"], compute_type=cfg["stt_compute_type"]
        )
        self.log(
            f"STT ready: {cfg['stt_model']} on {cfg['stt_device']}/{cfg['stt_compute_type']}"
        )

    def transcribe(self, audio_float32) -> str:
        segments, _info = self.model.transcribe(
            audio_float32,
            beam_size=1,
            language="en",
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        return text
