"""Silent probe: check that website requests route to open_url (no audio played)."""
import asyncio
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.main import Jarvis  # noqa: E402
from jarvis.memory import Memory  # noqa: E402

QUERIES = sys.argv[1:] or ["Open YouTube for me in Google Chrome."]


class SilentTTS:
    on_first_play = None

    def __init__(self, log):
        self.log = log
        self.spoken = []

    def speak(self, text):
        self.spoken.append(text)
        self.log(f"say: {text!r}")

    def ack(self, name):
        pass

    def play_bytes(self, data):
        pass

    def busy(self):
        return False

    def close(self):
        pass


async def main():
    j = Jarvis()
    j.loop = asyncio.get_running_loop()
    j.memory.close()
    j.memory = Memory(pathlib.Path(tempfile.mkdtemp()) / "probe.db")
    j.tts = SilentTTS(j.log)
    try:
        for q in QUERIES:
            print(f"\n[probe] >>> {q}", flush=True)
            t0 = time.perf_counter()
            await j._respond(q)
            print(f"[probe] turn total {time.perf_counter() - t0:.2f}s", flush=True)
    finally:
        await j.llm.close()
        j.memory.close()
    print("\n[probe] DONE", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
