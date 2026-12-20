"""Real desktop takeover for Jarvis: mouse, keyboard, typing and window focus.

Uses pyautogui + pygetwindow (installed in .venv). Coordinates are physical
screen pixels (DPI awareness is switched on for the Jarvis process so the
mouse and screenshots agree with each other).
"""
from __future__ import annotations

import ctypes
import os
import threading
import time

_lock = threading.RLock()
_dpi_done = False


def enable_dpi_awareness():
    """Make the Jarvis process DPI-aware so click coordinates == screen pixels."""
    global _dpi_done
    if _dpi_done:
        return
    _dpi_done = True
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _pg():
    enable_dpi_awareness()
    import pyautogui

    pyautogui.FAILSAFE = True  # slam the mouse into a screen corner to abort a runaway action
    pyautogui.PAUSE = 0.06
    return pyautogui


# --------------------------------------------------------------------------- mouse
def screen_size() -> tuple[int, int]:
    pg = _pg()
    w, h = pg.size()
    return int(w), int(h)


def cursor_position() -> tuple[int, int]:
    pg = _pg()
    x, y = pg.position()
    return int(x), int(y)


def move(x, y, duration: float = 0.2) -> str:
    pg = _pg()
    with _lock:
        pg.moveTo(int(x), int(y), duration=max(0.0, float(duration)))
    return f"Moved the mouse to ({int(x)}, {int(y)})."


def _click(x, y, button: str = "left", clicks: int = 1) -> str:
    pg = _pg()
    with _lock:
        if x is None or y is None:
            pg.click(button=button, clicks=clicks, interval=0.12)
            px, py = cursor_position()
        else:
            px, py = int(x), int(y)
            pg.click(px, py, button=button, clicks=clicks, interval=0.12)
    name = {"left": "Clicked", "right": "Right-clicked", "middle": "Middle-clicked"}.get(button, "Clicked")
    extra = " (double click)" if clicks == 2 else ""
    return f"{name} at ({px}, {py}){extra}."


def click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    button = str(button or "left").lower()
    if button not in ("left", "right", "middle"):
        button = "left"
    return _click(x, y, button=button, clicks=max(1, min(3, int(clicks or 1))))


def drag(x1, y1, x2, y2, duration: float = 0.5) -> str:
    pg = _pg()
    x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
    with _lock:
        pg.moveTo(x1, y1, duration=0.15)
        pg.dragTo(x2, y2, duration=max(0.2, float(duration)), button="left")
    return f"Dragged from ({x1}, {y1}) to ({x2}, {y2})."


def scroll(amount: int, x=None, y=None) -> str:
    """Scroll the page/window under the pointer (or at x, y). Positive = down. Amount is in pixels (~100 px per wheel click)."""
    pg = _pg()
    amount = int(amount)
    if amount == 0:
        return "Nothing to scroll (amount was 0)."
    notches = int(round(amount / 100.0))
    if notches == 0:
        notches = 1 if amount > 0 else -1
    with _lock:
        if x is not None and y is not None:
            pg.moveTo(int(x), int(y), duration=0.12)
        pg.scroll(-notches)  # pyautogui: positive = up, we expose positive = down
    where = f" at ({int(x)}, {int(y)})" if x is not None and y is not None else ""
    return f"Scrolled {'down' if amount > 0 else 'up'} about {abs(notches) * 100} px{where}."


# --------------------------------------------------------------------------- keyboard
_KEY_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "spacebar": "space",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "arrowleft": "left",
    "arrowright": "right",
    "arrowup": "up",
    "arrowdown": "down",
}
_ALLOWED_KEYS = {
    "enter", "esc", "tab", "space", "backspace", "delete", "insert", "home", "end", "pageup", "pagedown",
    "left", "right", "up", "down", "capslock", "printscreen", "pause", "apps", "win", "ctrl", "alt", "shift",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "volumeup", "volumedown", "volumemute", "playpause", "nexttrack", "prevtrack",
    "add", "subtract", "multiply", "divide", "decimal",
}


def _norm_keys(keys: str) -> str:
    return " ".join(str(keys or "").strip().lower().split())


def press(keys: str) -> str:
    """Press a key or hotkey: 'enter', 'ctrl+l', 'alt+left', 'win+r', 'win', 'up' ..."""
    pg = _pg()
    raw = _norm_keys(keys)
    if not raw:
        return "No key was given."
    combos = [c.strip() for c in raw.split(",") if c.strip()]
    done = []
    with _lock:
        for combo in combos:
            parts = [p for p in (re_split_keys(combo))]
            if not parts:
                continue
            parts = [_KEY_ALIASES.get(p, p) for p in parts]
            # single printable character (letter/digit/symbol) -> press directly
            if len(parts) == 1 and len(parts[0]) == 1:
                pg.press(parts[0])
            elif len(parts) == 1 and parts[0] in _ALLOWED_KEYS:
                pg.press(parts[0])
            elif all((len(p) == 1 or p in _ALLOWED_KEYS) for p in parts):
                pg.hotkey(*parts)
            else:
                done.append(f"(unknown key in {combo!r})")
                continue
            done.append(combo)
            time.sleep(0.08)
    return f"Pressed {', '.join(done) if done else raw}."


def re_split_keys(combo: str) -> list[str]:
    # "ctrl+l", "ctrl + l" and "ctrl l" are all accepted
    if "+" in combo:
        return [p.strip() for p in combo.split("+") if p.strip()]
    return [p.strip() for p in combo.split() if p.strip()]


def type_text(text: str) -> str:
    """Type arbitrary (Unicode) text at the cursor by pasting through the clipboard."""
    value = str(text if text is not None else "")
    if not value:
        return "No text to type was given."
    pg = _pg()
    with _lock:
        try:
            import pyperclip

            try:
                old = pyperclip.paste()
            except Exception:
                old = None
            pyperclip.copy(value)
            time.sleep(0.08)
            pg.hotkey("ctrl", "v")
            time.sleep(0.25)
            if old is not None:
                try:
                    pyperclip.copy(old)
                except Exception:
                    pass
        except Exception:
            pg.write(value, interval=0.02)
    return f"Typed {value[:80]!r}" + (" …" if len(value) > 80 else "") + "."


# --------------------------------------------------------------------------- windows
def list_windows() -> str:
    enable_dpi_awareness()
    try:
        import pygetwindow as gw
    except Exception as exc:  # noqa: BLE001
        return f"Window list unavailable: {exc}"
    titles: list[str] = []
    seen = set()
    for w in gw.getAllWindows():
        try:
            t = " ".join(str(w.title or "").split())
            if not t or not w.visible or w.width < 60 or w.height < 40:
                continue
            key = t.lower()
            if key in seen:
                continue
            seen.add(key)
            titles.append(t + (" (minimized)" if w.isMinimized else ""))
        except Exception:
            continue
    if not titles:
        return "No open windows were found."
    return "Open windows:\n" + "\n".join(f"- {t}" for t in titles[:30])


def _active_hwnd() -> int:
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return 0


def focus_window(title: str) -> str:
    enable_dpi_awareness()
    want = " ".join(str(title or "").lower().split())
    if not want:
        return "No window title was given."
    try:
        import pygetwindow as gw
    except Exception as exc:  # noqa: BLE001
        return f"Window focus unavailable: {exc}"
    wins = []
    for w in gw.getAllWindows():
        try:
            if w.title and w.title.strip() and w.width > 40 and w.height > 30:
                wins.append(w)
        except Exception:
            continue
    exact = [w for w in wins if w.title.strip().lower() == want]
    partial = [w for w in wins if want in w.title.lower()]
    cands = exact or partial
    if not cands:
        names = "; ".join(" ".join(w.title.split())[:50] for w in wins[:12])
        return f"No window matches {title!r}. Open windows: {names}"
    w = cands[0]
    with _lock:
        try:
            if w.isMinimized:
                w.restore()
                time.sleep(0.25)
            w.activate()
        except Exception:
            pass
        hwnd = int(getattr(w, "_hWnd", 0) or 0)
        if hwnd:
            try:
                u = ctypes.windll.user32
                if _active_hwnd() != hwnd:
                    # Alt key tap lifts the foreground lock for SetForegroundWindow
                    u.keybd_event(0x12, 0, 0, 0)
                    u.SetForegroundWindow(hwnd)
                    u.keybd_event(0x12, 0, 2, 0)
                if w.isMinimized:
                    u.ShowWindow(hwnd, 9)  # SW_RESTORE
            except Exception:
                pass
        time.sleep(0.35)
        ok = _active_hwnd() == hwnd if hwnd else True
    name = " ".join(str(w.title).split())[:90]
    if ok:
        return f"Focused window {name!r}."
    return f"Tried to focus {name!r}; it may not have come to the front."
