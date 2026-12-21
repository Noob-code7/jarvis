"""Tool registry for Jarvis. Each tool is a plain sync function taking `ctx` (Jarvis) first."""
from __future__ import annotations

import base64
import ctypes
import datetime as _dt
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from .config import CACHE_DIR

NO_WINDOW = 0x08000000 if os.name == "nt" else 0

TOOLS: dict[str, dict] = {}


def obj(props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props or {}, "required": required or []}


def reg(name: str, description: str, parameters: dict, slow: bool = False):
    def deco(fn):
        TOOLS[name] = {
            "name": name,
            "description": description,
            "parameters": parameters,
            "func": fn,
            "slow": slow,
        }
        return fn

    return deco


def schemas() -> list[dict]:
    return [
        {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
        for t in TOOLS.values()
    ]


# ==========================================================================
# App launching / closing
# ==========================================================================
_START_MENU = None
_START_MENU_LOCK = threading.Lock()
_SKIP_START = ("uninstall", "readme", "release notes", "documentation", "website", "license", "manual", "help")

_SPECIAL_APPS = {
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "notepad": "notepad.exe",
    "paint": "mspaint.exe",
    "ms paint": "mspaint.exe",
    "command prompt": "cmd.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "control panel": "control.exe",
    "snipping tool": "snippingtool.exe",
}

_APP_ALIASES = {
    "browser": "brave",
    "google chrome": "chrome",
    "chrome": "chrome",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "edge": "microsoft edge",
    "obs": "obs studio",
}

_CLOSE_BLACKLIST = {
    "python", "pythonw", "explorer", "svchost", "dwm", "csrss", "wininit", "winlogon", "services",
    "lsass", "smss", "fontdrvhost", "ctfmon", "sihost", "taskhostw", "searchhost",
    "startmenuexperiencehost", "shellhost", "textinputhost", "applicationframehost", "system",
    "registry", "memory compression", "conhost", "runtimebroker", "dllhost", "audiodg",
    "ollama", "ollama app", "ollama-server", "voicebox-server", "voicebox-server-cuda", "voicebox",
    "lockapp", "logonui", "spoolsv", "wudfhost", "unsecapp", "wmiprvse", "securityhealthservice",
}

_CLOSE_ALIASES = {
    "vs code": "code",
    "vscode": "code",
    "edge": "msedge",
    "brave browser": "brave",
    "chrome browser": "chrome",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpoint",
}


def _start_menu_index():
    global _START_MENU
    if _START_MENU is not None:
        return _START_MENU
    with _START_MENU_LOCK:
        if _START_MENU is not None:
            return _START_MENU
        entries = []
        roots = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
            Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        ]
        for root in roots:
            if not root.exists():
                continue
            try:
                for p in root.rglob("*"):
                    if p.suffix.lower() not in (".lnk", ".url") or not p.is_file():
                        continue
                    stem = p.stem.lower().strip()
                    stem = re.sub(r"\s*shortcut$", "", stem)
                    if not stem or any(b in stem for b in _SKIP_START):
                        continue
                    entries.append((stem, p))
            except Exception:
                pass
        _START_MENU = entries
        return entries


def _score_name(stem: str, q: str, qt: list[str]) -> int:
    if stem == q:
        return 100
    if q in stem:
        return int(70 + 20 * len(q) / max(len(stem), 1))
    st = stem.split()
    if all(any(t == tok or (tok.startswith(t) and len(t) >= 3) for tok in st) for t in qt):
        return 60 + 5 * len(qt)
    if any(t in stem for t in qt if len(t) >= 3):
        return 30
    return 0


def _query_tokens(query: str) -> tuple[str, list[str]]:
    q = " ".join(query.lower().replace(".exe", "").split())
    return q, ([t for t in q.split() if len(t) > 1] or q.split())


def _match_app(query: str):
    entries = _start_menu_index()
    q, qt = _query_tokens(query)
    if not q:
        return []
    scored = []
    for stem, path in entries:
        s = _score_name(stem, q, qt)
        if s > 0:
            scored.append((s, len(stem), stem, path))
    scored.sort(key=lambda x: (-x[0], x[1]))
    seen = set()
    out = []
    for _s, _l, stem, path in scored:
        if stem in seen:
            continue
        seen.add(stem)
        out.append((stem, path))
    return out


_START_APPS = None
_START_APPS_LOCK = threading.Lock()


def _start_apps_index():
    """All apps shown in the Windows Start menu (incl. Store/UWP apps), via Get-StartApps (cached)."""
    global _START_APPS
    if _START_APPS is not None:
        return _START_APPS
    with _START_APPS_LOCK:
        if _START_APPS is not None:
            return _START_APPS
        cache = CACHE_DIR / "start_apps.json"
        data = None
        try:
            if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
                data = json.loads(cache.read_text(encoding="utf-8"))
        except Exception:
            data = None
        if data is None:
            try:
                script = (
                    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                    'Get-StartApps | ForEach-Object { $_.Name + "`t" + $_.AppID }'
                )
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", script],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=25,
                    creationflags=NO_WINDOW,
                )
                data = []
                for line in (r.stdout or "").splitlines():
                    if "\t" in line:
                        name, appid = line.split("\t", 1)
                        name, appid = name.strip(), appid.strip()
                        if name and appid:
                            data.append([name, appid])
                if data:
                    try:
                        cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        pass
            except Exception:
                data = []
        _START_APPS = data or []
        return _START_APPS


def _match_start_apps(query: str):
    q, qt = _query_tokens(query)
    if not q:
        return []
    scored = []
    for name, appid in _start_apps_index():
        stem = name.lower().strip()
        s = _score_name(stem, q, qt)
        if s > 0:
            scored.append((s, len(stem), name, appid))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [(n, a) for _s, _l, n, a in scored]


def _launch_aumid(appid: str):
    """Launch a Start-menu app (UWP or desktop) by its AppID / AppUserModelID."""
    try:
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{appid}"], creationflags=NO_WINDOW)
    except Exception:
        os.startfile(f"shell:AppsFolder\\{appid}")


# ---------------------------------------------------------------------------
# Websites / URLs
# ---------------------------------------------------------------------------
_SITE_ALIASES = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "youtube music": "https://music.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "google sheets": "https://docs.google.com/spreadsheets",
    "google maps": "https://maps.google.com",
    "maps": "https://maps.google.com",
    "google calendar": "https://calendar.google.com",
    "google classroom": "https://classroom.google.com",
    "chatgpt": "https://chatgpt.com",
    "whatsapp web": "https://web.whatsapp.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "netflix": "https://www.netflix.com",
    "prime video": "https://www.primevideo.com",
    "amazon": "https://www.amazon.in",
    "amazon prime": "https://www.primevideo.com",
    "flipkart": "https://www.flipkart.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "linkedin": "https://www.linkedin.com",
    "github": "https://github.com",
    "stack overflow": "https://stackoverflow.com",
    "wikipedia": "https://www.wikipedia.org",
    "spotify": "https://open.spotify.com",
    "hotstar": "https://www.hotstar.com",
    "gemini": "https://gemini.google.com",
    "claude": "https://claude.ai",
    "zomato": "https://www.zomato.com",
    "swiggy": "https://www.swiggy.com",
    "grok": "https://grok.com",
    "linkedin learning": "https://www.linkedin.com/learning",
}

_BROWSER_ALIASES = {
    "google chrome": "chrome",
    "chrome browser": "chrome",
    "microsoft edge": "edge",
    "ms edge": "edge",
    "edge browser": "edge",
    "brave browser": "brave",
    "mozilla firefox": "firefox",
    "firefox browser": "firefox",
    "default": "",
    "default browser": "",
    "the browser": "",
    "browser": "",
}
_BROWSER_EXES = {
    "chrome": [
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        "msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "brave": [
        "brave.exe",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"BraveSoftware\Brave-Browser\Application\brave.exe"),
    ],
    "firefox": [
        "firefox.exe",
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    ],
}


def _browser_exe(name: str) -> str | None:
    key = " ".join((name or "").lower().replace(".exe", "").split())
    key = _BROWSER_ALIASES.get(key, key)
    if not key:
        return None
    for cand in _BROWSER_EXES.get(key, []):
        if os.path.sep in cand:
            if os.path.exists(cand):
                return cand
        else:
            found = shutil.which(cand)
            if found:
                return found
    return None


def _is_domain(s: str) -> bool:
    return bool(re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?(/\S*)?$", s, re.I))


def _normalize_url(raw: str) -> str:
    """Turn 'YouTube', 'youtube.com', 'https://...' or a search phrase into a URL."""
    import urllib.parse

    s = str(raw or "").strip().strip("\"'<>").strip()
    if not s:
        return ""
    s_direct = re.sub(r"^(?i:open|go\s+to|goto|visit|launch|browse\s+to)\s+", "", s).strip()
    if re.match(r"^https?://", s_direct, re.I):
        return s_direct  # keep the path's capitalisation (video IDs etc.)
    low = " ".join(s.lower().split())
    low = re.sub(r"^(the|a)\s+", "", low)
    if low in _SITE_ALIASES:
        return _SITE_ALIASES[low]
    low = re.sub(r"^(open|go to|goto|visit|launch|browse to|show me|take me to|search for|search|look up)\s+", "", low)
    low = re.sub(r"^(the|a)\s+", "", low)
    low = re.sub(r"\s+(website|site|webpage|web page|page)$", "", low)
    if low in _SITE_ALIASES:
        return _SITE_ALIASES[low]
    if low.endswith(".com") and low[:-4] in _SITE_ALIASES:
        return _SITE_ALIASES[low[:-4]]
    if re.match(r"^https?://", s, re.I):
        return s
    bare = re.sub(r"^www\.", "", low).strip("/")
    if _is_domain(bare):
        return "https://" + bare
    if re.match(r"^[a-z0-9-]+$", bare, re.I):
        return f"https://www.{bare}.com"
    # "youtube <query>" / "search youtube for <query>" -> YouTube results
    m = re.match(r"^(?:search\s+)?(?:on\s+)?(?:youtube|yt)\s+(?:search\s+)?(?:for\s+)?(.+)$", s, re.I)
    if m and m.group(1).strip():
        return "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(m.group(1).strip())
    # "search (google) for <query>" / "google <query>" -> Google search
    m = re.match(r"^(?:search(?:\s+(?:google|the\s+web))?\s+for|search|google|look\s+up)\s+(.+)$", s, re.I)
    if m and m.group(1).strip():
        return "https://www.google.com/search?q=" + urllib.parse.quote_plus(m.group(1).strip())
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(s)


def _split_browser_suffix(s: str) -> tuple[str, str]:
    """Split 'youtube in chrome' -> ('youtube', 'chrome')."""
    m = re.match(
        r"^(.*?)\s+(?:in|on|with|using)\s+(google chrome|chrome|microsoft edge|ms edge|edge|brave browser|brave|firefox|the browser|my browser|a browser)$",
        str(s or "").strip(),
        re.I,
    )
    if m and m.group(1).strip():
        return m.group(1).strip(), m.group(2).strip()
    return str(s or "").strip(), ""


def _open_website(site: str, browser: str = "") -> str:
    exe = _browser_exe(browser) if browser else None
    if exe:
        subprocess.Popen([exe, site], creationflags=NO_WINDOW)
        return f"Opened {site} in {browser.title()}."
    os.startfile(site)
    if browser:
        return f"I couldn't find {browser}, so I opened {site} in the default browser."
    return f"Opened {site} in the default browser."


@reg(
    "open_url",
    "Open a website or web page in a browser, or search the web. Use this whenever the user asks to open a site, go to a page, or search: 'open YouTube', 'go to gmail.com', 'open YouTube in Chrome', 'google the weather'. By default it loads in the CURRENT tab of Jarvis's controlled browser window (existing window, existing tab); pass new_tab=true only if the user explicitly asks for a new tab. Pass browser only if the user names one (chrome, edge, brave, firefox); otherwise omit it.",
    obj(
        {
            "url": {"type": "string", "description": "Website name/address (e.g. 'youtube', 'gmail.com', 'https://...') or a search phrase"},
            "browser": {"type": "string", "description": "Optional browser name: chrome, edge, brave, firefox; omit for the default browser"},
            "new_tab": {"type": "boolean", "description": "Open in a new tab instead of the current tab (default false)"},
        },
        ["url"],
    ),
    slow=True,
)
def open_url(ctx, url, browser="", new_tab=False):
    query, suffix_browser = _split_browser_suffix(str(url or "").strip())
    if not str(browser or "").strip():
        browser = suffix_browser
    raw = str(url or "").strip()
    # "search X on YouTube" / "youtube search X" -> real YouTube results page
    m = re.match(r"^(?:search\s+(?:for\s+)?)?(.+?)\s+(?:on|in)\s+(?:youtube|yt)$", query, re.I)
    if m and m.group(1).strip():
        query = "youtube " + m.group(1).strip()
    if re.match(r"^(?:youtube|yt)\s+search\s+(?:for\s+)?(.+)$", query, re.I):
        mm = re.match(r"^(?:youtube|yt)\s+search\s+(?:for\s+)?(.+)$", query, re.I)
        query = "youtube " + mm.group(1).strip()
    site = _normalize_url(query)
    if not site:
        return "No website was given."
    b = getattr(ctx, "browser", None)
    bname = str(browser or "").strip().lower()
    if b is not None and bname not in ("firefox", "mozilla firefox", "firefox browser"):
        try:
            info = b.navigate(site, browser=bname, new_tab=bool(new_tab))
            where = "a new tab" if new_tab else "the current tab"
            title = str(info.get("title") or "").strip()
            final = str(info.get("url") or site)
            if len(final) > 120:
                final = final[:119] + "…"
            return f"Opened {where} of the {info.get('browser', 'controlled')} window: {title!r} ({final})."
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"Browser control navigate failed ({exc}); falling back to launching the browser")
    try:
        return _open_website(site, bname)
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't open {url}: {exc}"


def _resolve_folder_path(raw: str) -> tuple[str | None, str]:
    """Resolve 'C drive', 'C:', 'Downloads', 'This PC', or a full path for Explorer."""
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return None, "No folder or drive was given."
    low = " ".join(s.lower().split()).rstrip("\\/")
    if low in ("this pc", "my computer", "computer", "file explorer", "explorer"):
        return "shell:MyComputerFolder", "This PC"
    m_drive = re.match(r"^(?:the\s+)?([a-z])(?:\s+drive|\s*:)?$", low)
    if m_drive:
        letter = m_drive.group(1).upper()
        p = Path(f"{letter}:\\")
        if p.exists():
            return str(p), f"{letter} drive ({p})"
        return None, f"Drive {letter}: does not exist on this laptop."
    home = Path(os.path.expanduser("~"))
    named = {
        "desktop": "Desktop",
        "documents": "Documents",
        "docs": "Documents",
        "downloads": "Downloads",
        "pictures": "Pictures",
        "photos": "Pictures",
        "videos": "Videos",
        "music": "Music",
        "onedrive": "OneDrive",
        "home": "",
        "user": "",
        "user folder": "",
    }
    if low in named:
        fp = home if not named[low] else (home / named[low])
        if fp.exists():
            return str(fp), fp.name or str(fp)
    fp = Path(os.path.expanduser(s))
    if fp.exists():
        return str(fp), str(fp)
    return None, f"Folder not found: {raw}"


@reg(
    "open_folder",
    "Open a Windows drive or folder directly in File Explorer (e.g. 'C drive', 'C:\\', 'D drive', 'Downloads', 'Documents', 'Desktop', 'This PC', or any folder path). Always use this instead of clicking blindly inside File Explorer.",
    obj({"path": {"type": "string", "description": "Drive name, common folder name, or full path (e.g. 'C drive', 'Downloads', 'C:\\Users')"}}, ["path"]),
)
def open_folder(ctx, path):
    target, label = _resolve_folder_path(path)
    if not target:
        return label
    try:
        subprocess.Popen(["explorer.exe", target], creationflags=NO_WINDOW)
        return f"Opened {label} in File Explorer."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't open {label}: {exc}"


@reg(
    "open_app",
    "Open/launch an installed application on the user's Windows laptop by name (e.g. 'chrome', 'spotify', 'notepad', 'calculator', 'settings', 'vs code'). Do NOT use this for websites (use open_url for YouTube, Gmail, etc.).",
    obj({"app_name": {"type": "string", "description": "Name of the app to open"}}, ["app_name"]),
)
def open_app(ctx, app_name):
    raw = (app_name or "").strip().strip('"')
    if not raw:
        return "No app name was given."
    low = " ".join(raw.lower().split())
    low_noexe = low[:-4] if low.endswith(".exe") else low
    # explicit web addresses go straight to the controlled browser
    if "://" in raw or _is_domain(raw.strip()):
        return open_url(ctx, raw)
    special = _SPECIAL_APPS.get(low_noexe)
    if special:
        try:
            if special.startswith("ms-"):
                os.startfile(special)
            else:
                subprocess.Popen([special], creationflags=NO_WINDOW)
            return f"Opened {low_noexe}."
        except Exception as exc:  # noqa: BLE001
            return f"Couldn't open {raw}: {exc}"
    query = _APP_ALIASES.get(low_noexe, low_noexe)
    matches = _match_app(query)
    if matches:
        stem, path = matches[0]
        try:
            os.startfile(str(path))
            return f"Opened {stem}."
        except Exception as exc:  # noqa: BLE001
            return f"Found {stem} but couldn't launch it: {exc}"
    app_matches = _match_start_apps(query)
    if app_matches:
        name, appid = app_matches[0]
        try:
            _launch_aumid(appid)
            return f"Opened {name}."
        except Exception as exc:  # noqa: BLE001
            return f"Found {name} but couldn't launch it: {exc}"
    # a site name that isn't an installed app (e.g. "youtube", "gmail") -> open in controlled browser
    q2, b2 = _split_browser_suffix(raw)
    q2l = " ".join(q2.lower().split())
    if q2l in _SITE_ALIASES or (q2l.endswith(".com") and q2l[:-4] in _SITE_ALIASES):
        return open_url(ctx, q2, browser=b2.lower())
    exe = shutil.which(raw) or (raw if os.path.exists(raw) else None)
    if exe:
        try:
            os.startfile(exe)
            return f"Opened {raw}."
        except Exception as exc:  # noqa: BLE001
            return f"Couldn't launch {raw}: {exc}"
    try:
        subprocess.Popen(["cmd", "/c", "start", "", raw], creationflags=NO_WINDOW)
        return f"Tried to open {raw}."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't find an app called {app_name}. ({exc})"


@reg(
    "close_app",
    "Close/quit a running application by name (e.g. 'chrome', 'spotify', 'notepad').",
    obj({"app_name": {"type": "string", "description": "Name of the running app to close"}}, ["app_name"]),
)
def close_app(ctx, app_name):
    import psutil

    raw = (app_name or "").strip().strip('"').lower()
    if raw.endswith(".exe"):
        raw = raw[:-4]
    if not raw:
        return "No app name was given."
    procs = []
    for p in psutil.process_iter(["name", "pid"]):
        try:
            nm = p.info.get("name") or ""
            pid = p.info.get("pid")
        except Exception:
            continue
        base = nm.lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if not base or base in _CLOSE_BLACKLIST or pid == os.getpid():
            continue
        procs.append((base, nm))
    names = sorted(set(b for b, _ in procs))
    candidates = []
    if raw == "browser":
        for b in ("brave", "chrome", "msedge", "firefox"):
            if b in names:
                candidates.append(b)
                break
    alias = _CLOSE_ALIASES.get(raw, raw)
    if not candidates:
        if alias in names:
            candidates = [alias]
        else:
            candidates = [b for b in names if raw in b or alias in b or (b in alias and len(b) >= 3)]
            candidates.sort(key=lambda b: abs(len(b) - len(alias)))
    if not candidates:
        return f"I couldn't find a running app called {app_name}."
    closed = []
    for base in candidates[:2]:
        exe = next(nm for b, nm in procs if b == base)
        try:
            subprocess.run(
                ["taskkill", "/IM", exe],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=NO_WINDOW,
            )
            closed.append(base)
        except Exception:
            pass
    if not closed:
        return f"I couldn't close {app_name}."
    return f"Closed {', '.join(closed)}."


# ==========================================================================
# Volume / media / power
# ==========================================================================
def _endpoint_volume():
    from pycaw.pycaw import AudioUtilities

    return AudioUtilities.GetSpeakers().EndpointVolume


@reg(
    "set_volume",
    "Set the system output volume to an absolute percentage from 0 to 100.",
    obj({"level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Target volume percentage"}}, ["level"]),
)
def set_volume(ctx, level):
    try:
        level = int(round(float(level)))
    except Exception:
        return "Volume level must be a number between 0 and 100."
    level = max(0, min(100, level))
    try:
        ev = _endpoint_volume()
        ev.SetMasterVolumeLevelScalar(level / 100.0, None)
        if level > 0:
            ev.SetMute(0, None)
        return f"Volume set to {level} percent."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't change the volume: {exc}"


@reg(
    "set_mute",
    "Mute or unmute the system audio. Omit 'muted' to toggle.",
    obj({"muted": {"type": "boolean", "description": "True to mute, false to unmute; omit to toggle"}}),
)
def set_mute(ctx, muted=None):
    try:
        ev = _endpoint_volume()
        cur = bool(ev.GetMute())
        target = (not cur) if muted is None else bool(muted)
        ev.SetMute(1 if target else 0, None)
        return "Muted." if target else "Unmuted."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't change mute: {exc}"


_VK_MEDIA = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}


def _press_vk(vk: int):
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(vk, 0, 2, 0)


@reg(
    "media_control",
    "Play, pause or resume the video or music that is playing. If the YouTube video in Jarvis's browser is the active tab it is controlled directly (pause, resume, play_pause toggle, stop, next, previous) and checked; other apps (Spotify, VLC, etc.) get the Windows media key. Use pause/resume for 'pause', 'resume', 'unpause', 'continue the video'.",
    obj(
        {
            "action": {
                "type": "string",
                "enum": ["play_pause", "pause", "resume", "next", "previous", "stop"],
                "description": "Media action: play_pause toggles, pause pauses, resume plays again, next/previous skip, stop stops",
            }
        },
        ["action"],
    ),
)
def media_control(ctx, action):
    raw = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    act = {
        "play_pause": "play_pause",
        "toggle": "play_pause",
        "toggle_play": "play_pause",
        "pause": "pause",
        "resume": "resume",
        "play": "resume",
        "unpause": "resume",
        "continue": "resume",
        "stop": "stop",
        "next": "next",
        "next_track": "next",
        "skip": "next",
        "previous": "previous",
        "prev": "previous",
        "previous_track": "previous",
    }.get(raw)
    if not act:
        return "Unknown media action."
    # Prefer the YouTube video open in Jarvis's own browser (exact control + verification);
    # fall back to the system media key for every other player.
    b = getattr(ctx, "browser", None)
    if b is not None:
        try:
            res = b.media_control(act)
            if res:
                return res
        except Exception:  # noqa: BLE001
            pass
    vk_key = {"play_pause": "play_pause", "pause": "play_pause", "resume": "play_pause", "stop": "stop", "next": "next", "previous": "previous"}[act]
    _press_vk(_VK_MEDIA[vk_key])
    return {
        "play_pause": "Toggled play/pause.",
        "pause": "Paused playback.",
        "resume": "Resumed playback.",
        "stop": "Stopped playback.",
        "next": "Skipped to the next track.",
        "previous": "Went to the previous track.",
    }[act]


@reg("lock_screen", "Lock the Windows screen immediately.", obj())
def lock_screen(ctx):
    try:
        ctypes.windll.user32.LockWorkStation()
        return "Locking the screen."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't lock the screen: {exc}"


POWER_DANGEROUS = {"shutdown", "restart", "sleep"}


@reg(
    "power_action",
    "Shut down, restart, sleep, or cancel a pending shutdown. Shutdown/restart/sleep need spoken confirmation, which the system handles.",
    obj({"action": {"type": "string", "enum": ["shutdown", "restart", "sleep", "cancel_shutdown"], "description": "Power action"}}, ["action"]),
)
def power_action(ctx, action):
    return do_power(str(action or "").lower())


def do_power(action: str) -> str:
    cmds = {
        "shutdown": ["shutdown", "/s", "/t", "15"],
        "restart": ["shutdown", "/r", "/t", "15"],
        "cancel_shutdown": ["shutdown", "/a"],
        "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
    }
    cmd = cmds.get(action)
    if not cmd:
        return "Unknown power action."
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
        if r.returncode != 0 and action in ("shutdown", "restart"):
            return f"Couldn't {action}: {(r.stderr or r.stdout).strip()[:120]}"
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't {action}: {exc}"
    return {
        "shutdown": "Shutting down in 15 seconds.",
        "restart": "Restarting in 15 seconds.",
        "sleep": "Going to sleep now.",
        "cancel_shutdown": "Shutdown cancelled.",
    }[action]


# ==========================================================================
# Time / system / weather / briefing
# ==========================================================================
@reg("get_current_time", "Get the current local date and time. Always use this for questions about the time or date.", obj())
def get_current_time(ctx):
    return _dt.datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")


@reg(
    "get_system_status",
    "Get laptop status: battery level and charging state, CPU and memory usage, and free disk space.",
    obj(),
)
def get_system_status(ctx):
    import psutil

    bits = []
    try:
        b = psutil.sensors_battery()
        if b:
            bits.append(f"battery {round(b.percent)}% ({'charging' if b.power_plugged else 'on battery'})")
    except Exception:
        pass
    try:
        bits.append(f"CPU {psutil.cpu_percent(interval=0.1):.0f}%")
        bits.append(f"memory {psutil.virtual_memory().percent:.0f}% used")
    except Exception:
        pass
    try:
        d = psutil.disk_usage("C:\\")
        bits.append(f"C drive {d.free / 1e9:.0f} GB free")
    except Exception:
        pass
    return ", ".join(bits) or "System status unavailable."


@reg(
    "get_weather",
    "Get the current weather. Omit city to use the user's approximate location, or pass a city name.",
    obj({"city": {"type": "string", "description": "City name, optional"}}),
    slow=True,
)
def get_weather(ctx, city=""):
    city = (city or "").strip() or str(ctx.cfg.get("weather_location") or "").strip()
    url = "https://wttr.in/" + city.replace(" ", "+") + "?format=%l:+%c+%t+(feels+like+%f),+humidity+%h,+wind+%w"
    try:
        r = httpx.get(url, timeout=10.0, headers={"User-Agent": "curl/8.5.0"})
        text = r.text.strip()
        if r.status_code != 200 or not text or "<html" in text.lower() or len(text) > 500:
            return "Weather service is unavailable right now."
        text = text.replace("\u00b0C", " degrees C").replace("\u00b0F", " degrees F")
        text = text.replace("\u2192", " to ").replace("\u2190", " to ")
        text = " ".join(text.encode("ascii", "ignore").decode().split())
        return text or "Weather service is unavailable right now."
    except Exception:  # noqa: BLE001
        return "Weather service is unavailable right now."


@reg(
    "daily_briefing",
    "Get an overview for the user: current date/time, weather, battery and system status, and recent notes.",
    obj(),
    slow=True,
)
def daily_briefing(ctx):
    parts = [f"Now: {get_current_time(ctx)}"]
    parts.append("Weather: " + get_weather(ctx, ""))
    parts.append("System: " + get_system_status(ctx))
    notes = ctx.memory.search_notes("", 3)
    if notes:
        parts.append("Recent notes: " + "; ".join(f"{t[:80]} ({d[:10]})" for t, d in notes))
    facts = ctx.memory.list_facts(3)
    if facts:
        parts.append("Remembered: " + "; ".join(f"{k}: {v[:60]}" for k, v in facts))
    return " | ".join(parts)


# ==========================================================================
# Timers
# ==========================================================================
@reg(
    "set_timer",
    "Set a spoken timer/alarm that fires after duration_seconds seconds. label is what Jarvis says when it fires.",
    obj(
        {
            "duration_seconds": {"type": "integer", "minimum": 1, "maximum": 86400, "description": "Timer length in seconds"},
            "label": {"type": "string", "description": "Short label, e.g. 'tea' or 'check the oven'"},
        },
        ["duration_seconds"],
    ),
)
def set_timer(ctx, duration_seconds, label="timer"):
    try:
        secs = int(duration_seconds)
    except Exception:
        return "Invalid timer duration."
    if secs < 1 or secs > 86400:
        return "Timer duration must be between 1 second and 24 hours."
    label = str(label or "timer").strip()[:80]
    ctx.schedule_timer(secs, label)
    if secs < 60:
        pretty = f"{secs} second{'s' if secs != 1 else ''}"
    elif secs % 3600 == 0:
        h = secs // 3600
        pretty = f"{h} hour{'s' if h != 1 else ''}"
    elif secs % 60 == 0:
        m = secs // 60
        pretty = f"{m} minute{'s' if m != 1 else ''}"
    elif secs >= 3600:
        pretty = f"{secs // 3600} hour{'s' if secs // 3600 != 1 else ''} {secs % 3600 // 60} minutes"
    else:
        m, s = secs // 60, secs % 60
        pretty = f"{m} minute{'s' if m != 1 else ''} {s} second{'s' if s != 1 else ''}"
    return f"Timer set for {pretty}: {label}."


@reg("cancel_timers", "Cancel all active timers.", obj())
def cancel_timers(ctx):
    n = ctx.cancel_timers()
    return f"Cancelled {n} timer(s)." if n else "There were no active timers."


# ==========================================================================
# Clipboard / notes / memory / files
# ==========================================================================
@reg("clipboard_get", "Read the current text from the Windows clipboard.", obj())
def clipboard_get(ctx):
    try:
        import pyperclip

        text = pyperclip.paste() or ""
        return text[:2000] if text.strip() else "The clipboard is empty."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't read the clipboard: {exc}"


@reg(
    "clipboard_set",
    "Copy the given text to the Windows clipboard.",
    obj({"text": {"type": "string", "description": "Text to put on the clipboard"}}, ["text"]),
)
def clipboard_set(ctx, text):
    try:
        import pyperclip

        pyperclip.copy(str(text))
        return "Copied to the clipboard."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't copy to the clipboard: {exc}"


@reg(
    "take_note",
    "Save a short note for the user (persisted across restarts).",
    obj({"text": {"type": "string", "description": "Note content to save"}}, ["text"]),
)
def take_note(ctx, text):
    text = str(text or "").strip()
    if not text:
        return "The note was empty."
    ctx.memory.add_note(text)
    return f"Noted: {text[:80]}"


@reg(
    "search_notes",
    "Search the user's saved notes. Omit or pass an empty query to get the most recent notes.",
    obj({"query": {"type": "string", "description": "Words to search for in notes; empty for recent notes"}}),
)
def search_notes(ctx, query=""):
    rows = ctx.memory.search_notes(str(query or "").strip(), 4)
    if not rows:
        return "No notes found." if str(query or "").strip() else "There are no notes yet."
    return "\n".join(f"[{d[:10]}] {t[:220]}" for t, d in rows)


@reg(
    "remember_fact",
    "Remember a durable fact or preference about the user (e.g. key='favourite drink', value='masala chai').",
    obj(
        {
            "key": {"type": "string", "description": "Short topic or label, e.g. 'sister's name'"},
            "value": {"type": "string", "description": "The fact to remember"},
        },
        ["key", "value"],
    ),
)
def remember_fact(ctx, key, value):
    if ctx.memory.remember(str(key), str(value)):
        return f"Remembered: {key} — {value}"
    return "I couldn't save that fact."


@reg(
    "forget_fact",
    "Forget a previously remembered fact, by its key or a word from it.",
    obj({"key": {"type": "string", "description": "Key (or part of it) of the fact to forget"}}, ["key"]),
)
def forget_fact(ctx, key):
    key = str(key or "").strip()
    if not key:
        return "Which fact should I forget?"
    if ctx.memory.forget(key):
        return f"Forgotten: {key}"
    rows = [k for k, _v in ctx.memory.list_facts(50) if key.lower() in k.lower()]
    if len(rows) == 1 and ctx.memory.forget(rows[0]):
        return f"Forgotten: {rows[0]}"
    return f"I didn't have a remembered fact matching {key}."


@reg("list_facts", "List the facts you currently remember about the user.", obj())
def list_facts(ctx):
    rows = ctx.memory.list_facts(30)
    if not rows:
        return "I don't have any saved facts about you yet."
    return "\n".join(f"- {k}: {v}" for k, v in rows)


@reg(
    "search_files",
    "Search the user's files by name across common folders (Desktop, Documents, Downloads, OneDrive, Pictures, Videos, Music). Returns matching file paths.",
    obj(
        {
            "query": {"type": "string", "description": "Part of the file name to look for"},
            "folder": {"type": "string", "description": "Optional folder path to search instead of the common folders"},
        },
        ["query"],
    ),
)
def search_files(ctx, query, folder=""):
    q = str(query or "").strip().lower()
    if len(q) < 2:
        return "Please give me at least two characters to search for."
    home = Path(os.path.expanduser("~"))
    if folder:
        raw = str(folder).strip().strip('"').strip("'")
        low = raw.lower().rstrip("\\/")
        named = {
            "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
            "pictures": "Pictures", "videos": "Videos", "music": "Music", "onedrive": "OneDrive",
        }
        if low in named:
            fp = home / named[low]
        elif low in ("home", "my files", "user folder", "user profile", "profile"):
            fp = home
        else:
            fp = Path(os.path.expanduser(raw))
        roots = [fp] if fp.exists() and fp.is_dir() else []
        if not roots:
            return f"Folder not found: {folder}"
    else:
        roots = [home / n for n in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive")]
        roots = [r for r in roots if r.exists()]
    skip = {"node_modules", ".git", ".venv", "venv", "__pycache__", "AppData", "site-packages", ".cache", "$Recycle.Bin", "Library", "Application Data"}
    results = []
    deadline = time.monotonic() + 5.0
    for root in roots:
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline:
                break
            dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
            if len(Path(dirpath).parts) - base_depth > 7:
                dirnames[:] = []
                continue
            for fn in filenames:
                if q in fn.lower():
                    results.append(str(Path(dirpath) / fn))
                    if len(results) >= 10:
                        break
            if len(results) >= 10:
                break
        if len(results) >= 10 or time.monotonic() > deadline:
            break
    if not results:
        return f"No files found with '{query}' in the name."
    return "\n".join(results)


# ==========================================================================
# Screen vision
# ==========================================================================
@reg(
    "analyze_screen",
    "Look at the user's current screen (takes a screenshot) and answer a question about it. Use when the user asks what's on screen, to read or explain what is visible, or for help with something shown on the display.",
    obj(
        {
            "question": {
                "type": "string",
                "description": "What to find out about the screen, e.g. 'What app is open?' or 'Summarize the visible text'",
            }
        },
        ["question"],
    ),
    slow=True,
)
def analyze_screen(ctx, question=""):
    try:
        from PIL import ImageGrab

        img = ImageGrab.grab(all_screens=False)
        w, h = img.size
        if w > 1280:
            img = img.resize((1280, int(h * 1280 / w)))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        question = str(question or "").strip() or "Briefly describe what is on this screen."
        answer = ctx.run_vision(b64, question)
        return answer[:800] if answer else "I couldn't make out anything useful on the screen."
    except Exception as exc:  # noqa: BLE001
        return f"Screen analysis failed: {exc}"


# ==========================================================================
# Browser + desktop takeover
# ==========================================================================
@reg(
    "youtube_play",
    "Play or watch a video on YouTube. Searches YouTube in the browser's existing tab and starts the top matching video (also accepts a full YouTube URL). If the same video is already open in the current tab it resumes it without reloading. Use this for 'play <song/video> on YouTube', 'watch <title> on YouTube', 'open the first video' on a results page. Do NOT use it to pause or resume the video that's already open when the user doesn't name a video; use browser_control pause/resume (or media_control) for that.",
    obj({"query": {"type": "string", "description": "Video title, song, channel or search phrase (or a YouTube URL)"}}, ["query"]),
    slow=True,
)
def youtube_play(ctx, query):
    b = getattr(ctx, "browser", None)
    if b is None:
        return "Browser control is not available."
    try:
        return b.play_youtube(str(query or "").strip())
    except Exception as exc:  # noqa: BLE001
        return f"YouTube playback failed: {exc}"


@reg(
    "browser_control",
    "Take control of the open browser tab: click links/buttons by visible text (or CSS selector), type text into a field, press keys/shortcuts, pause/resume/seek the video that's playing on the page (without reloading it), scroll, go back/forward, refresh, list/switch/close tabs, or read the page text. Use action pause for 'pause', resume for 'resume/unpause/continue/play the video', toggle_play to toggle, seek with value like 10 or -10. Use for 'click on ...', 'scroll down', 'open the second tab', 'go back', 'type ...', 'what does the page say'.",
    obj(
        {
            "action": {
                "type": "string",
                "description": "One of: click, type, press, pause, resume, toggle_play, seek, scroll, back, forward, refresh, tabs, switch_tab, close_tab, read_page",
            },
            "value": {
                "type": "string",
                "description": "click: visible text or CSS selector (e.g. 'Sign in', 'first video', 'second video'); type: the text; press: key or hotkey ('enter', 'ctrl+l', 'k', 'space', 'f', 'alt+left'); seek: seconds to jump from now, '10' forward or '-10' back; scroll: pixels, positive scrolls down (e.g. '600'); switch_tab/close_tab: tab number or part of title/url; read_page: optional CSS selector. Not needed for pause/resume/toggle_play.",
            },
            "submit": {"type": "boolean", "description": "For type: press Enter after typing. For press without a value: press Enter (default false)"},
        },
        ["action"],
    ),
    slow=True,
)
def browser_control(ctx, action, value="", submit=False):
    b = getattr(ctx, "browser", None)
    if b is None:
        return "Browser control is not available."
    act = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    v = "" if value is None else str(value)
    try:
        if act in ("click", "tap"):
            return b.click(v)
        if act in ("type", "type_text", "write"):
            return b.type_text(v, submit=bool(submit))
        if act in ("press", "press_key", "key", "hotkey", "keys"):
            # Small models sometimes send press with submit=true and no key when
            # they mean "press Enter"; treat that as Enter instead of failing.
            key = v.strip() or ("enter" if submit else "")
            return b.press(key)
        if act in ("pause", "pause_video", "pause_playback"):
            return b.video_control("pause")
        if act in ("play", "resume", "unpause", "play_video", "resume_video", "continue", "continue_playing"):
            return b.video_control("resume")
        if act in ("toggle_play", "toggle", "play_pause", "toggle_video", "toggle_playback"):
            return b.video_control("toggle")
        if act in ("seek", "jump", "jump_forward", "jump_back"):
            return b.video_control(act, v)
        if act == "scroll":
            try:
                amt = int(float(v.strip() or "600"))
            except Exception:
                amt = 600
            return b.scroll(amt)
        if act == "back":
            return b.history("back")
        if act == "forward":
            return b.history("forward")
        if act in ("refresh", "reload"):
            return b.refresh()
        if act in ("tabs", "list_tabs"):
            return b.tabs()
        if act in ("switch_tab", "tab"):
            return b.switch_tab(v)
        if act == "close_tab":
            return b.close_tab(v)
        if act in ("read_page", "read", "page_text"):
            return b.read_page(v)
        return (
            f"Unknown browser action {action!r}. Use one of: click, type, press, pause, resume, toggle_play, "
            "seek, scroll, back, forward, refresh, tabs, switch_tab, close_tab, read_page."
        )
    except Exception as exc:  # noqa: BLE001
        return f"Browser action {act} failed: {exc}"


@reg(
    "computer_control",
    "Control the whole laptop like a person would: click/double-click/right-click the mouse at screen pixel coordinates, move, drag, scroll, type text, press keys or hotkeys, focus a window by title, list open windows. Use for desktop apps, dialogs, games and anything outside web pages (for web pages use browser_control). Screen is 1920x1080 pixels; coordinates are physical pixels.",
    obj(
        {
            "action": {
                "type": "string",
                "description": "One of: click, double_click, right_click, move, drag, scroll, type, press, focus_window, list_windows, cursor_position",
            },
            "x": {"type": "integer", "description": "X screen pixel (click/move/drag start; omit click x/y to click where the pointer already is)"},
            "y": {"type": "integer", "description": "Y screen pixel (click/move/drag start)"},
            "to_x": {"type": "integer", "description": "Drag end X"},
            "to_y": {"type": "integer", "description": "Drag end Y"},
            "text": {"type": "string", "description": "type: text to type; press: key or hotkey like 'enter', 'ctrl+s', 'alt+tab', 'win+r'; focus_window: part of the window title"},
            "amount": {"type": "integer", "description": "scroll: pixels to scroll, positive scrolls down (e.g. 600)"},
        },
        ["action"],
    ),
    slow=True,
)
def computer_control(
    ctx,
    action,
    x=None,
    y=None,
    to_x=None,
    to_y=None,
    text="",
    amount=None,
    submit=False,
    focus_window=None,
    press=None,
    key=None,
    keys=None,
    window=None,
):
    from . import pc

    act = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    # Small models occasionally put the value in an alias kwarg matching the action name.
    t = "" if text is None else str(text)
    if not t:
        for alt in (focus_window, press, key, keys, window):
            if alt is not None and str(alt).strip():
                t = str(alt)
                break
    do_submit = str(submit).strip().lower() in ("true", "1", "yes") if isinstance(submit, str) else bool(submit)
    try:
        pc.enable_dpi_awareness()
        if act in ("click", "left_click"):
            if x is not None and y is not None:
                return pc.click(int(x), int(y), "left")
            return pc.click(None, None, "left")
        if act in ("double_click", "doubleclick", "dblclick"):
            if x is not None and y is not None:
                return pc.click(int(x), int(y), "left", clicks=2)
            return pc.click(None, None, "left", clicks=2)
        if act in ("right_click", "rightclick", "context_click"):
            if x is not None and y is not None:
                return pc.click(int(x), int(y), "right")
            return pc.click(None, None, "right")
        if act == "move":
            if x is None or y is None:
                return "move needs x and y."
            return pc.move(int(x), int(y))
        if act == "drag":
            if x is None or y is None or to_x is None or to_y is None:
                return "drag needs x, y, to_x and to_y."
            return pc.drag(int(x), int(y), int(to_x), int(to_y))
        if act == "scroll":
            if amount is not None:
                amt = int(amount)
            else:
                try:
                    amt = int(float(t.strip() or "600"))
                except Exception:
                    amt = 600
            return pc.scroll(amt, x, y)
        if act in ("type", "type_text", "write"):
            res = pc.type_text(t)
            if do_submit and t:
                pc.press("enter")
                res = res.rstrip(".") + " and pressed Enter."
            return res
        if act in ("press", "press_key", "key", "hotkey", "keys"):
            return pc.press(t)
        if act in ("focus_window", "focus", "activate_window", "switch_window"):
            return pc.focus_window(t)
        if act in ("list_windows", "windows"):
            return pc.list_windows()
        if act in ("cursor_position", "position"):
            cx, cy = pc.cursor_position()
            sw, sh = pc.screen_size()
            return f"The mouse is at ({cx}, {cy}); the screen is {sw}x{sh} px."
        return (
            f"Unknown computer action {action!r}. Use one of: click, double_click, right_click, move, drag, scroll, "
            "type, press, focus_window, list_windows, cursor_position."
        )
    except Exception as exc:  # noqa: BLE001
        return f"Computer action {act} failed: {exc}"


# ==========================================================================
# Brain switching & global emergency stop
# ==========================================================================
@reg(
    "switch_brain",
    "Switch Jarvis's LLM brain/provider live and persist the setting: e.g. 'local' / 'ollama' / 'offline' (100% local), 'groq', 'gemini', 'openrouter', 'nemotron' / 'custom', or 'hybrid' / 'auto' (API first with local Ollama fallback). Use when the user asks to switch model, brain, provider, or go offline/local.",
    obj(
        {
            "target": {
                "type": "string",
                "description": "Target brain: 'ollama' / 'local' / 'offline', 'groq', 'gemini', 'openrouter', 'custom' / 'nemotron', or 'hybrid' / 'fallback'",
            }
        },
        ["target"],
    ),
)
def switch_brain(ctx, target):
    from .config import save_config

    raw = str(target or "").strip().lower()
    updates = {}
    if raw in ("ollama", "local", "offline", "local_only", "qwen", "on device", "on-device"):
        updates = {"llm_mode": "ollama"}
        label = f"local Ollama ({ctx.cfg.get('model', 'qwen3.5:4b')})"
    elif raw in ("groq",):
        updates = {"llm_mode": "api_with_fallback", "api_provider": "groq"}
        label = f"Groq ({ctx.cfg.get('groq_model')}) with local fallback"
    elif raw in ("gemini", "google"):
        updates = {"llm_mode": "api_with_fallback", "api_provider": "gemini"}
        label = f"Gemini ({ctx.cfg.get('gemini_model')}) with local fallback"
    elif raw in ("openrouter", "open router"):
        updates = {"llm_mode": "api_with_fallback", "api_provider": "openrouter"}
        label = f"OpenRouter ({ctx.cfg.get('openrouter_model')}) with local fallback"
    elif raw in ("custom", "nemotron", "nvidia", "nim"):
        updates = {"llm_mode": "api_with_fallback", "api_provider": "custom"}
        label = f"Custom/Nemotron ({ctx.cfg.get('custom_model') or 'custom'}) with local fallback"
    elif raw in ("hybrid", "auto", "cloud", "api", "fallback", "api_with_fallback"):
        updates = {"llm_mode": "api_with_fallback"}
        label = f"{ctx.cfg.get('api_provider')} with local Ollama fallback"
    else:
        return (
            f"Unknown brain target {target!r}. Choose: local/ollama, groq, gemini, openrouter, custom/nemotron, or hybrid."
        )
    try:
        new_cfg = save_config(updates)
        if hasattr(ctx, "reload_config"):
            ctx.reload_config(new_cfg, getattr(ctx, "secrets", None))
        else:
            ctx.cfg.update(new_cfg)
        chain = ctx.llm.status_summary().get("active_chain", []) if getattr(ctx, "llm", None) else []
        return f"Switched brain to {label}. Active chain: {' -> '.join(chain)}."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't switch brain: {exc}"


@reg(
    "stop_everything",
    "Immediately halt everything Jarvis is doing: speech, active LLM generation, pending confirmations, and (if requested) active timers.",
    obj({"include_timers": {"type": "boolean", "description": "Also cancel active timers (default false)"}}),
)
def stop_everything(ctx, include_timers=False):
    if hasattr(ctx, "halt_everything"):
        return ctx.halt_everything(include_timers=bool(include_timers), speak=False)
    return "Stopped."


# ==========================================================================
# Phase 2: Files, PDF, Web Search & arXiv Research
# ==========================================================================
@reg(
    "rename_file",
    "Rename a file or folder (verifies the rename succeeded). Supports named folders like 'Downloads/old.pdf'.",
    obj(
        {
            "path": {"type": "string", "description": "Existing file or folder path (e.g. 'Downloads/report.pdf')"},
            "new_name": {"type": "string", "description": "New filename or folder name (without directory)"},
        },
        ["path", "new_name"],
    ),
)
def rename_file(ctx, path, new_name):
    from .automation import rename_file_op

    return rename_file_op(path, new_name)


@reg(
    "move_file",
    "Move a file or folder to a destination folder/path (e.g. from Downloads to Documents). Verifies the move succeeded.",
    obj(
        {
            "source": {"type": "string", "description": "Source file or folder path"},
            "destination": {"type": "string", "description": "Destination folder or full path (e.g. 'Documents')"},
        },
        ["source", "destination"],
    ),
)
def move_file(ctx, source, destination):
    from .automation import move_file_op

    return move_file_op(source, destination)


@reg(
    "delete_file",
    "Safely delete a file or folder by moving it to the Windows Recycle Bin. ALWAYS requires user confirmation first.",
    obj({"path": {"type": "string", "description": "Path of the file or folder to move to the Recycle Bin"}}, ["path"]),
)
def delete_file(ctx, path):
    from .automation import resolve_user_path, send_to_recycle_bin

    target = resolve_user_path(path)
    if not target or not target.exists():
        return f"File or folder not found: {path}"
    if hasattr(ctx, "request_confirmation"):
        return ctx.request_confirmation(
            kind="file:delete",
            summary=f"move '{target.name}' to Recycle Bin",
            question=f"Shall I move {target.name} to the Recycle Bin?",
            execute=lambda p=target: send_to_recycle_bin(p),
        )
    return f"Confirmation required to delete {target.name}."


@reg(
    "organize_folder",
    "Organize loose files in a folder (e.g. 'Downloads' or 'Desktop') into category subfolders (PDFs, Documents, Images, Videos, Audio, Archives, Code, Installers, Other). Use dry_run=true first to preview; dry_run=false requires user confirmation.",
    obj(
        {
            "folder": {"type": "string", "description": "Folder name or path (e.g. 'Downloads', 'Desktop')"},
            "dry_run": {"type": "boolean", "description": "Preview changes without moving anything (default true)"},
        },
        ["folder"],
    ),
)
def organize_folder(ctx, folder, dry_run=True):
    from .automation import execute_organize_folder, plan_organize_folder

    root, plan, err = plan_organize_folder(folder)
    if err:
        return err
    counts = ", ".join(f"{cat}: {len(fs)}" for cat, fs in sorted(plan.items()))
    total = sum(len(fs) for fs in plan.values())
    if dry_run:
        return f"Preview for {root} ({total} loose file(s)) — {counts}. Ask if the user wants to proceed."
    if hasattr(ctx, "request_confirmation"):
        return ctx.request_confirmation(
            kind="file:organize",
            summary=f"organize {total} files in {root.name}",
            question=f"Shall I move {total} files in {root.name} into category folders ({counts})?",
            execute=lambda r=root, pl=plan: execute_organize_folder(r, pl),
        )
    return f"Confirmation required to organize {total} files in {root}."


@reg(
    "read_pdf",
    "Read and extract text from a local PDF file so you can answer questions about it or summarize it.",
    obj(
        {
            "path": {"type": "string", "description": "PDF path or filename (defaults to Documents if relative)"},
            "max_pages": {"type": "integer", "description": "Max pages to read (default 10)"},
        },
        ["path"],
    ),
    slow=True,
)
def read_pdf(ctx, path, max_pages=10):
    from .automation import read_pdf_op

    return read_pdf_op(path, max_pages=max_pages)


@reg(
    "create_pdf",
    "Create a clean formatted PDF file locally (defaults into Documents if only a filename is given). Verifies file creation.",
    obj(
        {
            "title": {"type": "string", "description": "Document title"},
            "content": {"type": "string", "description": "Body text of the PDF"},
            "path": {"type": "string", "description": "Optional filename or path (e.g. 'notes.pdf' or 'Desktop/summary.pdf')"},
        },
        ["title", "content"],
    ),
)
def create_pdf(ctx, title, content, path=""):
    from .automation import create_pdf_op

    return create_pdf_op(path, title, content)


@reg(
    "web_search",
    "Search the web headlessly (no browser hijack) and return titles, URLs, and snippets for answering questions or doing research.",
    obj(
        {
            "query": {"type": "string", "description": "Search query"},
            "max_results": {"type": "integer", "description": "Number of results (1-10, default 5)"},
        },
        ["query"],
    ),
    slow=True,
)
def web_search(ctx, query, max_results=5):
    from .automation import web_search_op

    return web_search_op(query, max_results=max_results)


@reg(
    "fetch_page",
    "Fetch a web page URL and extract its readable text for summarization or research.",
    obj({"url": {"type": "string", "description": "URL to read"}}, ["url"]),
    slow=True,
)
def fetch_page(ctx, url):
    from .automation import fetch_page_op

    return fetch_page_op(url)


@reg(
    "search_papers",
    "Search academic research papers on arXiv (free, no key). Returns titles, authors, dates, summaries, and links. Optionally save the brief locally as .md or .pdf in Documents via save_as.",
    obj(
        {
            "query": {"type": "string", "description": "Research topic or paper query"},
            "max_results": {"type": "integer", "description": "Number of papers (1-10, default 5)"},
            "save_as": {"type": "string", "description": "Optional filename to save brief in Documents (e.g. 'rag_papers.pdf' or 'rag_papers.md')"},
        },
        ["query"],
    ),
    slow=True,
)
def search_papers(ctx, query, max_results=5, save_as=""):
    from .automation import search_papers_op

    return search_papers_op(query, max_results=max_results, save_as=save_as)
