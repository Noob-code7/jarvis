"""Wake word detection via openWakeWord ('hey_jarvis_v0.1.onnx')."""
from __future__ import annotations

import pathlib


class WakeWord:
    def __init__(self, threshold: float = 0.5):
        import openwakeword
        from openwakeword.model import Model

        root = pathlib.Path(openwakeword.__file__).parent / "resources" / "models"
        self._name = "hey_jarvis_v0.1"
        self._model = Model(wakeword_model_paths=[str(root / f"{self._name}.onnx")])
        self.threshold = float(threshold)

    def predict(self, frame_int16) -> float:
        scores = self._model.predict(frame_int16)
        if not scores:
            return 0.0
        return float(max(scores.values()))

    def reset(self):
        try:
            self._model.reset()
        except Exception:
            pass
