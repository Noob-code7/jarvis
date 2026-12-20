"""Jarvis Control - floating glass orb & hover-expanding capsule for Windows.

Features:
  * Default (resting): compact 3D translucent glass orb across every state;
    smoothly expands a frosted-glass capsule ONLY while hovering.
  * Living audio physics: listening silk-ribbon waves react to AEC-cleaned mic
    level + Silero VAD probability; speaking amber acoustic rings pulse with
    Jarvis's actual speaker output (far_rms).
  * Silky cross-morph transitions (~280 ms) across distinct orb visualizers:
      - listening / hearing: counter-phased cyan/aqua silk ribbon mesh
      - speaking: warm amber/champagne concentric acoustic ripple rings
      - thinking: sweeping sapphire/cyan orbital comet arcs
      - tool: rotating segmented arc-reactor HUD compass
      - muted: calm smoked glass with subtle horizontal mute line
      - stopped: dim cool slate stillness
      - starting / stopping: glowing arc spinner
  * Transient reactions: speech-onset radar ping, barge-in burst shockwave,
    and double-click mute glass pulse.
  * Smart desktop UX: automatic left/right edge-aware expansion (keeping the
    orb pinned on screen), idle dimming when quiet, magnetic edge snap on drag,
    double-click orb to mute/unmute, minimal right-click menu, subtle eyebrow
    LLM telemetry on hover, and remembered preferences in data/ctl_pos.json.

Run with:  .venv\\Scripts\\pythonw.exe -m jarvis.ctl
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import re
import subprocess
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
POS_FILE = ROOT / "data" / "ctl_pos.json"
API = "http://127.0.0.1:17494"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_SERVER_RE = re.compile(r"-m\s+jarvis(\s|$)")


# ----------------------------------------------------------------- transport
def _api(method: str, path: str, timeout: float = 0.8) -> dict:
    data = b"" if method == "POST" else None
    req = urllib.request.Request(API + path, data=data, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def get_status(timeout: float = 0.4) -> dict | None:
    try:
        return _api("GET", "/status", timeout)
    except Exception:
        return None


def jarvis_pids() -> list[int]:
    try:
        import psutil
    except Exception:
        return []
    pids: list[int] = []
    me = os.getpid()
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (p.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            cmd = " ".join(p.info.get("cmdline") or []).lower()
            if _SERVER_RE.search(cmd) and p.pid != me:
                pids.append(p.pid)
        except Exception:
            continue
    return pids


def is_server_running() -> bool:
    return get_status() is not None or bool(jarvis_pids())


# ----------------------------------------------------------------- actions
def start_jarvis() -> str:
    if is_server_running():
        return "already running"
    exe = PYTHONW if PYTHONW.exists() else (ROOT / ".venv" / "Scripts" / "python.exe")
    subprocess.Popen(
        [str(exe), "-m", "jarvis"],
        cwd=str(ROOT),
        creationflags=NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    return "starting"


def stop_jarvis(wait: float = 6.0) -> str:
    try:
        _api("POST", "/shutdown", timeout=1.0)
    except Exception:
        pass
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not jarvis_pids() and get_status(0.2) is None:
            return "stopped"
        time.sleep(0.25)
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "jarvis.ps1"), "stop"],
            cwd=str(ROOT),
            creationflags=NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
        )
    except Exception:
        pass
    return "stopped"


def toggle_mute() -> dict | None:
    try:
        return _api("POST", "/toggle-mute", timeout=1.0)
    except Exception:
        return None


# ----------------------------------------------------------------- prefs
def load_prefs() -> dict:
    try:
        raw = json.loads(POS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return {}


def save_prefs(prefs: dict):
    try:
        POS_FILE.parent.mkdir(parents=True, exist_ok=True)
        POS_FILE.write_text(json.dumps(prefs), encoding="utf-8")
    except Exception:
        pass


# ----------------------------------------------------------------- geometry & palette
# Logical units (scaled by DPI / 96.0 on Windows so every screen is razor-sharp)
LOG_W, LOG_H = 384.0, 134.0
ORB_CX_R, ORB_CY, ORB_R = 67.0, 67.0, 44.0
ORB_CX_L = LOG_W - ORB_CX_R  # 317.0 (exact horizontal mirror)
ORBIT_R = ORB_R + 7.5
CAP_H = 68.0
CAP_R = CAP_H / 2.0
CAP_Y0 = ORB_CY - CAP_R
CAP_Y1 = ORB_CY + CAP_R
CAP_X0_R = ORB_CX_R - 6.0  # 61.0
CAP_X1_R = 362.0           # right cap center = 362 - 34 = 328 == END_CX_R
BTN_R = 16.0


def layout_for(side: str) -> dict[str, float]:
    """Return exact mirrored logical layout for 'right' or 'left' expansion."""
    if side == "left":
        return {
            "side": "left",
            "orb_cx": ORB_CX_L,          # 317
            "cap_x0": LOG_W - CAP_X1_R,  # 22
            "cap_x1": LOG_W - CAP_X0_R,  # 323
            "end_cx": LOG_W - 328.0,     # 56 (concentric with left cap)
            "mute_cx": LOG_W - 286.0,    # 98
            "div_x": LOG_W - 258.0,      # 126
            "text_x": 138.0,
            "text_right": LOG_W - 125.0, # 259 (121 px text width)
        }
    return {
        "side": "right",
        "orb_cx": ORB_CX_R,              # 67
        "cap_x0": CAP_X0_R,              # 61
        "cap_x1": CAP_X1_R,              # 362
        "end_cx": 328.0,                 # concentric with right cap
        "mute_cx": 286.0,
        "div_x": 258.0,
        "text_x": 125.0,
        "text_right": 246.0,             # 121 px text width
    }


# Accent colors (RGB 0..255)
FG = (242, 246, 252)
CYAN = (74, 218, 255)
TEAL = (72, 242, 216)
BLUE = (54, 138, 255)
AMBER = (255, 174, 66)
AMBER_HOT = (255, 226, 168)
RED = (236, 72, 72)
RED_HOVER = (248, 102, 102)
GREEN = (52, 206, 126)
GREEN_HOVER = (80, 226, 150)
SLATE = (146, 158, 178)


def _mode_accent(mode: str) -> tuple[np.ndarray, float]:
    if mode == "speaking":
        return np.array([1.00, 0.64, 0.22], dtype=np.float32), 0.56
    if mode == "thinking":
        return np.array([0.36, 0.68, 1.00], dtype=np.float32), 0.48
    if mode == "tool":
        return np.array([0.18, 0.90, 0.84], dtype=np.float32), 0.54
    if mode == "starting":
        return np.array([0.32, 0.84, 1.00], dtype=np.float32), 0.44
    if mode == "stopping":
        return np.array([1.00, 0.68, 0.28], dtype=np.float32), 0.44
    if mode in ("muted", "stopped"):
        return np.array([0.52, 0.58, 0.68], dtype=np.float32), 0.22
    return np.array([0.24, 0.84, 0.96], dtype=np.float32), 0.48


def _smoothstep(edge0: float, edge1: float, x):
    t = np.clip((x - edge0) / max(1e-6, edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _alpha_over(dst: np.ndarray, src: np.ndarray) -> np.ndarray:
    """Straight-alpha RGBA float32 [0..1] src composited over dst."""
    sa = src[..., 3:4]
    da = dst[..., 3:4]
    out_a = sa + da * (1.0 - sa)
    safe_a = np.where(out_a > 1e-6, out_a, 1.0)
    out_rgb = (src[..., :3] * sa + dst[..., :3] * da * (1.0 - sa)) / safe_a
    out = np.empty_like(dst)
    out[..., :3] = out_rgb
    out[..., 3:4] = out_a
    return out


def _blur_rgba(arr: np.ndarray, radius: float) -> np.ndarray:
    if radius <= 0.1:
        return arr
    pm = np.empty_like(arr)
    pm[..., :3] = arr[..., :3] * arr[..., 3:4]
    pm[..., 3:4] = arr[..., 3:4]
    u8 = np.clip(pm * 255.0 + 0.5, 0, 255).astype(np.uint8)
    img = Image.fromarray(u8, mode="RGBA").filter(ImageFilter.GaussianBlur(radius=radius))
    out_pm = np.asarray(img, dtype=np.float32) * (1.0 / 255.0)
    out = np.empty_like(out_pm)
    a = out_pm[..., 3:4]
    safe_a = np.where(a > 1e-5, a, 1.0)
    out[..., :3] = np.clip(out_pm[..., :3] / safe_a, 0.0, 1.0)
    out[..., 3:4] = np.clip(a, 0.0, 1.0)
    return out


def _blur_rgb(arr: np.ndarray, radius: float) -> np.ndarray:
    if radius <= 0.1:
        return arr
    u8 = np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.uint8)
    img = Image.fromarray(u8, mode="RGB").filter(ImageFilter.GaussianBlur(radius=radius))
    return np.asarray(img, dtype=np.float32) * (1.0 / 255.0)


def _to_premul_bgra_u8(rgba: np.ndarray) -> np.ndarray:
    a = np.clip(rgba[..., 3:4], 0.0, 1.0)
    rgb = np.clip(rgba[..., :3], 0.0, 1.0) * a * 255.0
    out = np.empty(rgba.shape, dtype=np.uint8)
    out[..., 0] = np.clip(rgb[..., 2] + 0.5, 0, 255).astype(np.uint8)
    out[..., 1] = np.clip(rgb[..., 1] + 0.5, 0, 255).astype(np.uint8)
    out[..., 2] = np.clip(rgb[..., 0] + 0.5, 0, 255).astype(np.uint8)
    out[..., 3] = np.clip(a[..., 0] * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return out


def _fmt_provider_tag(llm: dict | None) -> str:
    if not isinstance(llm, dict) or not llm:
        return ""
    prov = str(llm.get("last_provider") or "").strip().lower()
    if not prov or prov == "none":
        return ""
    if prov == "ollama":
        label = "local"
    else:
        label = prov[:10]
    lat = llm.get("last_latency_ms")
    if isinstance(lat, (int, float)) and lat > 0:
        if lat < 1000:
            return f"{label} {int(round(lat))}ms"
        return f"{label} {lat / 1000.0:.1f}s"
    return label


# ----------------------------------------------------------------- renderer
class GlassOrbRenderer:
    """High-craft 3D glass orb & frosted capsule renderer (numpy + PIL)."""

    def __init__(self, scale: float = 1.0):
        self.scale = float(scale)
        self.w = int(round(LOG_W * self.scale))
        self.h = int(round(LOG_H * self.scale))
        self.ss = 2

        self.orb_cy = ORB_CY * self.scale
        self.orb_r = ORB_R * self.scale
        self.orbit_r = ORBIT_R * self.scale

        # Patch dimensions centered on orb (local symmetric grids, reused for both sides!)
        pad = int(math.ceil((ORBIT_R + 19.0) * self.scale))
        self.pad = pad
        self.ow = min(self.w, pad * 2)
        self.oh = min(self.h, pad * 2)
        # Centered local coordinates for orb patch
        self._patch_cx = pad
        self._patch_cy = int(round(self.orb_cy))
        yy, xx = np.mgrid[0:self.oh, 0:self.ow].astype(np.float32)
        # Exact centered float coordinates relative to orb center
        self._px = xx + 0.5
        self._py = yy + 0.5
        self._dx = (self._px - self.ow * 0.5) / self.orb_r
        self._dy = (self._py - self.oh * 0.5) / self.orb_r
        self._rr = np.sqrt(self._dx * self._dx + self._dy * self._dy)
        self._ang = np.arctan2(self._dy, self._dx)

        # Inner wave patch inside sphere
        r_in = int(math.ceil(self.orb_r)) + 1
        self.iw = min(self.ow, r_in * 2)
        self.ih = min(self.oh, r_in * 2)
        self._in_x0 = (self.ow - self.iw) // 2
        self._in_y0 = (self.oh - self.ih) // 2
        iyy, ixx = np.mgrid[0:self.ih, 0:self.iw].astype(np.float32)
        norm_r = self.orb_r - 1.2 * self.scale
        self._idx = (ixx + 0.5 - self.iw * 0.5) / norm_r
        self._idy = (iyy + 0.5 - self.ih * 0.5) / norm_r
        self._irr = np.sqrt(self._idx * self._idx + self._idy * self._idy)
        self._iang = np.arctan2(self._idy, self._idx)
        self._u_1d = self._idx[0, :]
        self._y_col = self._idy[:, 0]
        self._inner_mask = 1.0 - _smoothstep(0.955, 1.0, self._irr)

        # Fonts
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        sf = self.scale * self.ss
        try:
            self.f_eye = ImageFont.truetype(str(fonts / "seguisb.ttf"), max(10, int(round(9.4 * sf))))
            self.f_tag = ImageFont.truetype(str(fonts / "segoeui.ttf"), max(9, int(round(8.2 * sf))))
            self.f_title = ImageFont.truetype(str(fonts / "seguisb.ttf"), max(12, int(round(13.8 * sf))))
        except Exception:
            self.f_eye = ImageFont.load_default()
            self.f_tag = ImageFont.load_default()
            self.f_title = ImageFont.load_default()

        # Precompute static orb layers (light source stays consistent upper-left on both sides!)
        self._orb_shadow = self._build_orb_shadow()
        self._orb_body = self._build_orb_body()
        self._orb_glass_top = self._build_orb_glass_overlay()
        self._orb_ring = self._build_orbit_ring()
        self._orb_contact_r = self._build_orb_contact_shadow()
        self._orb_contact_l = self._orb_contact_r[:, ::-1, :].copy()

        # Capsule full base (right & horizontally mirrored left)
        self._capsule_r = self._build_capsule_base()
        self._capsule_l = self._capsule_r[:, ::-1, :].copy()

        self._cap_xx = np.arange(self.w, dtype=np.float32)[None, :] + 0.5
        self._canvas_buf = np.zeros((self.h, self.w, 4), dtype=np.float32)

        # Static capsule overlay cache (eyebrow + title + divider + buttons)
        self._cap_static_key = None
        self._cap_static_rgba = None
        self._cap_static_ox = 0

    def _orb_patch_bounds(self, side: str) -> tuple[int, int, int, int]:
        cx = int(round((ORB_CX_L if side == "left" else ORB_CX_R) * self.scale))
        cy = int(round(ORB_CY * self.scale))
        x0 = max(0, cx - self.ow // 2)
        y0 = max(0, cy - self.oh // 2)
        x1 = x0 + self.ow
        y1 = y0 + self.oh
        if x1 > self.w:
            x0 = self.w - self.ow
            x1 = self.w
        if y1 > self.h:
            y0 = self.h - self.oh
            y1 = self.h
        return x0, y0, x1, y1

    # ---- precomputed layers ------------------------------------------------
    def _build_orb_shadow(self) -> np.ndarray:
        dy_off = self._dy - 0.14
        r_sh = np.sqrt(self._dx * self._dx + dy_off * dy_off)
        a = (1.0 - _smoothstep(0.75, 1.48, r_sh)) ** 1.7 * 0.52
        out = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        out[..., 0] = 0.02
        out[..., 1] = 0.03
        out[..., 2] = 0.06
        out[..., 3] = a
        return out

    def _build_orb_contact_shadow(self) -> np.ndarray:
        dx_s = self._dx - 0.12
        dy_s = self._dy - 0.04
        r_s = np.sqrt(dx_s * dx_s + dy_s * dy_s)
        a = (1.0 - _smoothstep(0.86, 1.24, r_s)) ** 1.6 * 0.45 * _smoothstep(0.0, 0.35, self._dx)
        out = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        out[..., 0] = 0.01
        out[..., 1] = 0.02
        out[..., 2] = 0.04
        out[..., 3] = a
        return out

    def _build_orb_body(self) -> np.ndarray:
        rr = self._rr
        mask = 1.0 - _smoothstep(0.985, 1.008, rr)
        ul = np.clip(1.0 - np.sqrt((self._dx + 0.35) ** 2 + (self._dy + 0.38) ** 2) * 0.88, 0.0, 1.0)
        edge_dark = _smoothstep(0.55, 0.98, rr)
        out = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        out[..., 0] = np.clip(0.045 + 0.065 * ul - 0.020 * edge_dark, 0.0, 1.0)
        out[..., 1] = np.clip(0.075 + 0.095 * ul - 0.025 * edge_dark, 0.0, 1.0)
        out[..., 2] = np.clip(0.130 + 0.120 * ul - 0.030 * edge_dark, 0.0, 1.0)
        out[..., 3] = mask * (0.87 + 0.08 * edge_dark)
        return out

    def _build_orb_glass_overlay(self) -> dict[str, np.ndarray]:
        dx, dy, rr, ang = self._dx, self._dy, self._rr, self._ang
        sphere_mask = 1.0 - _smoothstep(0.985, 1.01, rr)

        tx = (dx + 0.36) * 0.74 - (dy + 0.45) * 0.67
        ty = (dx + 0.36) * 0.67 + (dy + 0.45) * 0.74
        win = np.exp(-((tx / 0.46) ** 2 + (ty / 0.16) ** 2) * 1.45) * 0.46
        pin = np.exp(-((tx / 0.20) ** 2 + (ty / 0.085) ** 2) * 1.35) * 0.38
        dot = np.exp(-((dx + 0.16) ** 2 + (dy + 0.62) ** 2) / (0.036 ** 2)) * 0.40
        dome = np.exp(-(((dx + 0.04) / 0.60) ** 2 + ((dy + 0.74) / 0.21) ** 2) * 1.2) * 0.18
        bl = np.exp(-(((dx + 0.48) / 0.25) ** 2 + ((dy - 0.50) / 0.14) ** 2) * 1.5) * 0.11

        rim_band = np.exp(-((rr - 0.962) / 0.040) ** 2)
        rim_outer = np.exp(-((rr - 0.990) / 0.017) ** 2)
        ul_w = 0.45 + 0.55 * np.clip(np.cos(ang + 2.35), 0.0, 1.0) ** 1.4
        fresnel_a = (rim_band * 0.30 * ul_w + rim_outer * 0.48 * (0.45 + 0.55 * ul_w)) * sphere_mask

        white_a = np.clip((win + pin + dot + dome + bl) * sphere_mask + fresnel_a, 0.0, 0.92)
        spec_raw = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        spec_raw[..., 0] = 0.88
        spec_raw[..., 1] = 0.95
        spec_raw[..., 2] = 1.00
        spec_raw[..., 3] = white_a
        spec = _blur_rgba(spec_raw, radius=0.45 * self.scale)

        edge_a = np.exp(-((rr - 0.992) / 0.017) ** 2) * 0.55
        edge = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        edge[..., 0] = 0.72
        edge[..., 1] = 0.86
        edge[..., 2] = 0.98
        edge[..., 3] = edge_a
        neutral = _alpha_over(spec, edge)

        br_lobe = np.clip(np.cos(ang - 0.72), 0.0, 1.0) ** 2.2
        tl_lobe = np.clip(np.cos(ang + 2.35), 0.0, 1.0) ** 2.0
        inner_caustic = np.exp(-((rr - 0.895) / 0.075) ** 2) * br_lobe * 0.55 * sphere_mask
        tint_rim = (
            np.exp(-((rr - 0.968) / 0.036) ** 2) * (0.20 + 0.46 * br_lobe + 0.24 * tl_lobe) * sphere_mask
            + np.exp(-((rr - 0.83) / 0.17) ** 2) * (0.14 * br_lobe + 0.06) * sphere_mask
        )
        tint_mask = np.clip(inner_caustic + tint_rim, 0.0, 0.85)
        glow_mask = np.exp(-((np.maximum(0.0, rr - 0.93)) / 0.19) ** 2) * 0.28
        return {"neutral": neutral, "tint_mask": tint_mask, "glow_mask": glow_mask}

    def _build_orbit_ring(self) -> np.ndarray:
        r_px = self._rr * self.orb_r
        ring = np.exp(-((r_px - self.orbit_r) / (0.85 * self.scale)) ** 2)
        arc_mod = 0.28 + 0.42 * np.clip(np.sin(self._ang - 0.5) ** 2, 0.0, 1.0)
        return (ring * arc_mod).astype(np.float32)

    def _build_capsule_base(self) -> np.ndarray:
        s = self.scale
        ss = self.ss
        W, H = self.w * ss, self.h * ss
        x0, y0, x1, y1 = CAP_X0_R * s * ss, CAP_Y0 * s * ss, CAP_X1_R * s * ss, CAP_Y1 * s * ss
        cr = CAP_R * s * ss

        sh_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh_img)
        sd.rounded_rectangle((x0, y0 + 3.5 * s * ss, x1, y1 + 5.5 * s * ss), radius=cr, fill=(4, 6, 12, 145))
        sh_img = sh_img.filter(ImageFilter.GaussianBlur(radius=6.5 * s * ss))

        cap_mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(cap_mask).rounded_rectangle((x0, y0, x1, y1), radius=cr, fill=255)
        cw = max(1, int(math.ceil(x1 - x0)) + 2)
        ch = max(1, int(math.ceil(y1 - y0)) + 2)
        t_y = np.linspace(0.0, 1.0, ch, dtype=np.float32)[:, None]
        grad_arr = np.empty((ch, cw, 4), dtype=np.uint8)
        grad_arr[..., 0] = np.clip(34.0 * (1.0 - t_y) + 18.0 * t_y, 0, 255).astype(np.uint8)
        grad_arr[..., 1] = np.clip(42.0 * (1.0 - t_y) + 23.0 * t_y, 0, 255).astype(np.uint8)
        grad_arr[..., 2] = np.clip(54.0 * (1.0 - t_y) + 32.0 * t_y, 0, 255).astype(np.uint8)
        grad_arr[..., 3] = np.clip(216.0 * (1.0 - t_y) + 228.0 * t_y, 0, 255).astype(np.uint8)
        grad_img = Image.fromarray(grad_arr, mode="RGBA")

        body_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        body_layer.paste(grad_img, (int(round(x0)), int(round(y0))))
        sheen = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sheen).ellipse(
            (x0 + 20 * s * ss, y0 - 26 * s * ss, x1 - 14 * s * ss, y0 + 28 * s * ss),
            fill=(180, 210, 240, 20),
        )
        sheen = sheen.filter(ImageFilter.GaussianBlur(radius=9 * s * ss))
        body_layer = Image.alpha_composite(body_layer, sheen)
        out_body = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        out_body.paste(body_layer, (0, 0), cap_mask)

        rim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        rd = ImageDraw.Draw(rim)
        rw = max(1, int(round(1.15 * s * ss)))
        rd.rounded_rectangle((x0, y0, x1, y1), radius=cr, outline=(138, 162, 192, 68), width=rw)
        ins = max(1, int(round(1.3 * s * ss)))
        rd.rounded_rectangle(
            (x0 + ins, y0 + ins, x1 - ins, y1 - ins),
            radius=max(1, cr - ins),
            outline=(255, 255, 255, 16),
            width=max(1, ss // 2),
        )
        top_hl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        thd = ImageDraw.Draw(top_hl)
        sx0, sx1 = x0 + 22 * s * ss, x1 - cr * 0.65
        for i in range(24):
            u0, u1 = i / 24.0, (i + 1) / 24.0
            fade = max(0.0, math.sin(math.pi * 0.5 * (u0 + u1))) ** 0.75
            thd.line(
                (sx0 + (sx1 - sx0) * u0, y0 + rw * 0.4, sx0 + (sx1 - sx0) * u1, y0 + rw * 0.4),
                fill=(220, 238, 255, int(130 * fade)),
                width=rw,
            )
        thd.arc((x1 - 2 * cr, y0, x1, y1), start=270, end=330, fill=(210, 230, 250, 72), width=rw)
        top_hl = top_hl.filter(ImageFilter.GaussianBlur(radius=0.55 * ss))

        comp = Image.alpha_composite(sh_img, out_body)
        comp = Image.alpha_composite(comp, rim)
        comp = Image.alpha_composite(comp, top_hl)
        return np.asarray(comp.resize((self.w, self.h), Image.Resampling.LANCZOS), dtype=np.float32) * (1.0 / 255.0)

    # ---- mode interior visualizers ----------------------------------------
    def _finish_inner(self, rgb: np.ndarray, bloom_r: float = 3.0, gain: float = 0.98, bloom_g: float = 0.60) -> np.ndarray:
        bloom = _blur_rgb(np.clip(rgb * 0.82, 0.0, 1.0), radius=bloom_r * self.scale)
        total = np.clip(rgb * gain + bloom * bloom_g, 0.0, 1.0)
        lum = np.max(total, axis=2)
        a = np.clip(lum * 1.18, 0.0, 1.0) * self._inner_mask
        out = np.zeros((*total.shape[:2], 4), dtype=np.float32)
        safe = np.where(a > 1e-5, a, 1.0)[..., None]
        out[..., :3] = np.clip(total / safe, 0.0, 1.0)
        out[..., 3] = a
        return out

    def _render_ribbon_mesh(self, mode: str, t: float, amp: float) -> np.ndarray:
        u = self._u_1d
        yc = self._y_col[:, None]
        edge_taper = np.clip(1.0 - (u / 0.93) ** 2, 0.0, 1.0) ** 1.35
        center_lobe = 1.15 * np.exp(-((u / 0.30) ** 2))
        side_lobes = 0.58 * np.exp(-(((np.abs(u) - 0.54) / 0.19) ** 2))
        env = edge_taper * (0.06 + center_lobe + side_lobes)

        if mode == "stopped":
            gain, spd = 0.22, 0.8
            c_outer = np.array([0.28, 0.34, 0.44], dtype=np.float32)
            c_mid = np.array([0.44, 0.52, 0.64], dtype=np.float32)
            c_core = np.array([0.66, 0.74, 0.84], dtype=np.float32)
        else:  # listening (live mic level + Silero VAD probability blended in amp)
            live = max(0.0, (amp - 0.18) / 0.82)
            gain = 0.46 + 0.30 * live + 0.035 * math.sin(t * 2.0)
            spd = 2.5 + 3.2 * live
            c_outer = np.array([0.14, 0.46, 0.98], dtype=np.float32)
            c_mid = np.array([0.20, 0.88, 0.92], dtype=np.float32)
            c_core = np.array([0.74, 0.99, 0.99], dtype=np.float32)

        ph_base = t * spd
        rgb = np.zeros((self.ih, self.iw, 3), dtype=np.float32)
        n_strands = 9
        sigma = 0.0155 + 0.003 * (1.0 - min(1.0, amp))
        inv_2s2 = 1.0 / (2.0 * sigma * sigma)
        carrier = np.cos(u * math.pi * 2.15 + ph_base * 0.45) * 0.08 + np.sin(u * math.pi * 1.15 - ph_base * 0.35) * 0.05

        for k in range(n_strands):
            f = (k / (n_strands - 1)) * 2.0 - 1.0
            abs_f = abs(f)
            col = c_mid * (1.0 - abs_f * 0.80) + c_outer * (abs_f * 0.80)
            phase_k = ph_base * 0.72 + k * 0.24
            wa = env * gain * (0.14 + 0.86 * f) * (0.85 + 0.15 * np.sin(u * 6.8 + phase_k)) + carrier * env * 0.48
            wb = -env * gain * (0.14 + 0.86 * f) * (0.85 + 0.15 * np.cos(u * 7.5 - phase_k * 0.9 + 0.6)) - carrier * env * 0.40
            la = np.exp(-((yc - wa[None, :]) ** 2) * inv_2s2)
            lb = np.exp(-((yc - wb[None, :]) ** 2) * inv_2s2)
            w_str = (0.20 if abs_f < 0.88 else 0.34) * edge_taper[None, :]
            rgb += ((la + lb) * w_str)[..., None] * col[None, None, :]

        axis_wave = np.sin(u * 5.2 - ph_base * 0.6) * 0.022 * env
        axis_fade = (np.clip(1.0 - (u / 0.88) ** 2, 0.0, 1.0) ** 1.8)[None, :]
        axis_line = np.exp(-((yc - axis_wave[None, :]) ** 2) / (2.0 * 0.013 ** 2)) * axis_fade * 0.36
        rgb += axis_line[..., None] * c_core[None, None, :]

        neb = np.exp(-((yc / np.maximum(0.06, env * gain * 0.90)) ** 2)) * (edge_taper[None, :] ** 1.2) * 0.24
        rgb += neb[..., None] * (0.45 * c_outer + 0.55 * c_mid)[None, None, :]
        return self._finish_inner(rgb, bloom_r=3.0, gain=0.98, bloom_g=0.58)

    def _render_speaking_rings(self, t: float, amp: float) -> np.ndarray:
        rr = self._irr
        ang = self._iang
        live = max(0.0, min(1.0, amp))
        pulse = math.sin(t * 6.0) * 0.015 * (0.4 + live) + live * 0.032

        c_core = np.array([1.00, 0.91, 0.72], dtype=np.float32)
        c_inner = np.array([1.00, 0.74, 0.34], dtype=np.float32)
        c_outer = np.array([0.86, 0.46, 0.14], dtype=np.float32)

        rgb = np.zeros((self.ih, self.iw, 3), dtype=np.float32)
        core_ring = np.exp(-(((rr - (0.145 + 0.030 * live)) / 0.024) ** 2)) * (0.95 + 0.28 * live)
        core_dot = np.exp(-((rr / (0.065 + 0.014 * live)) ** 2)) * (0.45 + 0.20 * live)
        core_halo = np.exp(-((rr / (0.24 + 0.06 * live)) ** 2)) * (0.22 + 0.14 * live)
        rgb += core_ring[..., None] * c_core[None, None, :]
        rgb += core_dot[..., None] * c_inner[None, None, :]
        rgb += core_halo[..., None] * c_inner[None, None, :]

        radii = (0.26, 0.39, 0.52, 0.66, 0.80)
        travel = (t * (0.40 + 0.26 * live)) % 1.0
        cos2 = np.cos(ang) ** 2
        for i, base_r in enumerate(radii):
            u_i = i / (len(radii) - 1)
            ri = base_r + pulse * (0.55 + 0.95 * u_i) + 0.014 * math.sin(t * 3.8 + i * 1.15)
            wave_phase = (u_i - travel) % 1.0
            swell = 0.62 + 0.48 * math.exp(-((min(wave_phase, 1.0 - wave_phase) / 0.24) ** 2))
            width = 0.015 + 0.008 * u_i + 0.005 * live
            ring = np.exp(-(((rr - ri) / width) ** 2))
            fade_edge = 1.0 - 0.44 * (u_i ** 1.35)
            col = c_inner * (1.0 - u_i * 0.82) + c_outer * (u_i * 0.82)
            mod = (0.46 + 0.54 * cos2) if i >= 1 else (0.76 + 0.24 * cos2)
            rgb += (ring * swell * fade_edge * mod * (0.54 + 0.48 * live))[..., None] * col[None, None, :]

        wash = np.exp(-((rr / 0.82) ** 2)) * (0.10 + 0.08 * live)
        rgb += wash[..., None] * c_outer[None, None, :]
        return self._finish_inner(rgb, bloom_r=3.0, gain=0.98, bloom_g=0.62)

    def _render_thinking_arcs(self, t: float) -> np.ndarray:
        """Sweeping sapphire/cyan orbital comet arcs for LLM thinking."""
        rr = self._irr
        ang = self._iang
        c_deep = np.array([0.22, 0.48, 1.00], dtype=np.float32)
        c_bright = np.array([0.52, 0.88, 1.00], dtype=np.float32)
        c_head = np.array([0.88, 0.97, 1.00], dtype=np.float32)

        rgb = np.zeros((self.ih, self.iw, 3), dtype=np.float32)
        # Soft breathing inner neural core
        breathe = 0.86 + 0.14 * math.sin(t * 2.8)
        core = np.exp(-((rr / (0.13 * breathe)) ** 2)) * 0.72
        halo = np.exp(-((rr / 0.30) ** 2)) * 0.24
        rgb += core[..., None] * c_head[None, None, :]
        rgb += halo[..., None] * c_deep[None, None, :]

        # Three staggered orbital comet arcs (different radii, speeds & directions)
        arcs = (
            (0.29, 2.35, 0.0, 2.8, 0.025, c_bright),
            (0.49, -1.75, 1.9, 3.2, 0.023, c_deep * 0.35 + c_bright * 0.65),
            (0.68, 1.25, 3.7, 2.6, 0.020, c_deep * 0.55 + c_bright * 0.45),
        )
        for radius, spd, ph, tail_len, width, col in arcs:
            # Subtle elliptical shimmer via angle modulation
            r_mod = radius + 0.022 * np.sin(ang * 2.0 + t * 1.1 + ph)
            head = (t * spd + ph) % (2.0 * math.pi)
            diff = (head - ang) % (2.0 * math.pi) if spd > 0 else (ang - head) % (2.0 * math.pi)
            trail = np.exp(-diff * (2.2 / tail_len)) * (diff < tail_len + 1.0)
            head_dot = np.exp(-((diff / 0.16) ** 2)) * 1.05
            ring = np.exp(-(((rr - r_mod) / width) ** 2))
            rgb += (ring * trail * 0.96)[..., None] * col[None, None, :]
            rgb += (ring * head_dot)[..., None] * c_head[None, None, :]
            # Faint complete guide track
            rgb += (ring * 0.14)[..., None] * c_deep[None, None, :]

        return self._finish_inner(rgb, bloom_r=3.2, gain=0.98, bloom_g=0.65)

    def _render_tool_hud(self, t: float) -> np.ndarray:
        """Rotating segmented arc-reactor HUD compass while executing a tool."""
        rr = self._irr
        ang = self._iang
        c_teal = np.array([0.16, 0.92, 0.86], dtype=np.float32)
        c_cyan = np.array([0.42, 0.86, 1.00], dtype=np.float32)
        c_core = np.array([0.84, 1.00, 0.98], dtype=np.float32)

        rgb = np.zeros((self.ih, self.iw, 3), dtype=np.float32)
        # Outer 12-segment telemetry ring (clockwise)
        a_out = ang - t * 1.15
        seg_out = _smoothstep(0.05, 0.25, np.cos(a_out * 6.0))
        r_out = np.exp(-(((rr - 0.72) / 0.028) ** 2))
        rgb += (r_out * (0.14 + 0.76 * seg_out))[..., None] * c_teal[None, None, :]

        # Mid counter-rotating 4-arc calibration ring
        a_mid = ang + t * 1.75
        seg_mid = _smoothstep(0.25, 0.45, np.cos(a_mid * 2.0))
        r_mid = np.exp(-(((rr - 0.50) / 0.022) ** 2))
        rgb += (r_mid * (0.10 + 0.85 * seg_mid))[..., None] * c_cyan[None, None, :]

        # Cardinal micro-ticks bridging outer -> mid
        ticks = _smoothstep(0.96, 0.995, np.abs(np.cos(a_out * 2.0)))
        tick_band = _smoothstep(0.56, 0.59, rr) * (1.0 - _smoothstep(0.66, 0.69, rr))
        rgb += (ticks * tick_band * 0.78)[..., None] * c_core[None, None, :]

        # Inner lock ring + pulsing diamond core
        pulse = 0.92 + 0.08 * math.sin(t * 5.2)
        r_in = np.exp(-(((rr - 0.27 * pulse) / 0.020) ** 2))
        rgb += (r_in * 0.88)[..., None] * c_core[None, None, :]
        diam = np.abs(self._idx) + np.abs(self._idy)
        core = np.exp(-(((diam) / (0.13 * pulse)) ** 2)) * 0.85
        rgb += core[..., None] * c_core[None, None, :]

        # Soft radial aqua depth
        wash = np.exp(-((rr / 0.78) ** 2)) * 0.14
        rgb += wash[..., None] * c_teal[None, None, :]
        return self._finish_inner(rgb, bloom_r=2.8, gain=0.98, bloom_g=0.60)

    def _render_muted_calm(self, t: float) -> np.ndarray:
        """Minimal calm smoked glass with subtle flatline & delicate frosted mute bar."""
        u = self._u_1d
        yc = self._y_col[:, None]
        edge_fade = (np.clip(1.0 - (u / 0.72) ** 2, 0.0, 1.0) ** 1.6)[None, :]
        breathe = 0.76 + 0.24 * math.sin(t * 1.1)

        c_slate = np.array([0.52, 0.59, 0.70], dtype=np.float32)
        c_dim = np.array([0.36, 0.42, 0.52], dtype=np.float32)
        rgb = np.zeros((self.ih, self.iw, 3), dtype=np.float32)

        # Calm flatline filament
        line = np.exp(-((yc / 0.015) ** 2)) * edge_fade * 0.55 * breathe
        rgb += line[..., None] * c_slate[None, None, :]

        # Minimal faint double-echo resting curves
        for sign in (-1.0, 1.0):
            wave = sign * 0.055 * (1.0 - (u / 0.68) ** 2).clip(0.0, 1.0) ** 1.5
            echo = np.exp(-(((yc - wave[None, :]) / 0.014) ** 2)) * edge_fade * 0.24
            rgb += echo[..., None] * c_dim[None, None, :]

        # Subtle centered mute indicator slash (minimal frosted pill-bar)
        ux = self._idx
        uy = self._idy
        # Distance from diagonal segment (-0.20, -0.20) -> (0.20, 0.20)
        proj = np.clip((ux + uy) * 0.5, -0.20, 0.20)
        ds = np.sqrt((ux - proj) ** 2 + (uy - proj) ** 2)
        slash = (1.0 - _smoothstep(0.016, 0.032, ds)) * 0.52
        rgb += slash[..., None] * np.array([0.82, 0.64, 0.44], dtype=np.float32)[None, None, :]
        return self._finish_inner(rgb, bloom_r=2.2, gain=0.96, bloom_g=0.45)

    def _render_spinner(self, t: float, color_rgb) -> np.ndarray:
        rr = self._irr
        ang = self._iang
        head = (t * 4.8) % (2.0 * math.pi)
        diff = (head - ang) % (2.0 * math.pi)
        trail = np.exp(-diff * 1.65) * (diff < 3.8)
        ring = np.exp(-(((rr - 0.42) / 0.042) ** 2))
        col = np.array(color_rgb, dtype=np.float32) / 255.0
        rgb = (ring * trail)[..., None] * col[None, None, :]
        return self._finish_inner(rgb, bloom_r=3.0, gain=1.0, bloom_g=0.70)

    def _render_mode_interior(self, mode: str, t: float, mic_amp: float, far_amp: float) -> np.ndarray:
        if mode in ("starting", "stopping"):
            return self._render_spinner(t, (255, 190, 90) if mode == "stopping" else (90, 224, 255))
        if mode == "speaking":
            return self._render_speaking_rings(t, far_amp)
        if mode == "thinking":
            return self._render_thinking_arcs(t)
        if mode == "tool":
            return self._render_tool_hud(t)
        if mode == "muted":
            return self._render_muted_calm(t)
        return self._render_ribbon_mesh(mode, t, mic_amp)

    # ---- capsule vector overlay (supports both right & left sides) --------
    def _draw_mic_icon(self, d, cx, cy, s, color):
        lw = max(1, int(round(s * 0.11)))
        d.rounded_rectangle(
            (cx - s * 0.18, cy - s * 0.46, cx + s * 0.18, cy + s * 0.06),
            radius=max(1, int(round(s * 0.18))), fill=color,
        )
        d.arc((cx - s * 0.34, cy - s * 0.16, cx + s * 0.34, cy + s * 0.30),
              start=0, end=180, fill=color, width=lw)
        d.line((cx, cy + s * 0.28, cx, cy + s * 0.45), fill=color, width=lw)
        d.line((cx - s * 0.20, cy + s * 0.45, cx + s * 0.20, cy + s * 0.45), fill=color, width=lw)

    def _draw_slash(self, d, cx, cy, s, color):
        lw = max(1, int(round(s * 0.115)))
        p0 = (cx - s * 0.42, cy - s * 0.42)
        p1 = (cx + s * 0.42, cy + s * 0.42)
        d.line((p0, p1), fill=color, width=lw)
        rr = lw * 0.5
        for px, py in (p0, p1):
            d.ellipse((px - rr, py - rr, px + rr, py + rr), fill=color)

    def _draw_hangup_icon(self, d, cx, cy, s, color):
        lw = max(1, int(round(s * 0.18)))
        rx, ry = s * 0.48, s * 0.44
        oy = cy + s * 0.22
        d.arc((cx - rx, oy - ry, cx + rx, oy + ry), start=202, end=338, fill=color, width=lw)
        for ang_deg in (202, 338):
            a = math.radians(ang_deg)
            ex = cx + rx * math.cos(a)
            ey = oy + ry * math.sin(a)
            er = s * 0.155
            d.ellipse((ex - er, ey - er + s * 0.03, ex + er, ey + er + s * 0.03), fill=color)

    def _draw_play_icon(self, d, cx, cy, s, color):
        pts = [(cx - s * 0.26, cy - s * 0.39), (cx - s * 0.26, cy + s * 0.39), (cx + s * 0.42, cy)]
        d.polygon(pts, fill=color)

    def _build_capsule_static(self, view: dict, lay: dict[str, float]) -> tuple[int, np.ndarray]:
        s = self.scale
        ss = self.ss
        sf = s * ss
        side = lay["side"]
        if side == "right":
            ox = int(math.floor(ORB_CX_R * s))
            cw = self.w - ox
        else:
            ox = 0
            cw = int(math.ceil(ORB_CX_L * s))

        img = Image.new("RGBA", (cw * ss, self.h * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        def sx(x: float) -> float:
            return (x * s - ox) * ss

        def sy(y: float) -> float:
            return y * sf

        mode = view["mode"]
        title = view["title"]
        tcol = view["title_color"]
        hover = view["hover"]
        tag = view.get("telemetry_tag", "")
        mid_y = ORB_CY
        text_x = lay["text_x"]
        div_x = lay["div_x"]
        text_right = lay["text_right"]

        def _fit(txt: str, font, x0: float) -> str:
            max_px = max(12.0, (text_right - x0) * sf)
            if d.textlength(txt, font=font) <= max_px:
                return txt
            ell = "…"
            ell_w = d.textlength(ell, font=font)
            while txt and d.textlength(txt, font=font) + ell_w > max_px:
                txt = txt[:-1]
            return txt.rstrip() + ell

        if mode == "speaking":
            word, wcol = "SPEAKING", AMBER
        elif mode == "muted":
            word, wcol = "MUTED", AMBER
        elif mode == "stopped":
            word, wcol = "OFFLINE", SLATE
        elif mode == "starting":
            word, wcol = "STARTING", CYAN
        elif mode == "stopping":
            word, wcol = "STOPPING", AMBER
        elif mode == "tool":
            word, wcol = "ACTION", TEAL
        elif mode == "thinking":
            word, wcol = "THINKING", (130, 198, 255)
        else:
            word, wcol = "LIVE", (255, 162, 72)

        eye_pre = "J.A.R.V.I.S. • "
        eye_y = mid_y - 18.0
        d.text((sx(text_x), sy(eye_y)), eye_pre, font=self.f_eye, fill=(208, 216, 230, 240), anchor="lm")
        x_cur = text_x + d.textlength(eye_pre, font=self.f_eye) / sf
        w_fit = _fit(word, self.f_eye, x_cur)
        d.text((sx(x_cur), sy(eye_y)), w_fit, font=self.f_eye, fill=(*wcol, 255), anchor="lm")
        x_cur += d.textlength(w_fit, font=self.f_eye) / sf
        # Subtle micro-telemetry tag (e.g. " · groq 0.4s") only if it comfortably fits
        if tag and mode not in ("stopped", "starting", "stopping"):
            tag_txt = f" · {tag}"
            if (x_cur + d.textlength(tag_txt, font=self.f_tag) / sf) <= text_right + 4.0:
                d.text((sx(x_cur), sy(eye_y + 0.3)), tag_txt, font=self.f_tag, fill=(138, 152, 174, 195), anchor="lm")

        title_y = mid_y + 0.5
        tx = text_x
        if mode not in ("stopped", "starting", "stopping"):
            self._draw_mic_icon(d, sx(text_x + 5.5), sy(title_y), 12.0 * sf, (*tcol, 245))
            tx = text_x + 17.0
        d.text((sx(tx), sy(title_y)), _fit(title, self.f_title, tx),
               font=self.f_title, fill=(*tcol, 255), anchor="lm")

        # Vertical fading hairline divider
        dy0, dy1 = mid_y - 21.0, mid_y + 21.0
        for i in range(16):
            u0, u1 = i / 16.0, (i + 1) / 16.0
            fade = max(0.0, math.sin(math.pi * 0.5 * (u0 + u1))) ** 0.8
            d.line(
                (sx(div_x), sy(dy0 + (dy1 - dy0) * u0), sx(div_x), sy(dy0 + (dy1 - dy0) * u1)),
                fill=(140, 160, 188, int(82 * fade)),
                width=max(1, int(round(0.9 * sf))),
            )

        # Circular glass buttons
        for b in view["buttons"]:
            key = b["key"]
            cx, cy, br = b["cx"], b["cy"], b["r"]
            hov = hover == key
            rr = br + (0.8 if hov else 0.0)
            bx0, by0, bx1, by1 = sx(cx - rr), sy(cy - rr), sx(cx + rr), sy(cy + rr)
            if key == "mute":
                if b.get("muted"):
                    fill = (94, 68, 28, 195) if hov else (70, 50, 22, 175)
                    rim_c = (255, 190, 96, 155 if hov else 115)
                    ic = AMBER
                else:
                    fill = (82, 92, 108, 185) if hov else (58, 66, 78, 158)
                    rim_c = (195, 212, 232, 130 if hov else 88)
                    ic = (232, 238, 246)
                d.ellipse((bx0, by0, bx1, by1), fill=fill, outline=rim_c, width=max(1, int(round(1.0 * sf))))
                d.arc((bx0 + sf, by0 + sf, bx1 - sf, by1 - sf), start=210, end=330,
                      fill=(255, 255, 255, 52 if hov else 32), width=max(1, int(round(0.8 * sf))))
                self._draw_mic_icon(d, sx(cx), sy(cy - 0.5), 14.5 * sf, (*ic, 245))
                if b.get("muted"):
                    self._draw_slash(d, sx(cx), sy(cy - 0.5), 15.0 * sf, (*ic, 245))
            elif key == "primary":
                if b["kind"] == "stop":
                    fill = (68, 30, 34, 210) if hov else (36, 38, 46, 192)
                    rim_c = (242, 92, 96, 165 if hov else 96)
                    d.ellipse((bx0, by0, bx1, by1), fill=fill, outline=rim_c, width=max(1, int(round(1.0 * sf))))
                    d.arc((bx0 + sf, by0 + sf, bx1 - sf, by1 - sf), start=210, end=330,
                          fill=(255, 220, 220, 48 if hov else 28), width=max(1, int(round(0.8 * sf))))
                    self._draw_hangup_icon(d, sx(cx), sy(cy - 1.5), 15.5 * sf, (*(RED_HOVER if hov else RED), 255))
                else:
                    fill = (28, 72, 48, 210) if hov else (22, 48, 34, 192)
                    rim_c = (78, 224, 146, 165 if hov else 110)
                    d.ellipse((bx0, by0, bx1, by1), fill=fill, outline=rim_c, width=max(1, int(round(1.0 * sf))))
                    d.arc((bx0 + sf, by0 + sf, bx1 - sf, by1 - sf), start=210, end=330,
                          fill=(220, 255, 232, 48 if hov else 28), width=max(1, int(round(0.8 * sf))))
                    self._draw_play_icon(d, sx(cx + 0.8), sy(cy), 14.0 * sf, (*(GREEN_HOVER if hov else GREEN), 255))

        down = img.resize((cw, self.h), Image.Resampling.LANCZOS)
        return ox, np.asarray(down, dtype=np.float32) * (1.0 / 255.0)

    def _render_mini_waveform(self, mode: str, t: float, bars, lay: dict[str, float]) -> tuple[int, int, np.ndarray]:
        s = self.scale
        wx0 = int(math.floor(lay["text_x"] * s))
        wx1 = int(math.ceil(lay["text_right"] * s))
        wy0 = int(math.floor((ORB_CY + 9.0) * s))
        wy1 = int(math.ceil((ORB_CY + 30.0) * s))
        w = max(1, wx1 - wx0)
        h = max(1, wy1 - wy0)

        wamp = max(bars) if bars else 0.1
        if mode in ("muted", "stopped"):
            c1 = np.array([0.47, 0.53, 0.61], dtype=np.float32)
            c2 = np.array([0.36, 0.41, 0.49], dtype=np.float32)
            amp_px, spd = 1.2 * s, 1.5
        elif mode == "speaking":
            c1 = np.array([1.00, 0.88, 0.66], dtype=np.float32)
            c2 = np.array([1.00, 0.66, 0.24], dtype=np.float32)
            amp_px, spd = (2.4 + 4.8 * wamp) * s, 6.2
        elif mode == "tool":
            c1 = np.array([0.44, 0.98, 0.92], dtype=np.float32)
            c2 = np.array([0.16, 0.72, 0.78], dtype=np.float32)
            amp_px, spd = (2.6 + 2.4 * wamp) * s, 5.2
        elif mode == "thinking":
            c1 = np.array([0.61, 0.84, 1.00], dtype=np.float32)
            c2 = np.array([0.21, 0.54, 1.00], dtype=np.float32)
            amp_px, spd = (2.2 + 2.4 * wamp) * s, 3.8
        else:
            c1 = np.array([0.52, 0.96, 0.99], dtype=np.float32)
            c2 = np.array([0.19, 0.70, 0.88], dtype=np.float32)
            amp_px, spd = (2.0 + 4.6 * wamp) * s, 4.6

        u = np.linspace(0.0, 1.0, w, dtype=np.float32)
        sin_u = np.maximum(0.0, np.sin(math.pi * u))
        env = sin_u ** 1.15
        wy = (ORB_CY + 19.5) * s - wy0
        yy = np.arange(h, dtype=np.float32)[:, None] + 0.5
        y1 = wy + np.sin(u * 13.5 - t * spd) * amp_px * env
        y2 = wy - np.sin(u * 11.5 - t * spd * 0.85 + 0.8) * amp_px * 0.65 * env

        fade = (sin_u ** 0.75)[None, :]
        d1 = np.abs(yy - y1[None, :])
        d2 = np.abs(yy - y2[None, :])
        g1 = (np.exp(-((d1 / (0.95 * s)) ** 2)) * 0.92 + np.exp(-((d1 / (2.8 * s)) ** 2)) * 0.36) * fade
        g2 = (np.exp(-((d2 / (0.78 * s)) ** 2)) * 0.48 + np.exp(-((d2 / (2.2 * s)) ** 2)) * 0.18) * fade
        rgb = np.clip(g1[..., None] * c1[None, None, :] + g2[..., None] * c2[None, None, :], 0.0, 1.0)
        a = np.clip(np.max(rgb, axis=2) * 1.1, 0.0, 1.0)
        out = np.zeros((h, w, 4), dtype=np.float32)
        safe = np.where(a > 1e-5, a, 1.0)[..., None]
        out[..., :3] = np.clip(rgb / safe, 0.0, 1.0)
        out[..., 3] = a
        return wx0, wy0, out

    def _get_capsule_static(self, view: dict, lay: dict[str, float]) -> tuple[int, np.ndarray]:
        btns_key = tuple((b["key"], b.get("kind"), b.get("muted")) for b in view["buttons"])
        key = (lay["side"], view["mode"], view["title"], view["title_color"], view["hover"], view.get("telemetry_tag", ""), btns_key)
        if key != self._cap_static_key:
            self._cap_static_key = key
            self._cap_static_ox, self._cap_static_rgba = self._build_capsule_static(view, lay)
        return self._cap_static_ox, self._cap_static_rgba

    # ---- full frame composition -------------------------------------------
    def render_rgba(self, view: dict, t: float, expand: float = 0.0) -> np.ndarray:
        side = view.get("side", "right")
        lay = layout_for(side)
        mode = view["mode"]
        prev_mode = view.get("prev_mode") or mode
        morph = float(view.get("morph", 1.0))
        bars = view["bars"]
        mic_amp = float(view.get("mic_amp", max(bars) if bars else 0.1))
        far_amp = float(view.get("far_amp", max(bars) if bars else 0.1))
        expand = max(0.0, min(1.0, float(expand)))

        # Smoothly lerped accent & glow strength passed from controller (fallback to mode target)
        def_acc, def_glow = _mode_accent(mode)
        accent = view.get("accent")
        if accent is None:
            accent = def_acc
        glow_str = float(view.get("glow_str", def_glow))
        if mode == "speaking":
            glow_str = glow_str * 0.85 + 0.28 * far_amp
        elif mode == "listening":
            glow_str = glow_str * 0.90 + 0.24 * max(0.0, mic_amp - 0.16) + 0.05 * math.sin(t * 1.8)
        elif mode in ("thinking", "tool"):
            glow_str = glow_str + 0.08 * math.sin(t * 2.6)

        ox0, oy0, ox1, oy1 = self._orb_patch_bounds(side)
        canvas = self._canvas_buf
        canvas.fill(0.0)

        # 1. Expanded frosted-glass capsule (behind orb; smoothly glides rightward or leftward)
        if expand > 0.01:
            s = self.scale
            cap_base = self._capsule_l if side == "left" else self._capsule_r
            cs_base = self._orb_contact_l if side == "left" else self._orb_contact_r

            if expand >= 0.995:
                canvas[:] = cap_base
                ov_ox, ov = self._get_capsule_static(view, lay)
                ov_w = ov.shape[1]
                canvas[:, ov_ox:ov_ox + ov_w, :] = _alpha_over(canvas[:, ov_ox:ov_ox + ov_w, :], ov)
                wx0, wy0, w_patch = self._render_mini_waveform(mode, t, bars, lay)
                wh, ww = w_patch.shape[:2]
                canvas[wy0:wy0 + wh, wx0:wx0 + ww, :] = _alpha_over(canvas[wy0:wy0 + wh, wx0:wx0 + ww, :], w_patch)
                canvas[oy0:oy1, ox0:ox1] = _alpha_over(canvas[oy0:oy1, ox0:ox1], cs_base)
            else:
                if side == "right":
                    edge_start = (ORB_CX_R + ORB_R * 0.4) * s
                    cur_edge = edge_start + (CAP_X1_R * s - edge_start) * expand
                    reveal = 1.0 - _smoothstep(cur_edge - 2.0 * s, cur_edge + 12.0 * s, self._cap_xx)
                else:
                    edge_start = (ORB_CX_L - ORB_R * 0.4) * s
                    cur_edge = edge_start - (edge_start - lay["cap_x0"] * s) * expand
                    reveal = _smoothstep(cur_edge - 12.0 * s, cur_edge + 2.0 * s, self._cap_xx)

                cap_layer = cap_base.copy()
                cap_layer[..., 3] *= reveal * min(1.0, expand * 1.35)
                canvas[:] = cap_layer

                ui_alpha = float(_smoothstep(0.28, 0.92, np.array(expand)))
                if ui_alpha > 0.01:
                    ov_ox, ov_raw = self._get_capsule_static(view, lay)
                    ov_w = ov_raw.shape[1]
                    ov = ov_raw.copy()
                    ov[..., 3] *= ui_alpha * reveal[:, ov_ox:ov_ox + ov_w]
                    canvas[:, ov_ox:ov_ox + ov_w, :] = _alpha_over(canvas[:, ov_ox:ov_ox + ov_w, :], ov)
                    wx0, wy0, w_patch = self._render_mini_waveform(mode, t, bars, lay)
                    wh, ww = w_patch.shape[:2]
                    w_patch[..., 3] *= ui_alpha * reveal[:, wx0:wx0 + ww]
                    canvas[wy0:wy0 + wh, wx0:wx0 + ww, :] = _alpha_over(canvas[wy0:wy0 + wh, wx0:wx0 + ww, :], w_patch)

                cs_tmp = cs_base.copy()
                cs_tmp[..., 3] *= min(1.0, expand * 1.4)
                canvas[oy0:oy1, ox0:ox1] = _alpha_over(canvas[oy0:oy1, ox0:ox1], cs_tmp)

        # 2. Orb soft drop shadow + ambient glow
        patch = canvas[oy0:oy1, ox0:ox1]
        patch = _alpha_over(patch, self._orb_shadow)
        glow = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        glow[..., :3] = accent[None, None, :]
        glow[..., 3] = self._orb_glass_top["glow_mask"] * glow_str
        patch = _alpha_over(patch, glow)

        # 3. Obsidian translucent 3D glass sphere body
        patch = _alpha_over(patch, self._orb_body)

        # 4. Live visualizer interior with silky cross-morph between prev_mode -> mode
        curr_in = self._render_mode_interior(mode, t, mic_amp, far_amp)
        if morph < 0.995 and prev_mode != mode:
            e = float(_smoothstep(0.0, 1.0, np.array(morph)))
            prev_in = self._render_mode_interior(prev_mode, t, mic_amp, far_amp)
            prev_in[..., 3] *= (1.0 - e)
            curr_in[..., 3] *= e
            inner = _alpha_over(prev_in, curr_in)
        else:
            inner = curr_in

        ix0, iy0 = self._in_x0, self._in_y0
        patch[iy0:iy0 + self.ih, ix0:ix0 + self.iw] = _alpha_over(
            patch[iy0:iy0 + self.ih, ix0:ix0 + self.iw], inner
        )

        # 5. Tintable Fresnel / caustic bounce rim
        tint = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        tint[..., :3] = accent[None, None, :] * 0.90 + 0.10
        tint[..., 3] = self._orb_glass_top["tint_mask"] * (0.62 if mode not in ("muted", "stopped") else 0.25)
        patch = _alpha_over(patch, tint)

        # 6. Specular glass window highlights + razor outer rim
        patch = _alpha_over(patch, self._orb_glass_top["neutral"])

        # 7. Delicate outer orbital ring + satellite dots (hidden behind expanded capsule side)
        ring_col = np.clip(accent * 0.72 + np.array([0.28, 0.30, 0.34], dtype=np.float32), 0.0, 1.0)
        ring_rgba = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
        ring_rgba[..., :3] = ring_col[None, None, :]
        if expand > 0.01:
            if side == "right":
                keep = 1.0 - _smoothstep(0.05, 0.55, self._dx)
            else:
                keep = _smoothstep(-0.55, -0.05, self._dx)
            ring_rgba[..., 3] = self._orb_ring * (keep * (1.0 - 0.15 * expand) + (1.0 - keep) * (1.0 - expand))
        else:
            ring_rgba[..., 3] = self._orb_ring
        patch = _alpha_over(patch, ring_rgba)

        for ang0, spd, dr, glow_r in ((-0.72, 0.28, 2.3, 6.2), (2.42, 0.28, 1.6, 4.4)):
            ang_d = ang0 + t * spd
            cos_a = math.cos(ang_d)
            vis = 1.0
            if expand > 0.01:
                if side == "right" and cos_a > 0.05:
                    vis = max(0.0, 1.0 - expand * min(1.0, (cos_a - 0.05) / 0.45))
                elif side == "left" and cos_a < -0.05:
                    vis = max(0.0, 1.0 - expand * min(1.0, (-cos_a - 0.05) / 0.45))
            if vis < 0.02:
                continue
            ddx = self.ow * 0.5 + self.orbit_r * cos_a
            ddy = self.oh * 0.5 + self.orbit_r * math.sin(ang_d)
            d_px = np.sqrt((self._px - ddx) ** 2 + (self._py - ddy) ** 2)
            dot_g = np.exp(-((d_px / (glow_r * self.scale)) ** 2)) * 0.42 * vis
            dot_c = np.exp(-((d_px / (dr * self.scale)) ** 2)) * 0.96 * vis
            d_rgba = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
            d_rgba[..., :3] = np.clip(accent * 0.65 + 0.35, 0.0, 1.0)[None, None, :]
            d_rgba[..., 3] = np.clip(dot_g + dot_c, 0.0, 1.0)
            patch = _alpha_over(patch, d_rgba)

        # 8. Transient effects: speech-onset ping, barge-in shockwave, double-click mute pulse
        effects = view.get("effects") or ()
        for eff_kind, prog, col_rgb in effects:
            if not (0.0 <= prog < 1.0):
                continue
            e_col = np.array(col_rgb, dtype=np.float32)
            if eff_kind == "shock":
                # Fast bright burst ring exploding outward when user interrupts Jarvis
                r_ef = 0.25 + 1.18 * (1.0 - (1.0 - prog) ** 2.2)
                w_ef = 0.045 + 0.075 * (1.0 - prog)
                fade = (1.0 - prog) ** 1.45 * 0.95
            elif eff_kind == "ping":
                # Delicate speech-onset radar ripple just outside orb
                r_ef = 0.96 + 0.42 * (1.0 - (1.0 - prog) ** 2.0)
                w_ef = 0.032 + 0.018 * prog
                fade = (1.0 - prog) ** 1.7 * 0.72
            else:  # tactile double-click mute pulse
                r_ef = 0.85 + 0.48 * (1.0 - (1.0 - prog) ** 2.1)
                w_ef = 0.042 + 0.025 * (1.0 - prog)
                fade = (1.0 - prog) ** 1.5 * 0.82
            ef_a = np.exp(-(((self._rr - r_ef) / w_ef) ** 2)) * fade
            ef_rgba = np.zeros((self.oh, self.ow, 4), dtype=np.float32)
            ef_rgba[..., :3] = e_col[None, None, :]
            ef_rgba[..., 3] = np.clip(ef_a, 0.0, 1.0)
            patch = _alpha_over(patch, ef_rgba)

        canvas[oy0:oy1, ox0:ox1] = patch
        return canvas

    def render_image(self, view: dict, t: float, expand: float = 0.0) -> Image.Image:
        rgba = self.render_rgba(view, t, expand=expand)
        return Image.fromarray(np.clip(rgba * 255.0 + 0.5, 0, 255).astype(np.uint8), mode="RGBA")


# ----------------------------------------------------------------- shared controller state
class _Controller:
    def __init__(self, scale: float, expand_side: str = "auto", idle_dim: bool = True):
        self.scale = scale
        self.renderer = GlassOrbRenderer(scale=scale)
        self.shared = {"status": None, "procs": False, "stop_poll": False}
        self.poll_lock = threading.Lock()

        init_accent, init_glow = _mode_accent("listening")
        now_m = time.monotonic()
        self.ui = {
            "stopping": False, "stopping_t": 0.0,
            "starting": False, "starting_t": 0.0,
            "hover": None, "disp": 0.0, "far_disp": 0.0, "bars": [0.12] * 7,
            "btn_hits": {}, "primary_kind": None,
            "hover_pill": False, "leave_at": 0.0,
            "expand": 0.0,  # ALWAYS compact orb by default; expands only on hover
            "dragging": False,
            "visible": True, "prev_vis_mode": None,
            # Cross-morph animation state
            "mode": "listening", "prev_mode": "listening", "morph_t": 1.0, "morph_start": now_m - 1.0,
            "accent": init_accent.copy(), "glow_str": init_glow,
            # Transient event tracking
            "prev_speech": False, "prev_barge": None,
            "ping_start": -10.0, "shock_start": -10.0,
            "pulse_start": -10.0, "pulse_col": (0.30, 0.88, 1.00),
            # Smart UX prefs & idle ghosting
            "expand_side_pref": expand_side if expand_side in ("auto", "right", "left") else "auto",
            "side": "left" if expand_side == "left" else "right",
            "idle_dim": bool(idle_dim),
            "last_active_t": now_m,
            "opacity": 1.0,
        }
        self._poller_thread = threading.Thread(target=self._poller, daemon=True)
        self._poller_thread.start()

    def _poller(self):
        while not self.shared["stop_poll"]:
            st = get_status(0.25)
            with self.poll_lock:
                self.shared["status"] = st
                if st is not None:
                    self.shared["procs"] = True
            if st is not None:
                time.sleep(0.045)
            else:
                p = bool(jarvis_pids())
                with self.poll_lock:
                    self.shared["procs"] = p
                time.sleep(0.35)

    def _work(self, fn):
        def run():
            try:
                fn()
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def trigger_pulse(self, color_rgb=(0.30, 0.88, 1.00)):
        self.ui["pulse_start"] = time.monotonic()
        self.ui["pulse_col"] = color_rgb
        self.ui["last_active_t"] = time.monotonic()

    def on_mute(self):
        # Immediate tactile glass pulse predicting the flip
        cur_muted = self.ui["mode"] == "muted"
        self.trigger_pulse((0.30, 0.90, 1.00) if cur_muted else (1.00, 0.70, 0.28))
        self._work(toggle_mute)

    def on_primary(self):
        kind = self.ui.get("primary_kind") or "stop"
        if kind == "start":
            if self.ui["starting"]:
                return
            self.ui["starting"] = True
            self.ui["starting_t"] = time.time()
            self.trigger_pulse((0.32, 0.86, 0.56))
            self._work(start_jarvis)
        elif kind == "stop":
            if self.ui["stopping"]:
                return
            self.ui["stopping"] = True
            self.ui["stopping_t"] = time.time()
            self.trigger_pulse((0.96, 0.38, 0.38))
            self._work(stop_jarvis)

    def hit_button(self, px: float, py: float) -> str | None:
        lx = px / self.scale
        ly = py / self.scale
        for key, (cx, cy, hr) in self.ui["btn_hits"].items():
            if (lx - cx) ** 2 + (ly - cy) ** 2 <= hr ** 2:
                return key
        return None

    def hit_orb(self, px: float, py: float) -> bool:
        lx = px / self.scale
        ly = py / self.scale
        orb_cx = ORB_CX_L if self.ui["side"] == "left" else ORB_CX_R
        return (lx - orb_cx) ** 2 + (ly - ORB_CY) ** 2 <= (ORBIT_R + 3.0) ** 2

    def resolve_side(self, orb_scr_cx: float, screen_w: int) -> str:
        pref = self.ui["expand_side_pref"]
        if pref in ("right", "left"):
            return pref
        return "left" if orb_scr_cx > screen_w * 0.60 else "right"

    def step(self) -> tuple[np.ndarray, bool, bool, int]:
        """Advance state & render next frame. Returns (premul_bgra_u8, visible, is_hand, alpha_0_255)."""
        with self.poll_lock:
            st = self.shared["status"]
            procs = self.shared["procs"]
        now = time.time()
        t = time.monotonic()

        if self.ui["stopping"] and st is None and not procs:
            self.ui["stopping"] = False
        if self.ui["starting"] and st is not None:
            self.ui["starting"] = False
        if self.ui["starting"] and st is None and not procs and now - self.ui["starting_t"] > 4.0:
            self.ui["starting"] = False
        if self.ui["stopping"] and now - float(self.ui.get("stopping_t") or now) > 30.0:
            self.ui["stopping"] = False

        if self.ui["stopping"]:
            mode = "stopping"
        elif self.ui["starting"] and st is None:
            mode = "starting"
        elif st is not None:
            if st.get("muted"):
                mode = "muted"
            elif st.get("speaking") or st.get("state") == "speaking":
                mode = "speaking"
            elif st.get("state") == "tool":
                mode = "tool"
            elif st.get("processing") or st.get("state") == "thinking":
                mode = "thinking"
            else:
                mode = "listening"
        elif procs:
            mode = "starting"
        else:
            mode = "stopped"

        # Auto-hide when Jarvis stops (stay visible if launched while already stopped)
        if mode == "stopped":
            if self.ui["visible"] and self.ui["prev_vis_mode"] not in (None, "stopped"):
                self.ui["visible"] = False
        elif not self.ui["visible"]:
            self.ui["visible"] = True
        self.ui["prev_vis_mode"] = mode

        # Detect mode changes -> kick off smooth cross-morph (~280 ms)
        if mode != self.ui["mode"]:
            self.ui["prev_mode"] = self.ui["mode"]
            self.ui["mode"] = mode
            self.ui["morph_start"] = t
            self.ui["last_active_t"] = t
        morph = max(0.0, min(1.0, (t - self.ui["morph_start"]) / 0.28))
        self.ui["morph_t"] = morph

        # Smoothly lerp accent color & glow strength
        tgt_acc, tgt_glow = _mode_accent(mode)
        self.ui["accent"] = self.ui["accent"] + (tgt_acc - self.ui["accent"]) * 0.20
        self.ui["glow_str"] += (tgt_glow - self.ui["glow_str"]) * 0.18

        # True live audio signals from /status
        level = float((st or {}).get("level") or 0.0)
        vad_prob = float((st or {}).get("vad_prob") or 0.0)
        far_rms = float((st or {}).get("far_rms") or 0.0)
        speech = bool((st or {}).get("speech"))
        barge_ins = (st or {}).get("barge_ins")

        # Speech-onset radar ping (False -> True while listening)
        if speech and not self.ui["prev_speech"] and mode == "listening":
            self.ui["ping_start"] = t
            self.ui["last_active_t"] = t
        self.ui["prev_speech"] = speech

        # Barge-in shockwave burst (counter increment)
        if isinstance(barge_ins, int):
            if self.ui["prev_barge"] is not None and barge_ins > self.ui["prev_barge"]:
                self.ui["shock_start"] = t
                self.ui["last_active_t"] = t
            self.ui["prev_barge"] = barge_ins

        # Default compact orb ALWAYS; expand ONLY on hover
        hovering = self.ui["hover_pill"] or (t < self.ui["leave_at"])
        if hovering or self.ui["dragging"] or speech or mode != "listening":
            self.ui["last_active_t"] = t
        target_exp = 1.0 if hovering else 0.0
        cur_exp = self.ui["expand"]
        cur_exp += (target_exp - cur_exp) * (0.24 if target_exp > cur_exp else 0.16)
        if abs(cur_exp - target_exp) < 0.008:
            cur_exp = target_exp
        self.ui["expand"] = cur_exp

        # Gentle idle dimming (100% -> 68% after 12s silent idle listening)
        want_dim = self.ui["idle_dim"] and mode == "listening" and not hovering and (t - self.ui["last_active_t"] > 12.0)
        tgt_op = 0.68 if want_dim else 1.0
        self.ui["opacity"] += (tgt_op - self.ui["opacity"]) * (0.06 if tgt_op < self.ui["opacity"] else 0.24)
        alpha_u8 = int(round(max(120, min(255, self.ui["opacity"] * 255.0))))

        # Smooth dual-voice audio envelopes
        lvl_norm = max(0.0, min(1.0, (level - 0.005) / 0.095))
        mic_raw = max(lvl_norm, vad_prob * 0.72 * (0.28 + 0.72 * lvl_norm)) if mode == "listening" else 0.0
        self.ui["disp"] += (mic_raw - self.ui["disp"]) * (0.58 if mic_raw > self.ui["disp"] else 0.14)
        mic_amp = max(0.0, min(1.0, self.ui["disp"]))

        # Speaking energy from real far_rms (with subtle graceful fallback floor if audio driver gives 0)
        far_norm = max(0.0, min(1.0, (far_rms - 0.008) / 0.13))
        if mode == "speaking" and far_norm < 0.08:
            far_raw = 0.26 + 0.24 * (0.5 + 0.5 * math.sin(t * 7.8)) * (0.6 + 0.4 * math.sin(t * 3.1 + 0.7))
        else:
            far_raw = far_norm
        self.ui["far_disp"] += (far_raw - self.ui["far_disp"]) * (0.62 if far_raw > self.ui["far_disp"] else 0.16)
        far_amp = max(0.0, min(1.0, self.ui["far_disp"]))

        # Build mirrored layout & buttons
        side = self.ui["side"]
        lay = layout_for(side)
        mute_btn = None
        primary = None
        if mode == "listening":
            title, tcol = ("Hearing you…", (136, 232, 255)) if speech else ("Listening...", FG)
            mute_btn = dict(key="mute", cx=lay["mute_cx"], cy=ORB_CY, r=BTN_R, muted=False)
            primary = dict(key="primary", kind="stop", cx=lay["end_cx"], cy=ORB_CY, r=BTN_R)
        elif mode == "muted":
            title, tcol = "Muted", AMBER
            mute_btn = dict(key="mute", cx=lay["mute_cx"], cy=ORB_CY, r=BTN_R, muted=True)
            primary = dict(key="primary", kind="stop", cx=lay["end_cx"], cy=ORB_CY, r=BTN_R)
        elif mode == "speaking":
            title, tcol = "Speaking...", FG
            mute_btn = dict(key="mute", cx=lay["mute_cx"], cy=ORB_CY, r=BTN_R, muted=False)
            primary = dict(key="primary", kind="stop", cx=lay["end_cx"], cy=ORB_CY, r=BTN_R)
        elif mode == "tool":
            title, tcol = "Running tool...", (124, 244, 232)
            mute_btn = dict(key="mute", cx=lay["mute_cx"], cy=ORB_CY, r=BTN_R, muted=False)
            primary = dict(key="primary", kind="stop", cx=lay["end_cx"], cy=ORB_CY, r=BTN_R)
        elif mode == "thinking":
            title, tcol = "Thinking...", FG
            mute_btn = dict(key="mute", cx=lay["mute_cx"], cy=ORB_CY, r=BTN_R, muted=False)
            primary = dict(key="primary", kind="stop", cx=lay["end_cx"], cy=ORB_CY, r=BTN_R)
        elif mode == "starting":
            title, tcol = "Starting...", FG
        elif mode == "stopping":
            title, tcol = "Stopping...", AMBER
        else:
            title, tcol = "Jarvis is off", (206, 214, 228)
            primary = dict(key="primary", kind="start", cx=lay["end_cx"], cy=ORB_CY, r=BTN_R)

        # Mini-waveform bar targets driven by true energy
        n = len(self.ui["bars"])
        targets = []
        if mode == "listening":
            for i in range(n):
                pos = (i - (n - 1) / 2) / ((n - 1) / 2)
                shape = 0.42 + 0.58 * math.cos(pos * 1.15)
                amp = (0.14 + mic_amp * 1.10 * shape) if mic_amp > 0.04 else (0.12 + 0.05 * math.sin(t * 2.1 + i * 0.72))
                targets.append(max(0.04, min(1.0, amp)))
        elif mode == "speaking":
            for i in range(n):
                pos = (i - (n - 1) / 2) / ((n - 1) / 2)
                v = 0.5 + 0.5 * math.sin(t * 7.2 + i * 0.86)
                shape = 0.55 + 0.45 * math.cos(pos * 1.3)
                targets.append(max(0.10, min(1.0, 0.14 + far_amp * (0.65 + 0.45 * v) * shape)))
        elif mode == "tool":
            for i in range(n):
                targets.append(0.30 + 0.22 * (0.5 + 0.5 * math.sin(t * 6.4 - i * 1.1)))
        elif mode == "thinking":
            for i in range(n):
                targets.append(0.20 + 0.14 * (0.5 + 0.5 * math.sin(t * 5.0 - i * 0.95)))
        elif mode == "muted":
            targets = [0.06] * n
        elif mode in ("starting", "stopping"):
            targets = [0.0] * n
        else:
            targets = [0.05] * n
        for i in range(n):
            self.ui["bars"][i] += (targets[i] - self.ui["bars"][i]) * 0.42

        buttons = [b for b in (mute_btn, primary) if b is not None] if cur_exp > 0.55 else []
        valid = {b["key"] for b in buttons}
        hover = self.ui["hover"] if self.ui["hover"] in valid else None
        self.ui["hover"] = hover
        self.ui["btn_hits"] = {b["key"]: (b["cx"], b["cy"], b["r"] + 6.0) for b in buttons}
        self.ui["primary_kind"] = primary["kind"] if primary else None

        # Active transient radial effects
        effects = []
        ping_p = (t - self.ui["ping_start"]) / 0.62
        if 0.0 <= ping_p < 1.0:
            effects.append(("ping", ping_p, (0.30, 0.90, 1.00)))
        shock_p = (t - self.ui["shock_start"]) / 0.48
        if 0.0 <= shock_p < 1.0:
            effects.append(("shock", shock_p, (0.78, 0.98, 1.00)))
        pulse_p = (t - self.ui["pulse_start"]) / 0.42
        if 0.0 <= pulse_p < 1.0:
            effects.append(("pulse", pulse_p, self.ui["pulse_col"]))

        view = {
            "side": side,
            "mode": mode,
            "prev_mode": self.ui["prev_mode"],
            "morph": morph,
            "accent": self.ui["accent"],
            "glow_str": self.ui["glow_str"],
            "mic_amp": mic_amp,
            "far_amp": far_amp,
            "title": title,
            "title_color": tcol,
            "telemetry_tag": _fmt_provider_tag((st or {}).get("llm")),
            "bars": list(self.ui["bars"]),
            "hover": hover,
            "buttons": buttons,
            "effects": effects,
        }
        rgba = self.renderer.render_rgba(view, t, expand=cur_exp)
        return _to_premul_bgra_u8(rgba), self.ui["visible"], (hover is not None), alpha_u8


# ----------------------------------------------------------------- Win32 layered window
def _enable_dpi_awareness() -> float:
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        dpi = float(user32.GetDpiForSystem())
        if dpi > 0:
            return max(1.0, min(2.0, dpi / 96.0))
    except Exception:
        pass
    return 1.0


def _run_win32():
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    # Single-instance guard BEFORE creating textures or threads
    _mutex = kernel32.CreateMutexW(None, False, "Local\\JarvisGlassOrbSingleInstance")
    if _mutex and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(_mutex)
        return

    scale = _enable_dpi_awareness()
    prefs = load_prefs()
    ctrl = _Controller(
        scale=scale,
        expand_side=str(prefs.get("expand_side") or "auto"),
        idle_dim=bool(prefs.get("idle_dim", True)),
    )
    W, H = ctrl.renderer.w, ctrl.renderer.h

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class TRACKMOUSEEVENT(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("hwndTrack", wintypes.HWND),
            ("dwHoverTime", wintypes.DWORD),
        ]

    # Explicit 64-bit safe prototypes
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadCursorW.restype = wintypes.HANDLE
    user32.SetCursor.argtypes = [wintypes.HANDLE]
    user32.SetCursor.restype = wintypes.HANDLE
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
        wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
        ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL
    user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
    user32.TrackMouseEvent.restype = wintypes.BOOL
    user32.SetCapture.argtypes = [wintypes.HWND]
    user32.SetCapture.restype = wintypes.HWND
    user32.ReleaseCapture.argtypes = []
    user32.ReleaseCapture.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP

    # Constants
    CS_DBLCLKS = 0x0008
    WS_POPUP = 0x80000000
    WS_EX_LAYERED = 0x00080000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    SW_SHOWNOACTIVATE = 4
    SW_HIDE = 0
    ULW_ALPHA = 2
    AC_SRC_OVER = 0
    AC_SRC_ALPHA = 1
    TME_LEAVE = 2
    IDC_ARROW = ctypes.cast(32512, wintypes.LPCWSTR)
    IDC_HAND = ctypes.cast(32649, wintypes.LPCWSTR)

    MF_STRING = 0x0000
    MF_CHECKED = 0x0008
    MF_POPUP = 0x0010
    MF_GRAYED = 0x0001
    MF_SEPARATOR = 0x0800
    TPM_RETURNCMD = 0x0100
    TPM_RIGHTBUTTON = 0x0002

    ID_MUTE = 101
    ID_ADMIN = 102
    ID_DIM = 103
    ID_SIDE_AUTO = 110
    ID_SIDE_RIGHT = 111
    ID_SIDE_LEFT = 112
    ID_TOGGLE_SERVER = 120
    ID_CLOSE = 121

    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_SETCURSOR = 0x0020
    WM_TIMER = 0x0113
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_MOUSELEAVE = 0x02A3

    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)

    # Restore exact orb center (supports legacy {x, y} and new {orb_x, orb_y})
    def _orb_offset_x(side: str) -> float:
        return (ORB_CX_L if side == "left" else ORB_CX_R) * scale

    orb_scr_y = ORB_CY * scale + 18.0 * scale
    if "orb_x" in prefs and "orb_y" in prefs:
        orb_scr_x = float(prefs["orb_x"])
        orb_scr_y = float(prefs["orb_y"])
    elif "x" in prefs and "y" in prefs:
        orb_scr_x = float(prefs["x"]) + ORB_CX_R * scale
        orb_scr_y = float(prefs["y"]) + ORB_CY * scale
    else:
        orb_scr_x = sw * 0.5

    orb_scr_x = max(ORB_R * scale + 8, min(sw - ORB_R * scale - 8, orb_scr_x))
    orb_scr_y = max(ORB_R * scale + 8, min(sh - ORB_R * scale - 8, orb_scr_y))
    ctrl.ui["side"] = ctrl.resolve_side(orb_scr_x, sw)
    pos = [int(round(orb_scr_x - _orb_offset_x(ctrl.ui["side"]))), int(round(orb_scr_y - ORB_CY * scale))]

    def _save_all():
        ox = pos[0] + _orb_offset_x(ctrl.ui["side"])
        oy = pos[1] + ORB_CY * scale
        save_prefs({
            "x": int(pos[0]),
            "y": int(pos[1]),
            "orb_x": int(round(ox)),
            "orb_y": int(round(oy)),
            "expand_side": ctrl.ui["expand_side_pref"],
            "idle_dim": bool(ctrl.ui["idle_dim"]),
        })

    def _apply_side_keeping_orb(new_side: str):
        if new_side == ctrl.ui["side"]:
            return
        cur_ox = pos[0] + _orb_offset_x(ctrl.ui["side"])
        ctrl.ui["side"] = new_side
        pos[0] = int(round(cur_ox - _orb_offset_x(new_side)))

    def _snap_position():
        ox = pos[0] + _orb_offset_x(ctrl.ui["side"])
        oy = pos[1] + ORB_CY * scale
        margin = (ORB_R + 14.0) * scale
        snap_d = 24.0 * scale
        if abs(ox - margin) < snap_d:
            ox = margin
        elif abs(ox - (sw - margin)) < snap_d:
            ox = sw - margin
        elif abs(ox - sw * 0.5) < snap_d * 1.15 and oy < sh * 0.25:
            ox = sw * 0.5
        if abs(oy - margin) < snap_d:
            oy = margin
        elif abs(oy - (sh - margin)) < snap_d:
            oy = sh - margin
        ox = max(ORB_R * scale + 6, min(sw - ORB_R * scale - 6, ox))
        oy = max(ORB_R * scale + 6, min(sh - ORB_R * scale - 6, oy))
        new_side = ctrl.resolve_side(ox, sw)
        ctrl.ui["side"] = new_side
        pos[0] = int(round(ox - _orb_offset_x(new_side)))
        pos[1] = int(round(oy - ORB_CY * scale))

    cur_arrow = user32.LoadCursorW(None, IDC_ARROW)
    cur_hand = user32.LoadCursorW(None, IDC_HAND)
    state = {
        "shown": True, "hand": False, "tracking": False,
        "drag_origin": None, "drag_moved": False,
        "press_btn": None, "press_pt": None, "dblclk_ignore": False,
    }

    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = W
    bmi.bmiHeader.biHeight = -H
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0
    bits_ptr = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc_screen, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
    old_obj = gdi32.SelectObject(hdc_mem, hbmp)
    user32.ReleaseDC(None, hdc_screen)
    buf_bytes = W * H * 4
    pt_src = wintypes.POINT(0, 0)
    sz_wnd = wintypes.SIZE(W, H)

    def _cursor_over_widget() -> bool:
        cur = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(cur)):
            return False
        lx = (cur.x - pos[0]) / scale
        ly = (cur.y - pos[1]) / scale
        side = ctrl.ui["side"]
        lay = layout_for(side)
        if (lx - lay["orb_cx"]) ** 2 + (ly - ORB_CY) ** 2 <= (ORBIT_R + 4.0) ** 2:
            return True
        exp = ctrl.ui["expand"]
        if exp > 0.05:
            if side == "right":
                cur_x1 = lay["orb_cx"] + ORB_R * 0.4 + (lay["cap_x1"] - (lay["orb_cx"] + ORB_R * 0.4)) * exp + 6.0
                if (lay["orb_cx"] <= lx <= cur_x1) and (CAP_Y0 - 6.0 <= ly <= CAP_Y1 + 6.0):
                    return True
            else:
                cur_x0 = lay["orb_cx"] - ORB_R * 0.4 - (lay["orb_cx"] - ORB_R * 0.4 - lay["cap_x0"]) * exp - 6.0
                if (cur_x0 <= lx <= lay["orb_cx"]) and (CAP_Y0 - 6.0 <= ly <= CAP_Y1 + 6.0):
                    return True
        return False

    def push_frame(hwnd):
        if ctrl.ui["hover_pill"] and not ctrl.ui["dragging"] and not _cursor_over_widget():
            ctrl.ui["hover_pill"] = False
            ctrl.ui["hover"] = None
            state["tracking"] = False
        bgra, visible, is_hand, alpha_u8 = ctrl.step()
        state["hand"] = is_hand
        if visible != state["shown"]:
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE if visible else SW_HIDE)
            state["shown"] = visible
        if not visible:
            return
        ctypes.memmove(bits_ptr, bgra.ctypes.data, buf_bytes)
        pt_dst = wintypes.POINT(int(pos[0]), int(pos[1]))
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, alpha_u8, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(hwnd, None, ctypes.byref(pt_dst), ctypes.byref(sz_wnd),
                                   hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)

    def _show_context_menu(hwnd):
        menu = user32.CreatePopupMenu()
        sub = user32.CreatePopupMenu()
        mode_label = {
            "listening": "Listening", "speaking": "Speaking", "thinking": "Thinking",
            "tool": "Running tool", "muted": "Muted", "starting": "Starting",
            "stopping": "Stopping", "stopped": "Offline",
        }.get(ctrl.ui["mode"], "Live")
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, f"J.A.R.V.I.S. — {mode_label}")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_MUTE, "Unmute  (F9)" if ctrl.ui["mode"] == "muted" else "Mute  (F9)")
        user32.AppendMenuW(menu, MF_STRING, ID_ADMIN, "Open Admin Panel")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        cur_pref = ctrl.ui["expand_side_pref"]
        user32.AppendMenuW(sub, MF_STRING | (MF_CHECKED if cur_pref == "auto" else 0), ID_SIDE_AUTO, "Auto (Edge-aware)")
        user32.AppendMenuW(sub, MF_STRING | (MF_CHECKED if cur_pref == "right" else 0), ID_SIDE_RIGHT, "Expand Right")
        user32.AppendMenuW(sub, MF_STRING | (MF_CHECKED if cur_pref == "left" else 0), ID_SIDE_LEFT, "Expand Left")
        user32.AppendMenuW(menu, MF_POPUP, ctypes.cast(sub, ctypes.c_void_p).value or 0, "Capsule Direction")
        user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if ctrl.ui["idle_dim"] else 0), ID_DIM, "Idle Dimming")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        is_off = ctrl.ui["mode"] == "stopped"
        user32.AppendMenuW(menu, MF_STRING, ID_TOGGLE_SERVER, "Start Jarvis" if is_off else "Stop Jarvis")
        user32.AppendMenuW(menu, MF_STRING, ID_CLOSE, "Close Widget")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
        user32.DestroyMenu(menu)

        if cmd == ID_MUTE:
            ctrl.on_mute()
        elif cmd == ID_ADMIN:
            try:
                webbrowser.open(f"{API}/admin")
            except Exception:
                pass
        elif cmd == ID_DIM:
            ctrl.ui["idle_dim"] = not ctrl.ui["idle_dim"]
            ctrl.ui["last_active_t"] = time.monotonic()
            _save_all()
        elif cmd in (ID_SIDE_AUTO, ID_SIDE_RIGHT, ID_SIDE_LEFT):
            ctrl.ui["expand_side_pref"] = {ID_SIDE_AUTO: "auto", ID_SIDE_RIGHT: "right", ID_SIDE_LEFT: "left"}[cmd]
            ox = pos[0] + _orb_offset_x(ctrl.ui["side"])
            _apply_side_keeping_orb(ctrl.resolve_side(ox, sw))
            _save_all()
            push_frame(hwnd)
        elif cmd == ID_TOGGLE_SERVER:
            ctrl.ui["primary_kind"] = "start" if is_off else "stop"
            ctrl.on_primary()
        elif cmd == ID_CLOSE:
            ctrl.shared["stop_poll"] = True
            user32.KillTimer(hwnd, 1)
            user32.PostQuitMessage(0)

    def _xy(lparam):
        return ctypes.c_short(lparam & 0xFFFF).value, ctypes.c_short((lparam >> 16) & 0xFFFF).value

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_TIMER:
            push_frame(hwnd)
            return 0
        if msg == WM_SETCURSOR:
            user32.SetCursor(cur_hand if state["hand"] else cur_arrow)
            return 1
        if msg == WM_MOUSEMOVE:
            x, y = _xy(lparam)
            if not state["tracking"]:
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0)
                user32.TrackMouseEvent(ctypes.byref(tme))
                state["tracking"] = True
            ctrl.ui["hover_pill"] = True
            if state["drag_origin"] is not None:
                cur = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(cur))
                px0, py0 = state["press_pt"]
                if not state["drag_moved"] and (abs(cur.x - px0) > 4 or abs(cur.y - py0) > 4):
                    state["drag_moved"] = True
                    ctrl.ui["dragging"] = True
                if state["drag_moved"]:
                    dx, dy = state["drag_origin"]
                    nx = cur.x - dx
                    ny = cur.y - dy
                    ox = max(ORB_R * scale + 6, min(sw - ORB_R * scale - 6, nx + _orb_offset_x(ctrl.ui["side"])))
                    oy = max(ORB_R * scale + 6, min(sh - ORB_R * scale - 6, ny + ORB_CY * scale))
                    pos[0] = int(round(ox - _orb_offset_x(ctrl.ui["side"])))
                    pos[1] = int(round(oy - ORB_CY * scale))
                    push_frame(hwnd)
                return 0
            hit = ctrl.hit_button(x, y)
            if hit != ctrl.ui["hover"]:
                ctrl.ui["hover"] = hit
                state["hand"] = hit is not None
                user32.SetCursor(cur_hand if state["hand"] else cur_arrow)
            return 0
        if msg == WM_MOUSELEAVE:
            state["tracking"] = False
            ctrl.ui["hover_pill"] = False
            ctrl.ui["leave_at"] = time.monotonic() + 0.14
            ctrl.ui["hover"] = None
            state["hand"] = False
            return 0
        if msg == WM_LBUTTONDBLCLK:
            x, y = _xy(lparam)
            if ctrl.hit_button(x, y) is None and ctrl.hit_orb(x, y):
                state["dblclk_ignore"] = True
                ctrl.on_mute()
            return 0
        if msg == WM_LBUTTONDOWN:
            if state["dblclk_ignore"]:
                return 0
            x, y = _xy(lparam)
            ctrl.ui["hover_pill"] = True
            hit = ctrl.hit_button(x, y)
            state["press_btn"] = hit
            state["drag_moved"] = False
            cur = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(cur))
            state["press_pt"] = (cur.x, cur.y)
            state["drag_origin"] = (cur.x - pos[0], cur.y - pos[1])
            user32.SetCapture(hwnd)
            return 0
        if msg == WM_LBUTTONUP:
            if state["dblclk_ignore"]:
                state["dblclk_ignore"] = False
                return 0
            user32.ReleaseCapture()
            moved = state["drag_moved"]
            btn = state["press_btn"]
            state["drag_origin"] = None
            state["press_btn"] = None
            state["drag_moved"] = False
            ctrl.ui["dragging"] = False
            if moved:
                _snap_position()
                _save_all()
                push_frame(hwnd)
            elif btn is not None:
                x, y = _xy(lparam)
                if ctrl.hit_button(x, y) == btn:
                    if btn == "mute":
                        ctrl.on_mute()
                    elif btn == "primary":
                        ctrl.on_primary()
            return 0
        if msg == WM_RBUTTONUP:
            _show_context_menu(hwnd)
            return 0
        if msg in (WM_CLOSE, WM_DESTROY):
            ctrl.shared["stop_poll"] = True
            user32.KillTimer(hwnd, 1)
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    proc_ref = WNDPROC(wnd_proc)
    hinst = kernel32.GetModuleHandleW(None)
    cls_name = "JarvisGlassOrb"
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.style = CS_DBLCLKS
    wc.lpfnWndProc = proc_ref
    wc.hInstance = hinst
    wc.hCursor = cur_arrow
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        cls_name, "Jarvis", WS_POPUP,
        pos[0], pos[1], W, H,
        None, None, hinst, None,
    )
    if not hwnd:
        raise SystemExit("Failed to create Jarvis Control layered window")

    push_frame(hwnd)
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    user32.SetTimer(hwnd, 1, 33, None)

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        ctrl.shared["stop_poll"] = True
        gdi32.SelectObject(hdc_mem, old_obj)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        if _mutex:
            kernel32.CloseHandle(_mutex)


def main():
    if os.name == "nt":
        _run_win32()
    else:
        raise SystemExit("Jarvis glass orb UI requires Windows UpdateLayeredWindow")


if __name__ == "__main__":
    main()
