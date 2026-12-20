"""Smoke-test Jarvis tools without starting the voice loop."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis import tools  # noqa: E402
from jarvis.memory import Memory  # noqa: E402


class Ctx:
    def __init__(self):
        self.cfg = {"weather_location": ""}
        self.memory = Memory(Path(tempfile.mkdtemp()) / "test.db")
        self.timers = []

    def schedule_timer(self, secs, label):
        self.timers.append((secs, label))

    def cancel_timers(self):
        n = len(self.timers)
        self.timers.clear()
        return n


ctx = Ctx()
t = tools.TOOLS


def run(name, **kw):
    r = t[name]["func"](ctx, **kw)
    print(f"[{name}] -> {str(r)[:300]!r}")
    return r


run("get_current_time")
run("get_system_status")
try:
    import pyperclip

    _orig_clip = pyperclip.paste()
except Exception:
    pyperclip, _orig_clip = None, None
run("clipboard_set", text="Jarvis clipboard test 123")
assert "Jarvis clipboard test 123" in run("clipboard_get")
if pyperclip is not None and _orig_clip is not None:
    pyperclip.copy(_orig_clip)   # leave the user's clipboard as it was
assert "Noted" in run("take_note", text="Buy oat milk")
assert "Noted" in run("take_note", text="Project deadline is Friday")
run("search_notes", query="oat milk")
run("search_notes", query="")
assert "Remembered" in run("remember_fact", key="favourite drink", value="masala chai")
run("list_facts")
run("search_notes", query="")
run("search_files", query="jarvis")
run("set_timer", duration_seconds=90, label="test tea")
run("cancel_timers")
assert "Timer set" in run("set_timer", duration_seconds=300, label="pasta")
run("cancel_timers")
run("get_weather")
run("daily_briefing")

# app matching (no launching)
for q in ["chrome", "brave", "spotify", "vs code", "whatsapp", "obs", "notepad", "settings"]:
    m = tools._match_app(tools._APP_ALIASES.get(q, q))
    print(f"match {q!r}: {[x[0] for x in m[:3]]}")

# website routing (browser launch is stubbed so nothing actually opens)
_real_open = tools._open_website
_opened = []


def _fake_open(site, browser=""):
    _opened.append((site, browser))
    return f"Opened {site} in {browser or 'default browser'}."


tools._open_website = _fake_open
try:
    for q in ["YouTube", "open youtube in Google Chrome", "gmail.com in ms edge", "what's the weather in kolkata"]:
        run("open_url", url=q)
    run("open_app", app_name="youtube")
    run("open_app", app_name="https://example.com")
    assert ("https://www.youtube.com", "google chrome") in _opened, _opened
    assert ("https://mail.google.com", "ms edge") in _opened, _opened
    assert tools._browser_exe("google chrome").lower().endswith("chrome.exe")
    print("website routes:", _opened)
finally:
    tools._open_website = _real_open

# search_files folder aliases (no launching)
print("search_files Downloads:", run("search_files", query="a", folder="Downloads")[:120])

# volume: read, change, restore
try:
    ev = tools._endpoint_volume()
    orig = ev.GetMasterVolumeLevelScalar()
    run("set_volume", level=40)
    assert abs(tools._endpoint_volume().GetMasterVolumeLevelScalar() - 0.40) < 0.02
    tools._endpoint_volume().SetMasterVolumeLevelScalar(orig, None)
    print("volume restored to", round(orig * 100))
except Exception as e:
    print("volume test skipped:", e)
print("ALL TOOL TESTS DONE")
