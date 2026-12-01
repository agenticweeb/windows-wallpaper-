from __future__ import annotations

import os
import sys
from pathlib import Path

WALLPAPER_FIT_MODES: dict[str, tuple[str, str]] = {
    "fill": ("10", "0"),
    "fit": ("6", "0"),
    "stretch": ("2", "0"),
    "tile": ("0", "1"),
    "center": ("0", "0"),
    "span": ("22", "0"),
}

_STARTUP_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_APP_NAME = "PrismWall"


def _apply_fit_mode(fit_mode: str) -> None:
    if os.name != "nt":
        return
    style_val, tile_val = WALLPAPER_FIT_MODES.get(fit_mode.lower(), WALLPAPER_FIT_MODES["fill"])
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "WallpaperStyle", 0, winreg.REG_SZ, style_val)
            winreg.SetValueEx(key, "TileWallpaper", 0, winreg.REG_SZ, tile_val)
    except OSError:
        pass


def set_wallpaper(path: Path, fit_mode: str = "fill") -> None:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if os.name != "nt":
        raise RuntimeError("Changing the desktop wallpaper requires Windows")
    import ctypes
    _apply_fit_mode(fit_mode)
    SPI_SETDESKWALLPAPER = 20
    SPIF_UPDATEINIFILE = 0x01
    SPIF_SENDCHANGE = 0x02
    ok = ctypes.windll.user32.SystemParametersInfoW(SPI_SETDESKWALLPAPER, 0, str(path), SPIF_UPDATEINIFILE | SPIF_SENDCHANGE)
    if not ok:
        raise ctypes.WinError()


def get_startup_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _STARTUP_APP_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{Path(sys.executable).resolve()}"'
                else:
                    cmd = f'"{Path(sys.executable).resolve()}" -m windows_wallpaper'
                winreg.SetValueEx(key, _STARTUP_APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, _STARTUP_APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
