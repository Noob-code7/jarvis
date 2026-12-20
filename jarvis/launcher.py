"""Single-click launcher: starts both Jarvis server and the floating Control pill (if not already running)."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_SERVER_RE = re.compile(r"-m\s+jarvis(\s|$)")
_CTL_RE = re.compile(r"-m\s+jarvis\.ctl(\s|$)")


def _running() -> tuple[bool, bool]:
    server = False
    ctl = False
    try:
        import psutil

        me = os.getpid()
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if p.pid == me:
                    continue
                name = (p.info.get("name") or "").lower()
                if not name.startswith("python"):
                    continue
                cmd = " ".join(p.info.get("cmdline") or []).lower()
                if _CTL_RE.search(cmd):
                    ctl = True
                elif _SERVER_RE.search(cmd):
                    server = True
            except Exception:
                continue
    except Exception:
        pass
    return server, ctl


def _spawn(module: str):
    exe = PYTHONW if PYTHONW.exists() else (ROOT / ".venv" / "Scripts" / "python.exe")
    subprocess.Popen(
        [str(exe), "-m", module],
        cwd=str(ROOT),
        creationflags=NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def main():
    server_up, ctl_up = _running()
    if not server_up:
        _spawn("jarvis")
    if not ctl_up:
        _spawn("jarvis.ctl")


if __name__ == "__main__":
    main()
