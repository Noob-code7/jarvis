"""End-to-end probe of Jarvis's brain -> tools -> TTS path (no microphone needed).

Uses the real Jarvis orchestrator methods with a throwaway SQLite DB so the
user's real memory isn't polluted by test turns.
"""
import asyncio
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.main import Jarvis  # noqa: E402
from jarvis.memory import Memory  # noqa: E402

QUERIES = sys.argv[1:] or [
    "What time is it?",
    "Tell me a short joke.",
    "Remember that my favourite drink is masala chai.",
    "Take a note: buy oat milk tomorrow.",
    "What's the weather like?",
    "What's my battery at?",
    "What's on my screen right now?",
    "Set a timer for 2 minutes for the tea.",
]


async def main():
    j = Jarvis()
    j.loop = asyncio.get_running_loop()
    j.memory.close()
    j.memory = Memory(pathlib.Path(tempfile.mkdtemp()) / "probe.db")

    # TTS against the already-running Voicebox (owned_proc=None: don't kill it)
    from jarvis.tts import TTS

    j.tts = TTS(j.cfg, j.log, None)
    t_warm = time.perf_counter()
    while j.tts.busy():
        await asyncio.sleep(0.1)
    print(f"[probe] TTS warmup {time.perf_counter() - t_warm:.1f}s", flush=True)

    for q in QUERIES:
        print(f"\n[probe] >>> {q}", flush=True)
        t0 = time.perf_counter()
        await j._respond(q)
        # wait until all speech has actually been played
        while j.tts.busy():
            await asyncio.sleep(0.05)
        print(f"[probe] turn total {time.perf_counter() - t0:.2f}s", flush=True)

    await j.llm.close()
    j.tts.close()
    j.memory.close()
    print("\n[probe] DONE", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
