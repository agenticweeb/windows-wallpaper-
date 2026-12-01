from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import __version__
from .app import WallpaperApp
from .ipc import IPC
from .paths import get_paths


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        # Per-Monitor V2 DPI Awareness (-4) -> Per-Monitor V1 (2) -> System DPI (1)
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            return
        except Exception:
            pass
        user32.SetProcessDPIAware()
    except Exception:
        pass


def _acquire_single_instance():
    if os.name != "nt":
        return None
    import ctypes

    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Local\\WindowsWallpaper-0.3")
    if not mutex:
        return None
    if kernel32.GetLastError() == 183:
        kernel32.CloseHandle(mutex)
        return False
    return mutex


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PrismWall — lightweight Windows wallpaper & quote studio")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--portable", action="store_true")
    parser.add_argument("--add-folder", type=Path)
    parser.add_argument("--next", dest="next_wallpaper", action="store_true")
    parser.add_argument("--previous", action="store_true")
    parser.add_argument("--pause", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--quit", action="store_true")
    args = parser.parse_args(argv)
    command = next((name for name, enabled in (("next", args.next_wallpaper), ("previous", args.previous), ("pause", args.pause), ("resume", args.resume), ("quit", args.quit)) if enabled), None)
    ipc = IPC()
    if command and ipc.send(command):
        return 0
    if args.quit:
        return 0
    if not command and not args.self_test and not args.add_folder and ipc.send("show"):
        return 0
    instance = _acquire_single_instance()
    if instance is False:
        print("PrismWall is already running.", file=sys.stderr)
        return 0
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    app = WallpaperApp(get_paths(args.portable))
    try:
        if args.self_test:
            print(json.dumps(app.self_test(), indent=2)); return 0
        if args.add_folder:
            app.add_folder(args.add_folder); print(f"Added folder: {args.add_folder}"); return 0
        if args.next_wallpaper or args.previous or args.pause or args.resume:
            app.start()
            if args.next_wallpaper: app.next()
            if args.previous: app.previous()
            if args.pause: app.set_paused(True)
            if args.resume: app.set_paused(False)
            return 0
        _enable_dpi_awareness()
        from .ui import MainWindow
        MainWindow(app).run()
        return 0
    finally:
        app.close()
        if instance and os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.CloseHandle(instance)


if __name__ == "__main__":
    raise SystemExit(main())
