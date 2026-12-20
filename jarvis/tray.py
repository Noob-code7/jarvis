"""System tray icon for Jarvis (listening / muted states)."""
from __future__ import annotations

import os
import threading

from .config import LOG_DIR


def _make_images():
    from PIL import Image, ImageDraw

    def base(muted: bool):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        if muted:
            d.ellipse((2, 2, 62, 62), fill=(10, 18, 30, 255), outline=(120, 130, 150, 255), width=3)
            d.rounded_rectangle((25, 14, 39, 40), radius=7, outline=(170, 180, 198, 255), width=4)
            d.line((15, 51, 49, 13), fill=(255, 95, 95, 255), width=5)
        else:
            d.ellipse((2, 2, 62, 62), fill=(10, 18, 30, 255), outline=(0, 200, 255, 255), width=3)
            d.arc((16, 16, 48, 48), start=35, end=325, fill=(0, 220, 255, 255), width=4)
            d.ellipse((27, 27, 37, 37), fill=(0, 220, 255, 255))
        return img

    return base(False), base(True)


def set_tray_state(icon, muted: bool):
    """Update the tray icon/tooltip for the muted state (safe to call from any thread)."""
    if icon is None:
        return
    try:
        imgs = getattr(icon, "_jarvis_imgs", None)
        if imgs is None:
            return
        icon.icon = imgs[1] if muted else imgs[0]
        icon.title = "Jarvis — muted (F9 to unmute)" if muted else "Jarvis — listening (F9 to mute)"
        try:
            icon.update_menu()
        except Exception:
            pass
    except Exception:
        pass


def start_tray(ctx, log):
    try:
        import pystray
    except Exception as exc:  # noqa: BLE001
        log(f"Tray icon unavailable: {exc}")
        return None

    try:
        img_listen, img_muted = _make_images()
    except Exception as exc:  # noqa: BLE001
        log(f"Tray icon unavailable: {exc}")
        return None

    def status_text(item):
        return "Jarvis — muted" if getattr(ctx, "muted", False) else "Jarvis — listening"

    def on_mute(icon, item):
        try:
            ctx.toggle_mute()
        except Exception:
            pass

    def on_admin(icon, item):
        try:
            import webbrowser

            port = int(ctx.cfg.get("control_port") or 17494)
            webbrowser.open(f"http://127.0.0.1:{port}/admin")
        except Exception:
            pass

    def on_logs(icon, item):
        try:
            os.startfile(str(LOG_DIR))
        except Exception:
            pass

    def on_stop(icon, item):
        try:
            icon.stop()
        except Exception:
            pass
        ctx.request_stop()

    menu = pystray.Menu(
        pystray.MenuItem(status_text, None, enabled=False),
        pystray.MenuItem("Open Admin Panel", on_admin),
        pystray.MenuItem("Mute / Unmute  (F9)", on_mute),
        pystray.MenuItem("Open logs folder", on_logs),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Stop Jarvis server", on_stop),
    )
    icon = pystray.Icon("jarvis", img_listen, "Jarvis — listening (F9 to mute)", menu)
    icon._jarvis_imgs = (img_listen, img_muted)

    def _run():
        try:
            icon.run()
        except Exception as exc:  # noqa: BLE001
            log(f"Tray icon stopped: {exc}")

    threading.Thread(target=_run, name="tray", daemon=True).start()
    log("Tray icon started")
    return icon
