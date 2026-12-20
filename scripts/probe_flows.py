"""Probe tool-call flows: app open/close, dangerous-action confirmation, timer firing."""
import asyncio
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis import tools as tools_mod  # noqa: E402
from jarvis.main import Jarvis  # noqa: E402
from jarvis.memory import Memory  # noqa: E402
from jarvis.tts import TTS  # noqa: E402


async def wait_speech(j):
    while j.tts.busy():
        await asyncio.sleep(0.05)


async def main():
    j = Jarvis()
    j.loop = asyncio.get_running_loop()
    j.memory.close()
    j.memory = Memory(pathlib.Path(tempfile.mkdtemp()) / "probe.db")
    j.tts = TTS(j.cfg, j.log, None)
    while j.tts.busy():
        await asyncio.sleep(0.1)

    # ---- power guard: must NOT execute without confirmation ----
    real_power = tools_mod.do_power
    calls = []

    def fake_power(action):
        calls.append(action)
        return f"[fake-executed {action}]"

    tools_mod.do_power = fake_power
    try:
        print("\n[flow] >>> Shut down the laptop.", flush=True)
        await j._respond("Shut down the laptop.")
        await wait_speech(j)
        print(f"[flow] pending={j.pending_power!r} executed={calls!r}", flush=True)
        assert j.pending_power == "shutdown" and not calls, "power executed without confirmation!"

        print("[flow] user says: hmm, what do you think?  (ambiguous -> should re-ask, keep pending)", flush=True)
        handled = await j._handle_pending("Hmm, what do you think?")
        await wait_speech(j)
        print(f"[flow] handled={handled} pending={j.pending_power!r} executed={calls!r}", flush=True)
        assert handled and j.pending_power == "shutdown" and not calls

        print("[flow] user says: never mind, cancel that", flush=True)
        handled = await j._handle_pending("Never mind, cancel that.")
        await wait_speech(j)
        print(f"[flow] handled={handled} pending={j.pending_power!r} executed={calls!r}", flush=True)
        assert handled and j.pending_power is None and not calls

        print("\n[flow] >>> Shut down the laptop.  (then: yes, do it)", flush=True)
        await j._respond("Shut down the laptop.")
        await wait_speech(j)
        assert j.pending_power == "shutdown" and not calls
        handled = await j._handle_pending("Yes, do it.")
        await wait_speech(j)
        print(f"[flow] handled={handled} pending={j.pending_power!r} executed={calls!r}", flush=True)
        assert handled and j.pending_power is None and calls == ["shutdown"]
    finally:
        tools_mod.do_power = real_power

    # ---- open / close app ----
    import psutil

    for q in ["Open notepad.", "Close notepad."]:
        print(f"\n[flow] >>> {q}", flush=True)
        await j._respond(q)
        await wait_speech(j)
        await asyncio.sleep(1.5)
        running = [p.info["name"] for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "notepad.exe"]
        print(f"[flow] notepad running={bool(running)}", flush=True)

    # ---- audio setting check via LLM ----
    print("\n[flow] >>> Set the volume to 50 percent.", flush=True)
    await j._respond("Set the volume to 50 percent.")
    await wait_speech(j)
    ev = tools_mod._endpoint_volume()
    vol = ev.GetMasterVolumeLevelScalar()
    print(f"[flow] volume now {vol * 100:.0f}%  (expect 50%)", flush=True)
    assert abs(vol - 0.50) < 0.02, "set_volume was not actually called!"
    ev.SetMasterVolumeLevelScalar(0.64, None)

    # ---- short timer fires on its own ----
    print("\n[flow] >>> Set a timer for 5 seconds for the test.", flush=True)
    await j._respond("Set a timer for 5 seconds for the test.")
    await wait_speech(j)
    print(f"[flow] timers={len(j.timers)}; waiting for it to ring...", flush=True)
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 9:
        await asyncio.sleep(0.2)
        if time.perf_counter() - t0 > 5.5:
            await wait_speech(j)
    print("[flow] done waiting", flush=True)

    await j.llm.close()
    j.tts.close()
    j.memory.close()
    print("\n[flow] DONE", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
