from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    root: Path
    config: Path
    cache: Path
    logs: Path
    downloads: Path
    favorites: Path
    database: Path

    def create(self) -> "AppPaths":
        for path in (self.root, self.config, self.cache, self.logs, self.downloads, self.favorites):
            path.mkdir(parents=True, exist_ok=True)
        return self


def get_paths(portable: bool = False) -> AppPaths:
    executable_dir = Path(sys.executable).resolve().parent
    flag = executable_dir / "portable.flag"
    if portable or flag.exists():
        root = executable_dir / "data"
    else:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local"))
        root = base / "WindowsWallpaper"
    config = root / "config"
    return AppPaths(root, config, root / "cache", root / "logs", root / "downloads", root / "favorites", root / "wallpapers.sqlite3")


def get_asset_path(name: str) -> Path:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "windows_wallpaper" / "assets" / name)
        candidates.append(Path(meipass) / "assets" / name)
    pkg_dir = Path(__file__).resolve().parent
    candidates.append(pkg_dir / "assets" / name)
    candidates.append(pkg_dir.parent.parent / "assets" / name)
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]
