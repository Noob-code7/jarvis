"""Browser takeover for Jarvis via the Chrome DevTools Protocol (local only).

Jarvis drives its own persistent Chromium window (Brave / Chrome / Edge) over
the DevTools protocol on 127.0.0.1, so it can really use the web: search in
the existing tab, click links and buttons, type, scroll, switch tabs and start
YouTube videos (with real mouse/key events so playback counts as a user
gesture and is not blocked by autoplay rules).

Modern Chromium ignores --remote-debugging-port for the default profile, so
Jarvis launches the browser with its own --user-data-dir under data/. The
window looks and behaves like a normal browser and remembers its tabs,
logins and cookies between runs.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import websocket  # websocket-client

_OFFSETS = {"brave": 0, "chrome": 1, "edge": 2}
_PROXYLESS = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_BROWSER_NAMES = {
    "brave": "brave",
    "brave browser": "brave",
    "chrome": "chrome",
    "google chrome": "chrome",
    "chrome browser": "chrome",
    "edge": "edge",
    "msedge": "edge",
    "microsoft edge": "edge",
    "ms edge": "edge",
}


class BrowserError(RuntimeError):
    pass


# --------------------------------------------------------------------------- discovery
def _chromium_exe(key: str) -> str | None:
    la = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    cands = {
        "brave": [
            os.path.join(la, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            os.path.join(pf, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            os.path.join(pf86, r"BraveSoftware\Brave-Browser\Application\brave.exe"),
            "brave.exe",
        ],
        "chrome": [
            os.path.join(pf, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(pf86, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(la, r"Google\Chrome\Application\chrome.exe"),
            "chrome.exe",
        ],
        "edge": [
            os.path.join(pf86, r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(pf, r"Microsoft\Edge\Application\msedge.exe"),
            "msedge.exe",
        ],
    }.get(key, [])
    for c in cands:
        if os.path.sep in c:
            if os.path.exists(c):
                return c
        else:
            found = shutil.which(c)
            if found:
                return found
    return None


def default_browser_key() -> str:
    """The Windows default browser, when it is a Chromium one."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        ) as k:
            prog = str(winreg.QueryValueEx(k, "ProgId")[0]).lower()
        if "brave" in prog:
            return "brave"
        if "chrome" in prog:
            return "chrome"
        if "edge" in prog or "msedge" in prog:
            return "edge"
    except Exception:
        pass
    for key in ("brave", "chrome", "edge"):
        if _chromium_exe(key):
            return key
    return "brave"


def _normalize_key(browser: str) -> str:
    b = " ".join(str(browser or "").strip().lower().split())
    if not b or b in ("default", "default browser", "the browser", "my browser", "browser"):
        key = default_browser_key()
    else:
        key = _BROWSER_NAMES.get(b, b)
    if key not in _OFFSETS:  # Firefox etc. are not CDP-controllable: use the default Chromium
        d = default_browser_key()
        key = d if d in _OFFSETS else next((k for k in ("brave", "chrome", "edge") if _chromium_exe(k)), "chrome")
    return key


def _short(url, n: int = 110) -> str:
    u = str(url or "")
    return u if len(u) <= n else u[: n - 1] + "…"


def _http_raw(port: int, path: str, timeout: float = 1.0) -> str:
    url = f"http://127.0.0.1:{port}{path}"
    with _PROXYLESS.open(url, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# --------------------------------------------------------------------------- CDP socket
class _CDP:
    """One short-lived DevTools websocket connection (page or browser target)."""

    def __init__(self, ws_url: str, timeout: float = 20.0):
        self.ws_url = ws_url
        self.timeout = timeout
        self.ws = None
        self._id = 0
        last_exc = None
        for attempt in range(3):
            try:
                self.ws = websocket.create_connection(
                    ws_url, timeout=timeout, suppress_origin=True, enable_multithread=True
                )
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                time.sleep(0.25 * (attempt + 1))
        if self.ws is None:
            raise BrowserError(f"couldn't connect to browser debugging socket: {last_exc}")

    def send(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        mid = self._id
        wait = float(timeout or self.timeout)
        self.ws.settimeout(wait)
        deadline = time.monotonic() + wait
        try:
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            while time.monotonic() < deadline:
                raw = self.ws.recv()
                if not raw:
                    continue
                msg = json.loads(raw)
                if msg.get("id") != mid:
                    continue  # an event or a stale reply
                if "error" in msg:
                    err = msg["error"]
                    raise BrowserError(f"{method}: {err.get('message') if isinstance(err, dict) else err}")
                return msg.get("result") or {}
        except BrowserError:
            raise
        except websocket.WebSocketTimeoutException as exc:
            raise BrowserError(f"{method} timed out") from exc
        except Exception as exc:  # noqa: BLE001
            raise BrowserError(f"{method} failed: {exc}") from exc
        raise BrowserError(f"{method} timed out")

    def evaluate(self, expr: str, timeout: float = 15.0, user_gesture: bool = True):
        res = self.send(
            "Runtime.evaluate",
            {
                "expression": expr,
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": bool(user_gesture),
            },
            timeout=timeout,
        )
        if res.get("exceptionDetails"):
            d = res["exceptionDetails"]
            text = (d.get("exception") or {}).get("description") or d.get("text") or "JavaScript error"
            raise BrowserError(text)
        return (res.get("result") or {}).get("value")

    def close(self):
        try:
            if self.ws is not None:
                self.ws.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- page scripts
_INFO_JS = "({title: document.title, href: location.href, rs: document.readyState, to: performance.timeOrigin})"

_STATE_JS = r"""
(() => {
  const v = document.querySelector('video');
  const player = document.querySelector('#movie_player');
  const ad = !!(player && player.classList.contains('ad-showing'));
  const skip = document.querySelector('.ytp-skip-ad-button');
  const skipVisible = !!(skip && skip.offsetParent !== null);
  const p = v ? v.getBoundingClientRect() : null;
  return {
    hasVideo: !!v,
    paused: v ? !!v.paused : null,
    t: v ? v.currentTime : 0,
    ad: ad,
    skip: skipVisible,
    playing: !!(v && !v.paused && !v.ended && v.readyState >= 2),
    title: (document.title || '').replace(/\s*-\s*YouTube\s*$/, '').trim(),
    page_title: document.title || '',
    href: location.href,
    vx: p ? p.left + p.width / 2 : 0,
    vy: p ? p.top + Math.min(p.height / 2, 220) : 0
  };
})()
"""

# Video playback state used by pause/resume/seek (distinguishes paused, ended and ads).
_VIDEO_STATE_JS = r"""
(() => {
  const v = document.querySelector('video');
  if (!v) return {ok: false, reason: 'no video element on this page'};
  const player = document.querySelector('#movie_player');
  const ad = !!(player && player.classList.contains('ad-showing'));
  const r = v.getBoundingClientRect();
  const paused = !!v.paused;
  return {
    ok: true,
    paused: paused,
    ended: !!v.ended,
    t: Number.isFinite(v.currentTime) ? v.currentTime : 0,
    duration: Number.isFinite(v.duration) ? v.duration : 0,
    rs: v.readyState,
    muted: !!v.muted,
    ad: ad,
    playing: !paused && !v.ended && v.readyState >= 2,
    title: (document.title || '').replace(/\s*-\s*YouTube\s*$/, '').trim(),
    page_title: document.title || '',
    href: location.href,
    vx: r.width > 2 ? r.left + r.width / 2 : 0,
    vy: r.height > 2 ? r.top + Math.min(r.height / 2, 220) : 0
  };
})()
"""

_VIDEO_PLAY_JS = r"""
(() => {
  const v = document.querySelector('video');
  if (!v) return 'none';
  try { v.muted = false; } catch (e) {}
  try { if (v.ended) v.currentTime = 0; } catch (e) {}
  try { const p = v.play(); if (p && p.catch) p.catch(() => {}); } catch (e) {}
  return 'tried';
})()
"""

# Words that say nothing about WHICH video is wanted ("play the video", "on YouTube"...).
_Q_NOISE = {
    "play", "watch", "open", "put", "on", "youtube", "yt", "video", "videos", "the", "a", "an",
    "me", "please", "this", "that", "it", "again", "now", "for", "of", "in", "to", "and", "or",
    "with", "some", "my", "i", "want", "would", "like", "can", "you", "us", "lets", "let", "s",
    "just", "start", "resume", "continue", "current", "one", "same",
}


def _query_tokens(text) -> set:
    return {t for t in re.findall(r"[a-z0-9]+", str(text or "").lower()) if t not in _Q_NOISE}


def _same_video(query: str, title: str) -> bool:
    """True when `query` clearly refers to the video with `title` (already open)."""
    tt = set(re.findall(r"[a-z0-9]+", str(title or "").lower()))
    if not tt:
        return False
    qt = _query_tokens(query)
    if not qt:
        return True  # generic "play the video" while a video page is open = resume that video
    if len(qt) == 1:
        tok = next(iter(qt))
        return len(tok) >= 3 and tok in tt
    inter = qt & tt
    return len(inter) >= max(1, math.ceil(len(qt) * 0.6))


_CANDIDATES_JS = r"""
(() => {
  const out = [];
  const seen = new Set();
  const add = (a, fallbackTitle) => {
    if (!a || !a.href || !a.href.includes('/watch')) return;
    let vid = '';
    try { vid = new URL(a.href, location.href).searchParams.get('v') || a.href; } catch (e) { vid = a.href; }
    if (seen.has(vid)) return;
    const title = (a.getAttribute('title') || a.getAttribute('aria-label') || a.innerText || a.textContent || fallbackTitle || '').replace(/\s+/g, ' ').trim();
    if (!title || title.length < 2) return;
    seen.add(vid);
    out.push({title: title.slice(0, 180), href: a.href});
  };
  // 1) Classic search / results / watch selectors
  for (const n of document.querySelectorAll('ytd-video-renderer, ytd-rich-item-renderer, ytd-grid-video-renderer')) {
    const a = n.querySelector('a#video-title, a#video-title-link');
    if (a) add(a, '');
    if (out.length >= 12) return out;
  }
  // 2) Modern YouTube homepage (yt-lockup-view-model)
  if (!out.length) {
    for (const card of document.querySelectorAll('yt-lockup-view-model, ytd-rich-item-renderer')) {
      const a = card.querySelector('a.yt-lockup-metadata-view-model__title[href*="/watch"], h3 a[href*="/watch"], a[href*="/watch"][title], a[href*="/watch"]');
      if (!a) continue;
      const r = a.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) continue;
      const h = card.querySelector('h3, [role="heading"]');
      add(a, h ? (h.innerText || h.textContent || '') : '');
      if (out.length >= 12) break;
    }
  }
  return out;
})()
"""

_FIND_JS = r"""
function(target) {
  const raw = String(target || '').trim();
  const q = raw.replace(/\s+/g, ' ').toLowerCase();
  // "first video", "second result", "second video by ..." on a YouTube homepage or search page
  const ord = q.match(/^(?:the\s+)?(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|top)\s+(?:youtube\s+)?(?:video|result|video result|one)\b/);
  if (ord) {
    const idx = {first: 0, '1st': 0, top: 0, second: 1, '2nd': 1, third: 2, '3rd': 2, fourth: 3, '4th': 3, fifth: 4, '5th': 4}[ord[1]];
    const seen = new Set();
    const collect = (nodes) => {
      const arr = [];
      for (const a of nodes) {
        if (!a || !a.href || !a.href.includes('/watch')) continue;
        const r = a.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        let vid = '';
        try { vid = new URL(a.href, location.href).searchParams.get('v') || a.href; } catch (e) { vid = a.href; }
        if (seen.has(vid)) continue;
        const label = (a.getAttribute('title') || a.getAttribute('aria-label') || a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim();
        if (!label || label.length < 2) continue;
        seen.add(vid);
        arr.push({a, label});
      }
      return arr;
    };
    let items = collect(document.querySelectorAll('a#video-title, a#video-title-link'));
    if (!items.length) {
      items = collect(document.querySelectorAll('yt-lockup-view-model a.yt-lockup-metadata-view-model__title[href*="/watch"], ytd-rich-item-renderer h3 a[href*="/watch"], ytd-rich-item-renderer a[href*="/watch"], yt-lockup-view-model a[href*="/watch"]'));
    }
    const pick = items[idx];
    if (!pick) return {ok: false, reason: 'only ' + items.length + ' video results found on this page'};
    pick.a.scrollIntoView({block: 'center', inline: 'nearest'});
    const r = pick.a.getBoundingClientRect();
    return {ok: true, text: pick.label.slice(0, 140), tag: 'YOUTUBE_VIDEO', x: r.left + r.width / 2, y: r.top + r.height / 2};
  }
  // CSS selector when it looks like one
  let el = null;
  let how = 'selector';
  try { if (/[#.\[\]>:]/.test(raw)) el = document.querySelector(raw); } catch (e) { el = null; }
  if (!el) {
    how = 'text';
    const sel = 'a, button, [role="button"], [role="link"], [role="tab"], [role="option"], [role="menuitem"], input[type="submit"], input[type="button"], summary, yt-icon-button, tp-yt-paper-item, [aria-label], [title]';
    const els = Array.from(document.querySelectorAll(sel));
    const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
    let best = null;
    let bestScore = -1;
    for (const cand of els) {
      const st = getComputedStyle(cand);
      if (st.display === 'none' || st.visibility === 'hidden') continue;
      const r = cand.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) continue;
      const txt = norm(cand.innerText || cand.textContent || '');
      const aria = norm(cand.getAttribute('aria-label') || cand.getAttribute('title') || '');
      let score = -1;
      if (txt === q || aria === q) score = 100;
      else if (txt.startsWith(q) || aria.startsWith(q)) score = 84 - Math.min(18, Math.abs(txt.length - q.length));
      else if (txt.includes(q) || aria.includes(q)) score = 64 - Math.min(18, Math.abs((txt || aria).length - q.length) / 2);
      if (score < 0) continue;
      if (r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth) score += 6;
      if (cand.tagName === 'A' || cand.tagName === 'BUTTON' || cand.getAttribute('role') === 'button') score += 4;
      if (score > bestScore) { bestScore = score; best = cand; }
    }
    if (best) el = best;
  }
  if (!el) return {ok: false, reason: 'no visible element matches ' + JSON.stringify(raw)};
  el.scrollIntoView({block: 'center', inline: 'center'});
  const info = el.getBoundingClientRect();
  if (info.width < 1 || info.height < 1) return {ok: false, reason: 'element is hidden'};
  const label = (el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 140);
  return {ok: true, text: label, tag: el.tagName, how: how, x: info.left + info.width / 2, y: info.top + info.height / 2};
}
"""

_DISMISS_JS = r"""
(() => {
  const labels = ['reject all', 'accept all', 'i agree', 'accept', 'agree', 'allow all'];
  const btns = Array.from(document.querySelectorAll('button, [role="button"], a'));
  for (const want of labels) {
    for (const b of btns) {
      const r = b.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) continue;
      const t = (b.innerText || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().toLowerCase();
      if (t === want) { b.click(); return want; }
    }
  }
  return '';
})()
"""

_FOCUS_EDITABLE_JS = r"""
(() => {
  const editable = el => !!el && (el.isContentEditable || el.tagName === 'TEXTAREA' || el.tagName === 'INPUT');
  const label = el => (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || el.id || el.tagName).toString().slice(0, 60);
  let a = document.activeElement;
  if (editable(a)) return {ok: true, auto: false, label: label(a)};
  const cands = Array.from(document.querySelectorAll('input[type="search"], input[type="text"], input:not([type]), textarea, [contenteditable="true"]'));
  for (const el of cands) {
    if (el.disabled || el.readOnly) continue;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 8 || r.height < 8 || st.visibility === 'hidden' || st.display === 'none') continue;
    el.focus();
    try { if (el.select && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) el.select(); } catch (e) {}
    return {ok: true, auto: true, label: label(el)};
  }
  return {ok: false, reason: 'no text field is focused or visible'};
})()
"""


# --------------------------------------------------------------------------- key names
_SPECIAL_KEYS = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "escape": ("Escape", "Escape", 27, None),
    "esc": ("Escape", "Escape", 27, None),
    "tab": ("Tab", "Tab", 9, None),
    "space": (" ", "Space", 32, " "),
    "spacebar": (" ", "Space", 32, " "),
    "backspace": ("Backspace", "Backspace", 8, None),
    "delete": ("Delete", "Delete", 46, None),
    "del": ("Delete", "Delete", 46, None),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, None),
    "left": ("ArrowLeft", "ArrowLeft", 37, None),
    "arrowup": ("ArrowUp", "ArrowUp", 38, None),
    "up": ("ArrowUp", "ArrowUp", 38, None),
    "arrowright": ("ArrowRight", "ArrowRight", 39, None),
    "right": ("ArrowRight", "ArrowRight", 39, None),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, None),
    "down": ("ArrowDown", "ArrowDown", 40, None),
    "home": ("Home", "Home", 36, None),
    "end": ("End", "End", 35, None),
    "pageup": ("PageUp", "PageUp", 33, None),
    "pagedown": ("PageDown", "PageDown", 34, None),
    "insert": ("Insert", "Insert", 45, None),
    "f1": ("F1", "F1", 112, None),
    "f2": ("F2", "F2", 113, None),
    "f3": ("F3", "F3", 114, None),
    "f4": ("F4", "F4", 115, None),
    "f5": ("F5", "F5", 116, None),
    "f6": ("F6", "F6", 117, None),
    "f7": ("F7", "F7", 118, None),
    "f8": ("F8", "F8", 119, None),
    "f9": ("F9", "F9", 120, None),
    "f10": ("F10", "F10", 121, None),
    "f11": ("F11", "F11", 122, None),
    "f12": ("F12", "F12", 123, None),
    "slash": ("/", "Slash", 191, "/"),
}
_MODIFIER_BITS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "win": 4, "cmd": 4, "shift": 8}
_MODIFIER_KEYS = {
    "alt": ("Alt", "AltLeft", 18),
    "ctrl": ("Control", "ControlLeft", 17),
    "control": ("Control", "ControlLeft", 17),
    "meta": ("Meta", "MetaLeft", 91),
    "win": ("Meta", "MetaLeft", 91),
    "cmd": ("Meta", "MetaLeft", 91),
    "shift": ("Shift", "ShiftLeft", 16),
}


def _parse_combo(combo: str) -> tuple[list[str], str]:
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*|\s+", str(combo or "").strip()) if p.strip()]
    if not parts:
        raise BrowserError("no key was given")
    mods, main = [], None
    for p in parts:
        if p in _MODIFIER_BITS and (len(parts) > 1 or p in _MODIFIER_KEYS):
            mods.append(p)
        else:
            main = p
    if main is None:
        # e.g. just "alt" or "ctrl": treat the last one as the key itself
        main = mods.pop()
    return mods, main


def _key_desc(name: str) -> tuple[str, str, int, str | None]:
    if name in _SPECIAL_KEYS:
        return _SPECIAL_KEYS[name]
    if len(name) == 1:
        ch = name
        if "a" <= ch <= "z":
            return ch, "Key" + ch.upper(), ord(ch.upper()), ch
        if "0" <= ch <= "9":
            return ch, "Digit" + ch, ord(ch), ch
        if ch == " ":
            return " ", "Space", 32, " "
        return ch, "", 0, ch
    raise BrowserError(f"unknown key {name!r}")


def _dispatch_combo(c: _CDP, combo: str):
    mods, main = _parse_combo(combo)
    mask = 0
    for m in mods:
        key, code, vk = _MODIFIER_KEYS[m]
        mask |= _MODIFIER_BITS[m]
        c.send(
            "Input.dispatchKeyEvent",
            {"type": "rawKeyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": mask},
        )
    key, code, vk, text = _key_desc(main)
    # Printable characters only produce text when no ctrl/alt/meta modifier is held.
    emit_text = text if (text is not None and not (mask & (1 | 2 | 4))) else None
    down = {
        "type": "keyDown" if emit_text is not None else "rawKeyDown",
        "key": key,
        "code": code,
        "windowsVirtualKeyCode": vk,
        "nativeVirtualKeyCode": vk,
        "modifiers": mask,
    }
    if emit_text is not None:
        down["text"] = emit_text
        down["unmodifiedText"] = emit_text
    c.send("Input.dispatchKeyEvent", down)
    c.send(
        "Input.dispatchKeyEvent",
        {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": mask},
    )
    for m in reversed(mods):
        key2, code2, vk2 = _MODIFIER_KEYS[m]
        mask &= ~_MODIFIER_BITS[m]
        c.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": key2, "code": code2, "windowsVirtualKeyCode": vk2, "nativeVirtualKeyCode": vk2, "modifiers": mask},
        )


# --------------------------------------------------------------------------- browser manager
class Browser:
    def __init__(self, cfg: dict, log, root: Path | None = None):
        self.cfg = cfg
        self.log = log
        self.root = Path(root) if root else Path(__file__).resolve().parent.parent
        self.data = self.root / "data"
        self.base_port = int(cfg.get("cdp_port") or 9222)
        p = Path(str(cfg.get("browser_profile_dir") or (self.data / "browser-profile")))
        self.profile_base = p if p.is_absolute() else (self.root / p)
        self.state_file = self.data / "browser_state.json"
        self._lock = threading.RLock()

    # ------------------------------ process / port helpers
    def _port(self, key: str) -> int:
        return self.base_port + _OFFSETS[key]

    def _profile_dir(self, key: str) -> Path:
        return Path(f"{self.profile_base}-{key}")

    def _debug(self, port: int, timeout: float = 0.9) -> dict | None:
        try:
            return json.loads(_http_raw(port, "/json/version", timeout))
        except Exception:
            return None

    def _kill_profile_procs(self, profile: Path):
        try:
            import psutil
        except Exception:
            return
        needle = str(profile).replace("/", "\\").lower()
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (p.info.get("name") or "").lower()
                if name not in ("brave.exe", "chrome.exe", "msedge.exe"):
                    continue
                cmd = " ".join(p.info.get("cmdline") or []).replace("/", "\\").lower()
                if needle in cmd:
                    p.kill()
            except Exception:
                continue

    def _launch(self, key: str, timeout: float = 25.0) -> int:
        exe = _chromium_exe(key)
        if not exe:
            raise BrowserError(f"{key} isn't installed on this laptop")
        port = self._port(key)
        prof = self._profile_dir(key)
        prof.mkdir(parents=True, exist_ok=True)
        args = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={prof}",
            "--remote-allow-origins=*",
            "--no-first-run",
            "--no-default-browser-check",
            "--restore-last-session",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--start-maximized",
            "--disable-features=Translate",
        ]
        flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                close_fds=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise BrowserError(f"couldn't launch {key}: {exc}") from exc
        self.log(f"Browser: launched {key} with remote debugging on 127.0.0.1:{port} (profile {prof})")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._debug(port, 0.6):
                # give the first tab a moment to appear
                end = time.monotonic() + 5.0
                while time.monotonic() < end:
                    try:
                        if self._targets(port):
                            break
                    except Exception:
                        pass
                    time.sleep(0.25)
                return port
            time.sleep(0.3)
        raise BrowserError(f"{key} didn't open its debugging port {port}")

    def ensure(self, browser: str = "") -> tuple[str, int]:
        """Make sure the controlled browser for `browser` is running with debugging on."""
        with self._lock:
            key = _normalize_key(browser)
            port = self._port(key)
            if self._debug(port, 0.7):
                return key, port
            try:
                self._launch(key)
            except BrowserError:
                # A stale instance may hold the profile without the port; restart it once.
                self._kill_profile_procs(self._profile_dir(key))
                time.sleep(0.8)
                self._launch(key)
            self._focus_browser_window(key)
            return key, port

    # ------------------------------ window focus
    def _profile_pid(self, key: str) -> int | None:
        """PID of the main browser process running Jarvis's profile for `key`."""
        exe = os.path.basename(_chromium_exe(key) or "").lower()
        needle = str(self._profile_dir(key)).replace("/", "\\").lower()
        if not exe or not needle:
            return None
        try:
            import psutil
        except Exception:
            return None
        try:
            for p in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    if (p.info.get("name") or "").lower() != exe:
                        continue
                    cmd = " ".join(p.info.get("cmdline") or []).replace("/", "\\").lower()
                    if "--type=" in cmd or needle not in cmd:
                        continue
                    return int(p.pid)
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def _focus_browser_window(self, key: str) -> bool:
        """Raise the controlled browser window so input isn't throttled/occluded.

        Chromium marks a fully covered window as hidden and then throttles or
        stalls mouse/key CDP events, so bring Jarvis's window to the front before
        typing, clicking or scrolling.
        """
        pid = self._profile_pid(key)
        if not pid:
            return False
        try:
            import ctypes
            from ctypes import wintypes

            u = ctypes.windll.user32
            found: list[tuple[int, int]] = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def _enum(hwnd, _lp):
                try:
                    p = wintypes.DWORD()
                    u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                    if p.value == pid and u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd) > 0:
                        r = wintypes.RECT()
                        u.GetWindowRect(hwnd, ctypes.byref(r))
                        area = max(0, r.right - r.left) * max(0, r.bottom - r.top)
                        if area > 20000:
                            found.append((area, int(hwnd)))
                except Exception:
                    pass
                return True

            u.EnumWindows(_enum, 0)
            if not found:
                return False
            hwnd = max(found)[1]
            if u.IsIconic(hwnd):
                u.ShowWindow(hwnd, 9)  # SW_RESTORE
                time.sleep(0.2)
            if u.GetForegroundWindow() != hwnd:
                # Tap Alt so the foreground lock lets a background process raise its window.
                u.keybd_event(0x12, 0, 0, 0)
                u.SetForegroundWindow(hwnd)
                u.keybd_event(0x12, 0, 2, 0)
                u.BringWindowToTop(hwnd)
                time.sleep(0.25)
            if u.GetForegroundWindow() != hwnd:
                # Minimize + restore is the reliable fallback for raising a window.
                u.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                time.sleep(0.18)
                u.ShowWindow(hwnd, 9)  # SW_RESTORE
                time.sleep(0.3)
                u.SetForegroundWindow(hwnd)
                time.sleep(0.2)
            ok = u.GetForegroundWindow() == hwnd
            if not ok:
                self.log(f"Browser: couldn't raise the {key} window; input may be throttled")
            return ok
        except Exception as exc:  # noqa: BLE001
            self.log(f"Browser: focus failed: {exc}")
            return False

    def _targets(self, port: int) -> list[dict]:
        arr = json.loads(_http_raw(port, "/json/list", 2.0))
        return [t for t in arr if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]

    def _browser_send(self, port: int, method: str, params: dict | None = None) -> dict:
        info = self._debug(port, 2.0)
        if not info or not info.get("webSocketDebuggerUrl"):
            raise BrowserError("browser debugging endpoint is not available")
        c = _CDP(info["webSocketDebuggerUrl"], timeout=6.0)
        try:
            return c.send(method, params, timeout=6.0)
        finally:
            c.close()

    # ------------------------------ state
    def _load_state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _remember(self, key: str, target_id: str | None, url: str | None = None):
        st = self._load_state()
        changed = False
        if target_id and st.get(f"last_{key}") != target_id:
            st[f"last_{key}"] = target_id
            changed = True
        if url and st.get(f"url_{key}") != url:
            st[f"url_{key}"] = url
            changed = True
        if not changed:
            return
        try:
            self.state_file.write_text(json.dumps(st), encoding="utf-8")
        except Exception:
            pass

    # ------------------------------ target helpers
    def _probe_target(self, target: dict) -> dict:
        try:
            c = _CDP(target["webSocketDebuggerUrl"], timeout=1.5)
        except Exception:
            return {}
        try:
            return (
                c.evaluate(
                    "({v: document.visibilityState, f: document.hasFocus(), href: location.href, title: document.title})",
                    timeout=1.5,
                    user_gesture=False,
                )
                or {}
            )
        except Exception:
            return {}
        finally:
            c.close()

    def _active_target(self, port: int, key: str, targets: list[dict] | None = None) -> dict:
        ts = targets if targets is not None else self._targets(port)
        if not ts:
            raise BrowserError("no browser tabs are open")
        visible: list[dict] = []
        for t in ts[:10]:
            info = self._probe_target(t)
            if info.get("f") and info.get("v", "visible") == "visible":
                self._remember(key, t.get("id"), info.get("href"))
                return t
            if info.get("v") == "visible":
                visible.append(t)
        if visible:
            self._remember(key, visible[0].get("id"))
            return visible[0]
        last = self._load_state().get(f"last_{key}")
        for t in ts:
            if t.get("id") == last:
                return t
        return ts[0]

    def _info(self, c: _CDP) -> dict:
        try:
            return c.evaluate(_INFO_JS, timeout=2.5, user_gesture=False) or {}
        except Exception:
            return {}

    def _wait_ready(
        self, c: _CDP, old_url: str | None = None, timeout: float = 18.0, old_origin: float | None = None
    ) -> dict:
        """Wait for the NEW page to finish loading.

        With `old_origin` (performance.timeOrigin of the previous document) any
        real navigation is detected even when the URL stays the same, so
        re-opening the current page never waits for the full timeout.
        """
        deadline = time.monotonic() + timeout
        stable_since = None
        info: dict = {}
        while time.monotonic() < deadline:
            try:
                info = c.evaluate(_INFO_JS, timeout=2.5, user_gesture=False) or {}
            except Exception:
                time.sleep(0.25)
                continue
            href = info.get("href") or ""
            if old_origin is not None:
                try:
                    fresh = abs(float(info.get("to") or 0) - float(old_origin)) > 1.0
                except Exception:
                    fresh = True
            else:
                fresh = old_url is None or href != old_url
            if fresh and info.get("rs") == "complete":
                if stable_since is None:
                    stable_since = time.monotonic()
                if time.monotonic() - stable_since >= 0.35:
                    return info
            else:
                stable_since = None
            time.sleep(0.2)
        return info

    def _mouse_click(self, c: _CDP, x: float, y: float, button: str = "left", count: int = 1):
        c.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0})
        for i in range(max(1, count)):
            c.send(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": x, "y": y, "button": button, "buttons": 1, "clickCount": i + 1},
            )
            time.sleep(0.04)
            c.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": x, "y": y, "button": button, "buttons": 0, "clickCount": i + 1},
            )
            time.sleep(0.06)

    # ------------------------------ navigation
    def _navigate_locked(self, key: str, port: int, url: str, new_tab: bool = False, timeout: float = 22.0) -> dict:
        self._focus_browser_window(key)
        if new_tab:
            res = self._browser_send(port, "Target.createTarget", {"url": "about:blank", "newWindow": False})
            tid = res.get("targetId")
            target = None
            end = time.monotonic() + 4.0
            while time.monotonic() < end and not target:
                target = next((t for t in self._targets(port) if t.get("id") == tid), None)
                if not target:
                    time.sleep(0.15)
            if target is None:
                raise BrowserError("the new tab didn't open")
            self._browser_send(port, "Target.activateTarget", {"targetId": tid})
            c = _CDP(target["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                old_to = c.evaluate("performance.timeOrigin", timeout=2.5, user_gesture=False)
                c.send("Page.navigate", {"url": url})
                info = self._wait_ready(c, timeout=timeout, old_origin=old_to)
            finally:
                c.close()
        else:
            target = self._active_target(port, key)
            c = _CDP(target["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                old = c.evaluate("location.href", timeout=2.5, user_gesture=False) or ""
                old_to = c.evaluate("performance.timeOrigin", timeout=2.5, user_gesture=False)
                nav = c.send("Page.navigate", {"url": url})
                if nav.get("errorText"):
                    raise BrowserError(f"couldn't open {url}: {nav['errorText']}")
                if "loaderId" in nav:
                    # cross-document navigation: wait for the new document to finish
                    info = self._wait_ready(c, old_url=old, timeout=timeout, old_origin=old_to)
                else:
                    # same-document navigation (e.g. #hash) or download: nothing to load
                    end = time.monotonic() + 1.5
                    while time.monotonic() < end:
                        info = self._info(c)
                        if info.get("rs") == "complete":
                            break
                        time.sleep(0.15)
                    if not info:
                        info = self._info(c)
            finally:
                c.close()
        href = info.get("href") or url
        self._remember(key, target.get("id"), href)
        return {"title": info.get("title") or "", "url": href, "browser": key, "new_tab": bool(new_tab)}

    def navigate(self, url: str, browser: str = "", new_tab: bool = False) -> dict:
        with self._lock:
            key, port = self.ensure(browser)
            return self._navigate_locked(key, port, url, new_tab=new_tab)

    def search(self, query: str, site: str = "", browser: str = "") -> dict:
        q = " ".join(str(query or "").split())
        if not q:
            raise BrowserError("no search query was given")
        low = (site or "").strip().lower()
        if low in ("youtube", "yt"):
            return self.navigate("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q), browser)
        if low in ("google", "g", "web", ""):
            return self.navigate("https://www.google.com/search?q=" + urllib.parse.quote_plus(q), browser)
        if low in ("amazon", "amazon.in"):
            return self.navigate("https://www.amazon.in/s?k=" + urllib.parse.quote_plus(q), browser)
        return self.navigate("https://www.google.com/search?q=" + urllib.parse.quote_plus(f"site:{low} {q}"), browser)

    # ------------------------------ YouTube
    def _dismiss_consent(self, c: _CDP) -> str:
        try:
            return str(c.evaluate(_DISMISS_JS, timeout=3.0, user_gesture=True) or "")
        except Exception:
            return ""

    def _wait_youtube_results(self, c: _CDP, timeout: float = 14.0) -> list[dict]:
        end = time.monotonic() + timeout
        consent_tries = 0
        while time.monotonic() < end:
            try:
                href = c.evaluate("location.href", timeout=2.0, user_gesture=False) or ""
            except Exception:
                href = ""
            if ("consent." in href or "/consent" in href) and consent_tries < 3:
                consent_tries += 1
                self._dismiss_consent(c)
                time.sleep(1.0)
                continue
            if consent_tries < 3:
                try:
                    if c.evaluate(
                        "!!document.querySelector('ytd-consent-bump-v2-lightbox, form[action*=consent]')",
                        timeout=2.0,
                        user_gesture=False,
                    ):
                        consent_tries += 1
                        self._dismiss_consent(c)
                        time.sleep(1.0)
                        continue
                except Exception:
                    pass
            try:
                cands = c.evaluate(_CANDIDATES_JS, timeout=4.0, user_gesture=False) or []
            except Exception:
                cands = []
            if cands:
                return cands
            time.sleep(0.5)
        return []

    def _click_youtube_candidate(self, c: _CDP, cand: dict) -> bool:
        js = r"""
(() => {
  const href = %s;
  const anchors = Array.from(document.querySelectorAll('a#video-title, a#video-title-link'));
  const a = anchors.find(x => x.href === href) || anchors[0];
  if (!a) return null;
  a.scrollIntoView({block: 'center', inline: 'nearest'});
  const r = a.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return null;
  return {x: r.left + r.width / 2, y: r.top + r.height / 2};
})()
""" % json.dumps(cand.get("href") or "")
        pos = c.evaluate(js, timeout=4.0, user_gesture=False)
        if not pos:
            return False
        try:
            self._mouse_click(c, float(pos["x"]), float(pos["y"]))
            return True
        except Exception:
            return False

    def _ensure_youtube_playing(self, c: _CDP, timeout: float = 22.0) -> dict:
        end = time.monotonic() + timeout
        last: dict = {}
        attempts = 0
        while time.monotonic() < end:
            try:
                href = c.evaluate("location.href", timeout=2.0, user_gesture=False) or ""
            except Exception:
                href = ""
            if ("consent." in href or "/consent" in href) and attempts < 5:
                attempts += 1
                self._dismiss_consent(c)
                time.sleep(0.9)
                continue
            try:
                st = c.evaluate(_STATE_JS, timeout=3.0, user_gesture=False) or {}
            except Exception:
                time.sleep(0.3)
                continue
            last = st
            if not st.get("hasVideo"):
                time.sleep(0.4)
                continue
            if st.get("ad"):
                if st.get("skip") and attempts < 3:
                    attempts += 1
                    try:
                        c.evaluate("(() => { const b = document.querySelector('.ytp-skip-ad-button'); if (b) b.click(); })()", timeout=2.0)
                    except Exception:
                        pass
                time.sleep(0.6)
                continue
            if st.get("playing"):
                return {"playing": True, "title": st.get("title"), "page_title": st.get("page_title"), "ad": False}
            if attempts < 4:
                attempts += 1
                # 1) HTMLMediaElement.play() marked as a user gesture
                try:
                    c.evaluate(
                        "(() => { const v = document.querySelector('video'); if (!v) return 'none'; try { v.muted = false; } catch (e) {} const p = v.play(); if (p && p.catch) p.catch(() => {}); return 'tried'; })()",
                        timeout=4.0,
                        user_gesture=True,
                    )
                except Exception:
                    pass
                time.sleep(0.9)
                st2 = c.evaluate(_STATE_JS, timeout=3.0, user_gesture=False) or {}
                last = st2
                if st2.get("playing"):
                    return {"playing": True, "title": st2.get("title"), "page_title": st2.get("page_title"), "ad": bool(st2.get("ad"))}
                # 2) a real mouse click on the player starts playback even when autoplay is blocked
                try:
                    vx, vy = float(st2.get("vx") or 0), float(st2.get("vy") or 0)
                    if vx > 0 and vy > 0:
                        self._mouse_click(c, vx, vy)
                except Exception:
                    pass
                time.sleep(1.0)
                st3 = c.evaluate(_STATE_JS, timeout=3.0, user_gesture=False) or {}
                last = st3
                if st3.get("playing"):
                    return {"playing": True, "title": st3.get("title"), "page_title": st3.get("page_title"), "ad": bool(st3.get("ad"))}
            else:
                time.sleep(0.6)
        reason = "the video stayed paused"
        if last.get("ad"):
            reason = "an ad is still playing"
        elif not last.get("hasVideo"):
            reason = "no video element appeared"
        return {"playing": bool(last.get("playing")), "title": last.get("title") or "", "page_title": last.get("page_title") or "", "reason": reason}

    def _play_youtube_locked(self, key: str, port: int, q: str, timeout: float = 22.0) -> str:
        # direct video URL: just open it and start playback
        if re.match(r"^https?://", q, re.I) and "youtube.com" in q.lower():
            info = self._navigate_locked(key, port, q)
            target = self._active_target(port, key)
            c = _CDP(target["webSocketDebuggerUrl"])
            try:
                self._wait_ready(c, old_url=None, timeout=12.0)
                st = self._ensure_youtube_playing(c, timeout=timeout)
            finally:
                c.close()
            title = st.get("title") or info.get("title") or q
            if st.get("playing"):
                return f"Playing {title!r} on YouTube."
            return f"Opened {title!r} on YouTube, but playback didn't start ({st.get('reason') or 'paused'})."

        results_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
        info = self._navigate_locked(key, port, results_url)
        target = self._active_target(port, key)
        c = _CDP(target["webSocketDebuggerUrl"])
        try:
            cands = self._wait_youtube_results(c, timeout=15.0)
            if not cands:
                return (
                    f"Opened YouTube search for {q!r} in the existing tab, but no video results appeared "
                    f"(page: {info.get('title')!r}, {info.get('url')})."
                )
            pick = cands[0]
            clicked = self._click_youtube_candidate(c, pick)
            if not clicked:
                c.send("Page.navigate", {"url": pick["href"]})
                self._wait_ready(c, old_url=results_url, timeout=15.0)
            else:
                end = time.monotonic() + 7.0
                while time.monotonic() < end:
                    href = c.evaluate("location.href", timeout=2.0, user_gesture=False) or ""
                    if "/watch" in href:
                        break
                    time.sleep(0.25)
                self._wait_ready(c, old_url=results_url, timeout=12.0)
            st = self._ensure_youtube_playing(c, timeout=timeout)
            title = st.get("title") or pick.get("title") or ""
            page_url = st.get("href") or ""
            if "/watch" not in page_url:
                page_url = c.evaluate("location.href", timeout=2.0, user_gesture=False) or ""
            if "/watch" not in page_url:
                return (
                    f"YouTube search for {q!r} is open in the existing tab with results "
                    f"(top: {pick.get('title')!r}) but clicking it didn't open the video; page is {str(st.get('page_title') or info.get('title'))!r}."
                )
            if st.get("playing"):
                return f"Playing {title!r} on YouTube (in the existing tab)."
            return f"Opened the YouTube video {title!r} in the existing tab, but playback didn't start ({st.get('reason') or 'paused'})."
        finally:
            c.close()

    # ------------------------------ video playback (pause / resume / seek)
    def _video_state(self, c: _CDP) -> dict:
        try:
            return c.evaluate(_VIDEO_STATE_JS, timeout=3.0, user_gesture=False) or {}
        except Exception:
            return {}

    @staticmethod
    def _video_fmt(t) -> str:
        try:
            s = max(0, int(float(t or 0)))
        except Exception:
            s = 0
        return f"{s // 60}:{s % 60:02d}"

    def _video_pause(self, c: _CDP) -> str:
        st = self._video_state(c)
        if not st.get("ok"):
            return "There's no video on the current page to pause."
        title = st.get("title") or "the video"
        if st.get("paused"):
            return f"The video {title!r} is already paused at {self._video_fmt(st.get('t'))}."
        try:
            c.evaluate(
                "(() => { const v = document.querySelector('video'); if (v && !v.paused) v.pause(); return true; })()",
                timeout=4.0,
                user_gesture=True,
            )
        except Exception:
            pass
        time.sleep(0.3)
        st2 = self._video_state(c) or st
        if st2.get("paused"):
            return f"Paused {title!r} at {self._video_fmt(st2.get('t'))}."
        return f"Tried to pause {title!r}, but it is still playing."

    def _video_resume(self, c: _CDP, quiet_if_playing: bool = False) -> str:
        st = self._video_state(c)
        if not st.get("ok"):
            return "There's no video on the current page to play."
        title = st.get("title") or "the video"
        if st.get("playing"):
            if quiet_if_playing:
                return f"{title!r} is already playing in the existing tab (at {self._video_fmt(st.get('t'))}); left it running."
            return f"The video {title!r} is already playing at {self._video_fmt(st.get('t'))}."
        # 1) HTMLMediaElement.play() flagged as a user gesture
        try:
            c.evaluate(_VIDEO_PLAY_JS, timeout=4.0, user_gesture=True)
        except Exception:
            pass
        end = time.monotonic() + 2.2
        while time.monotonic() < end:
            time.sleep(0.2)
            st = self._video_state(c) or st
            if st.get("playing"):
                return f"Resumed {title!r} from {self._video_fmt(st.get('t'))}."
        # 2) a real mouse click on the player starts playback even when autoplay is blocked
        try:
            vx, vy = float(st.get("vx") or 0), float(st.get("vy") or 0)
            if vx > 0 and vy > 0:
                self._mouse_click(c, vx, vy)
        except Exception:
            pass
        time.sleep(0.9)
        st = self._video_state(c) or st
        if st.get("playing"):
            return f"Resumed {title!r} from {self._video_fmt(st.get('t'))}."
        reason = "an ad is showing" if st.get("ad") else "it stayed paused"
        return f"Tried to resume {title!r}, but playback didn't start ({reason})."

    def _video_toggle(self, c: _CDP) -> str:
        st = self._video_state(c)
        if not st.get("ok"):
            return "There's no video on the current page to play or pause."
        if st.get("paused") or st.get("ended"):
            return self._video_resume(c)
        return self._video_pause(c)

    def _video_seek(self, c: _CDP, delta: float) -> str:
        st = self._video_state(c)
        if not st.get("ok"):
            return "There's no video on the current page to skip through."
        title = st.get("title") or "the video"
        dur = float(st.get("duration") or 0)
        target = max(0.0, float(st.get("t") or 0) + float(delta))
        if dur > 0:
            target = min(target, max(0.0, dur - 0.25))
        try:
            c.evaluate(
                f"(() => {{ const v = document.querySelector('video'); if (!v) return 0; try {{ v.currentTime = {target:.2f}; }} catch (e) {{}} return 1; }})()",
                timeout=4.0,
                user_gesture=True,
            )
        except Exception:
            pass
        time.sleep(0.4)
        st2 = self._video_state(c) or st
        word = "forward" if delta >= 0 else "back"
        return f"Jumped {word} {abs(int(delta))} seconds to {self._video_fmt(st2.get('t'))} in {title!r}."

    def _video_skip(self, c: _CDP, forward: bool) -> str:
        """Click YouTube's next/previous button; '' when the page has no usable one."""
        st = self._video_state(c)
        if not st.get("ok"):
            return ""
        sel = ".ytp-next-button" if forward else ".ytp-prev-button"
        try:
            clicked = c.evaluate(
                f"(() => {{ const b = document.querySelector({json.dumps(sel)}); "
                "if (!b || b.disabled || b.getAttribute('aria-disabled') === 'true' || !b.offsetParent) return false; "
                "b.click(); return true; })()",
                timeout=4.0,
                user_gesture=True,
            )
        except Exception:
            clicked = False
        if not clicked:
            return ""
        time.sleep(0.9)
        st2 = self._video_state(c) or {}
        title = st2.get("title") or ""
        return f"{'Skipped to the next video' if forward else 'Went to the previous video'}: {title!r}."

    def video_control(self, action: str, value: str = "", browser: str = "") -> str:
        """Pause / resume / toggle / seek the video in the current tab (no page reload)."""
        raw = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
        act = raw
        if raw in ("play", "resume", "unpause", "continue", "continue_playing", "play_video", "resume_video"):
            act = "resume"
        elif raw in ("pause", "pause_video", "pause_playback"):
            act = "pause"
        elif raw in ("toggle", "toggle_play", "toggle_video", "toggle_playback", "play_pause"):
            act = "toggle"
        elif raw in ("seek", "jump", "jump_forward", "jump_back", "skip"):
            act = "seek"
        elif raw in ("next", "next_video", "skip_next"):
            act = "next"
        elif raw in ("previous", "prev", "previous_video"):
            act = "previous"
        if act not in ("resume", "pause", "toggle", "seek", "next", "previous"):
            return (
                f"Unknown video action {action!r}. Use pause, resume, toggle_play, seek, next or previous."
            )
        seek_delta = 0.0
        if act == "seek":
            try:
                seek_delta = float(str(value if value not in (None, "") else "10").strip())
            except Exception:
                return f"Seek needs a number of seconds to jump, like 10 or -10 (got {value!r})."
            if raw in ("jump_forward",):
                seek_delta = abs(seek_delta)
            elif raw in ("jump_back",):
                seek_delta = -abs(seek_delta)
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                if act == "pause":
                    return self._video_pause(c)
                if act == "resume":
                    return self._video_resume(c)
                if act == "toggle":
                    return self._video_toggle(c)
                if act == "seek":
                    return self._video_seek(c, seek_delta)
                res = self._video_skip(c, act == "next")
                if res:
                    return res
                return f"There's no working {'next' if act == 'next' else 'previous'} control on the current page."
            finally:
                c.close()

    def media_control(self, action: str) -> str | None:
        """Use the current tab's video for a media key action when it is a YouTube video.

        Returns None when the Jarvis browser isn't running or the active tab has
        no YouTube video, so the caller can fall back to the system media key.
        """
        key = _normalize_key("")
        port = self._port(key)
        if not self._debug(port, 0.5):
            return None
        with self._lock:
            try:
                ts = self._targets(port)
                if not ts:
                    return None
                tab = self._active_target(port, key, ts)
                c = _CDP(tab["webSocketDebuggerUrl"])
            except Exception:
                return None
            try:
                st = self._video_state(c)
                href = st.get("href") or ""
                if not st.get("ok") or "youtube.com/watch" not in href:
                    return None
                self._focus_browser_window(key)
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                if action == "play_pause":
                    return self._video_toggle(c)
                if action in ("pause", "stop"):
                    return self._video_pause(c)
                if action == "resume":
                    return self._video_resume(c)
                if action == "next":
                    return self._video_skip(c, True) or None
                if action == "previous":
                    return self._video_skip(c, False) or None
                return None
            finally:
                c.close()

    def _same_open_video(self, key: str, port: int, q: str) -> tuple[bool, dict]:
        """Is the YouTube video matching `q` already the one open in the active tab?"""
        try:
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
        except Exception:
            return False, {}
        try:
            st = self._video_state(c)
        finally:
            c.close()
        href = st.get("href") or ""
        if not st.get("ok") or "youtube.com/watch" not in href:
            return False, st
        return _same_video(q, st.get("title") or ""), st

    _ORDINAL_Q = re.compile(
        r"^(?:the\s+)?(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|top)\s+(?:youtube\s+)?(?:video|result|video result|one)$",
        re.I,
    )

    def play_youtube(self, query: str, browser: str = "") -> str:
        q = " ".join(str(query or "").split())
        if not q:
            return "No video title or search phrase was given."
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            if self._ORDINAL_Q.match(q):
                # "play the first video" means the first result on the YouTube page that is
                # already open, not a fresh search for the words "first video".
                tab = self._active_target(port, key)
                c = _CDP(tab["webSocketDebuggerUrl"])
                try:
                    cands = c.evaluate(_CANDIDATES_JS, timeout=4.0, user_gesture=False) or []
                except Exception:
                    cands = []
                finally:
                    c.close()
                if not cands:
                    return (
                        f"There's no YouTube results list open in the current tab, so I can't tell which one is "
                        f"the {q!r}. Give me a video title to search for."
                    )
                return self.click(q, browser=browser)
            if not re.match(r"^https?://", q, re.I):
                # Already on (or paused on) the very same video? Just resume it - never
                # reload the page, which would restart the video from zero.
                same, st = self._same_open_video(key, port, q)
                if same:
                    tab = self._active_target(port, key)
                    c = _CDP(tab["webSocketDebuggerUrl"])
                    try:
                        try:
                            c.send("Page.bringToFront")
                        except Exception:
                            pass
                        return self._video_resume(c, quiet_if_playing=True)
                    finally:
                        c.close()
            return self._play_youtube_locked(key, port, q)

    # ------------------------------ page actions
    def click(self, target: str, browser: str = "") -> str:
        raw = str(target or "").strip()
        if not raw:
            return "No text or selector to click was given."
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                old = c.evaluate("location.href", timeout=2.5, user_gesture=False) or ""
                res = c.evaluate(f"({_FIND_JS})({json.dumps(raw)})", timeout=7.0, user_gesture=False)
                if not res or not res.get("ok"):
                    reason = (res or {}).get("reason") or "not found"
                    return f"Couldn't click {raw!r} on {self._info(c).get('title')!r}: {reason}."
                x, y = float(res.get("x") or 0), float(res.get("y") or 0)
                self._mouse_click(c, x, y)
                time.sleep(0.6)
                end = time.monotonic() + 8.0
                no_nav = time.monotonic() + 2.2  # in-page buttons (no navigation) return quickly
                info: dict = {}
                while time.monotonic() < end:
                    info = self._info(c)
                    href = info.get("href") or ""
                    if href != old and href:
                        if info.get("rs") == "complete":
                            break
                    elif time.monotonic() > no_nav:
                        break
                    time.sleep(0.25)
                info = info or self._info(c)
                href = info.get("href") or old
                clicked = res.get("text") or raw
                if "youtube.com/watch" in href:
                    self._wait_ready(c, old_url=old if href != old else None, timeout=10.0)
                    st = self._ensure_youtube_playing(c, timeout=16.0)
                    if st.get("playing"):
                        return f"Clicked {clicked!r}; now playing {st.get('title')!r} on YouTube."
                    return f"Clicked {clicked!r}; opened {st.get('title') or info.get('title')!r} on YouTube but it's paused ({st.get('reason') or 'autoplay blocked'})."
                self._remember(key, tab.get("id"), href)
                return f"Clicked {clicked!r}. Page is now {info.get('title')!r} ({_short(href)})."
            finally:
                c.close()

    def type_text(self, text: str, submit: bool = False, browser: str = "") -> str:
        value = str(text if text is not None else "")
        if not value:
            return "No text to type was given."
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                focus = c.evaluate(_FOCUS_EDITABLE_JS, timeout=4.0, user_gesture=True) or {}
                if not focus.get("ok"):
                    return f"Couldn't type: {focus.get('reason') or 'no text field is focused'}. Click the field first."
                c.send("Input.insertText", {"text": value})
                if submit:
                    time.sleep(0.15)
                    _dispatch_combo(c, "enter")
                time.sleep(0.45)
                info = self._info(c)
                where = f"{'focused ' + str(focus.get('label') or 'field') if focus.get('auto') else 'the focused field'}"
                action = f"Typed {value[:80]!r} into {where}" + (" and pressed Enter" if submit else "")
                return f"{action} on {info.get('title')!r} ({(info.get('href') or '')[:120]})."
            finally:
                c.close()

    def press(self, keys: str, browser: str = "") -> str:
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                _dispatch_combo(c, keys)
                time.sleep(0.45)
                info = self._info(c)
                return f"Pressed {keys}. Page is now {info.get('title')!r} ({_short(info.get('href'))})."
            finally:
                c.close()

    def scroll(self, amount: int = 600, browser: str = "") -> str:
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
                vp = c.evaluate("({w: innerWidth, h: innerHeight})", timeout=2.5, user_gesture=False) or {}
                x, y = float(vp.get("w") or 1000) / 2, float(vp.get("h") or 700) / 2
                delta = int(amount)
                c.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": delta},
                )
                time.sleep(0.5)
                info = c.evaluate("({y: scrollY, h: document.documentElement.scrollHeight, vh: innerHeight})", timeout=2.5, user_gesture=False) or {}
                direction = "down" if delta > 0 else "up"
                return f"Scrolled {direction} {abs(delta)} px (now at y={info.get('y')} of {info.get('h')}, viewport {info.get('vh')})."
            finally:
                c.close()

    def history(self, direction: str, browser: str = "") -> str:
        direction = "forward" if str(direction).lower().startswith("f") else "back"
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                old = c.evaluate("location.href", timeout=2.5, user_gesture=False) or ""
                old_to = c.evaluate("performance.timeOrigin", timeout=2.5, user_gesture=False)
                c.evaluate(f"history.{direction}()", timeout=3.0, user_gesture=True)
                time.sleep(0.4)
                info = self._wait_ready(c, old_url=old, timeout=7.0, old_origin=old_to) or {}
                if not info or info.get("href") == old:
                    info = self._info(c)
                self._remember(key, tab.get("id"), info.get("href"))
                return f"Went {direction}. Page is now {info.get('title')!r} ({_short(info.get('href'))})."
            finally:
                c.close()

    def refresh(self, browser: str = "") -> str:
        with self._lock:
            key, port = self.ensure(browser)
            self._focus_browser_window(key)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                old_to = c.evaluate("performance.timeOrigin", timeout=2.5, user_gesture=False)
                c.send("Page.reload", {"ignoreCache": False})
                time.sleep(0.4)
                info = self._wait_ready(c, timeout=16.0, old_origin=old_to) or {}
                return f"Refreshed {info.get('title')!r}."
            finally:
                c.close()

    def tabs(self, browser: str = "") -> str:
        with self._lock:
            key, port = self.ensure(browser)
            ts = self._targets(port)
            if not ts:
                return "No tabs are open in the browser."
            active = self._active_target(port, key, ts)
            lines = []
            for i, t in enumerate(ts, 1):
                mark = "*" if t.get("id") == active.get("id") else " "
                lines.append(f"{mark} {i}. {t.get('title') or '(untitled)'} — {_short(t.get('url'), 120)}")
            return f"Tabs in {key} ({len(ts)}, * = current):\n" + "\n".join(lines)

    def _pick_tab(self, ts: list[dict], match: str) -> dict | None:
        m = str(match or "").strip()
        if not m:
            return None
        if m.isdigit():
            idx = int(m)
            if 1 <= idx <= len(ts):
                return ts[idx - 1]
        low = m.lower()
        for t in ts:
            if low in (t.get("title") or "").lower() or low in (t.get("url") or "").lower():
                return t
        return None

    def switch_tab(self, match: str, browser: str = "") -> str:
        with self._lock:
            key, port = self.ensure(browser)
            ts = self._targets(port)
            t = self._pick_tab(ts, match)
            if t is None:
                names = "; ".join(f"{i}. {(x.get('title') or '')[:50]}" for i, x in enumerate(ts, 1))
                return f"No tab matches {match!r}. Open tabs: {names}"
            self._browser_send(port, "Target.activateTarget", {"targetId": t["id"]})
            self._focus_browser_window(key)
            c = _CDP(t["webSocketDebuggerUrl"])
            try:
                try:
                    c.send("Page.bringToFront")
                except Exception:
                    pass
            finally:
                c.close()
            self._remember(key, t.get("id"), t.get("url"))
            return f"Switched to tab {t.get('title')!r} ({_short(t.get('url'))})."

    def close_tab(self, match: str = "", browser: str = "") -> str:
        with self._lock:
            key, port = self.ensure(browser)
            ts = self._targets(port)
            if len(ts) <= 1:
                return "That's the only open tab in the Jarvis browser, so I left it open."
            if str(match or "").strip():
                t = self._pick_tab(ts, match)
                if t is None:
                    names = "; ".join(f"{i}. {(x.get('title') or '')[:50]}" for i, x in enumerate(ts, 1))
                    return f"No tab matches {match!r}, so I didn't close anything. Open tabs: {names}"
            else:
                t = self._active_target(port, key, ts)
            self._browser_send(port, "Target.closeTarget", {"targetId": t["id"]})
            time.sleep(0.4)
            return f"Closed tab {t.get('title')!r}."

    def read_page(self, selector: str = "", browser: str = "") -> str:
        sel = str(selector or "").strip() or "body"
        with self._lock:
            key, port = self.ensure(browser)
            tab = self._active_target(port, key)
            c = _CDP(tab["webSocketDebuggerUrl"])
            try:
                info = self._info(c)
                expr = (
                    f"(() => {{ const el = document.querySelector({json.dumps(sel)}); "
                    "return el ? (el.innerText || el.textContent || '') : ''; })()"
                )
                text = c.evaluate(expr, timeout=6.0, user_gesture=False) or ""
                text = re.sub(r"[ \t]+", " ", str(text))
                text = re.sub(r"\n\s*\n+", "\n", text).strip()
                if not text:
                    return f"No readable text found on {info.get('title')!r} ({_short(info.get('href'), 120)})."
                suffix = " …[truncated]" if len(text) > 2800 else ""
                return f"{info.get('title')!r} ({_short(info.get('href'), 120)}):\n{text[:2800]}{suffix}"
            finally:
                c.close()
