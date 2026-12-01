from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import random
import shutil
import threading
import time
from pathlib import Path

from . import __version__
from .paths import AppPaths, get_paths
from .providers import IMAGE_EXTENSIONS, bing_images, download_image, reddit_images, scan_folder, wallhaven_images
from .quotes import fallback_quote, fetch_quote, funny_quote, random_custom_quote
from .overlay import render_quote
from .storage import Catalog
from .wallpaper import set_wallpaper

log = logging.getLogger("windows_wallpaper")

RENDER_CACHE_MAX_FILES = 3
RENDER_CACHE_MAX_BYTES = 32 * 1024 * 1024


def prune_render_cache(
    cache_dir: Path,
    keep: Path | None = None,
    max_files: int = RENDER_CACHE_MAX_FILES,
    max_bytes: int = RENDER_CACHE_MAX_BYTES,
) -> int:
    """Prune old rendered quote wallpapers so the cache stays bounded."""
    if not cache_dir.is_dir():
        return 0
    keep_resolved = keep.resolve() if keep is not None else None
    entries: list[tuple[int, str, Path, int]] = []
    for item in cache_dir.iterdir():
        try:
            if not item.is_file():
                continue
            stat = item.stat()
            entries.append((stat.st_mtime_ns, item.name, item, stat.st_size))
        except OSError:
            continue
    entries.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)

    kept_files = 0
    kept_bytes = 0
    if keep_resolved is not None:
        for _, _, path, size in entries:
            if path.resolve() == keep_resolved:
                kept_files += 1
                kept_bytes += size
                break

    removed = 0
    for _, _, path, size in entries:
        if keep_resolved is not None and path.resolve() == keep_resolved:
            continue
        if kept_files < max_files and kept_bytes + size <= max_bytes:
            kept_files += 1
            kept_bytes += size
            continue
        try:
            path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


class WallpaperApp:
    def __init__(self, paths: AppPaths | None = None):
        self.paths = (paths or get_paths()).create()
        self.catalog = Catalog(self.paths.database)
        self.folders: list[Path] = [Path(p) for p in self.catalog.get_setting("folders", [])]
        self.interval = max(30, int(self.catalog.get_setting("interval", 300)))
        self.min_width = int(self.catalog.get_setting("min_width", 0))
        self.landscape = bool(self.catalog.get_setting("landscape", True))
        self.pattern = str(self.catalog.get_setting("pattern", ""))
        self.paused = bool(self.catalog.get_setting("paused", True))
        self.quote_enabled = bool(self.catalog.get_setting("quote_enabled", False))
        self.quote_text = str(self.catalog.get_setting("quote_text", ""))
        self.quote_author = str(self.catalog.get_setting("quote_author", ""))
        self.quote_font_size = int(self.catalog.get_setting("quote_font_size", 42))
        self.quote_color = str(self.catalog.get_setting("quote_color", "#ffffff"))
        self.quote_bg_opacity = int(self.catalog.get_setting("quote_bg_opacity", 45))
        self.quote_width = int(self.catalog.get_setting("quote_width", 68))
        self.quote_hpos = int(self.catalog.get_setting("quote_hpos", 50))
        self.quote_vpos = int(self.catalog.get_setting("quote_vpos", 78))
        self.quote_source = str(self.catalog.get_setting("quote_source", "quotable"))
        self.quote_providers = [str(item) for item in self.catalog.get_setting("quote_providers", ["quotable"]) if str(item)]
        if not self.quote_providers:
            self.quote_providers = ["quotable"]
        self.quote_rotation_interval = max(10, int(self.catalog.get_setting("quote_rotation_interval", 120)))
        self.quote_tags = str(self.catalog.get_setting("quote_tags", ""))
        self.quote_style = str(self.catalog.get_setting("quote_style", "classic"))
        saved_current = self.catalog.get_setting("current", "")
        self.current: Path | None = Path(saved_current) if saved_current and Path(saved_current).is_file() else None
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = threading.Thread(target=self._rotation_loop, name="rotation", daemon=True)
        self.quote_thread = threading.Thread(target=self._quote_rotation_loop, name="quote-rotation", daemon=True)
        self.workers: list[threading.Thread] = []
        self.apply_lock = threading.Lock()
        self.download_cancel = threading.Event()
        self.quote_wake_event = threading.Event()
        self.quote_provider_index = 0

    def start(self) -> None:
        prune_render_cache(self.paths.cache / "rendered")
        self.scan()
        if not self.thread.is_alive():
            if self.thread.ident is not None:
                self.thread = threading.Thread(target=self._rotation_loop, name="rotation", daemon=True)
            self.thread.start()
        if not self.quote_thread.is_alive():
            if self.quote_thread.ident is not None:
                self.quote_thread = threading.Thread(target=self._quote_rotation_loop, name="quote-rotation", daemon=True)
            self.quote_thread.start()

    def close(self) -> None:
        self.stop_event.set()
        self.download_cancel.set()
        self.wake_event.set()
        self.quote_wake_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=10)
        if self.quote_thread.is_alive():
            self.quote_thread.join(timeout=10)
        for worker in self.workers:
            worker.join(timeout=30)
        self.catalog.close()

    def save_settings(self) -> None:
        self.catalog.set_setting("folders", [str(p) for p in self.folders])
        settings = (("interval", self.interval), ("min_width", self.min_width), ("landscape", self.landscape), ("pattern", self.pattern), ("paused", self.paused), ("quote_enabled", self.quote_enabled), ("quote_text", self.quote_text), ("quote_author", self.quote_author), ("quote_font_size", self.quote_font_size), ("quote_color", self.quote_color), ("quote_bg_opacity", self.quote_bg_opacity), ("quote_width", self.quote_width), ("quote_hpos", self.quote_hpos), ("quote_vpos", self.quote_vpos), ("quote_source", self.quote_source), ("quote_providers", self.quote_providers), ("quote_rotation_interval", self.quote_rotation_interval), ("quote_tags", self.quote_tags), ("quote_style", self.quote_style))
        for key, value in settings:
            self.catalog.set_setting(key, value)

    def add_folder(self, folder: Path) -> None:
        folder = folder.expanduser().resolve()
        if folder.is_dir() and folder not in self.folders:
            self.folders.append(folder)
            self.save_settings()
            self.scan()

    def remove_folder(self, folder: Path) -> None:
        self.folders = [p for p in self.folders if p != folder]
        self.save_settings()
        self.scan()

    def scan(self) -> int:
        count = 0
        valid_paths: set[str] = set()
        for folder in self.folders:
            for path, width, height, size in scan_folder(folder):
                resolved = str(path.resolve())
                valid_paths.add(resolved)
                self.catalog.upsert_image(resolved, "local", width, height, size)
                count += 1
        self.catalog.reconcile_local(valid_paths)
        self.events.put(("status", f"Cataloged {count} image(s)"))
        return count

    def download_bing(self) -> None:
        self._download_items(bing_images, "Bing")

    def download_wallhaven(self, query: str = "anime") -> None:
        self._download_items(lambda: wallhaven_images(query), f"Wallhaven · {query}")

    def download_reddit(self, subreddit: str = "Animewallpaper") -> None:
        self._download_items(lambda: reddit_images(subreddit), f"Reddit · r/{subreddit}")

    def _download_items(self, provider, label: str) -> None:
        def work() -> None:
            try:
                self.events.put(("status", f"Downloading {label} wallpapers…"))
                source_name = label.split(" ", 1)[0].lower()
                completed = 0
                skipped = 0
                for item in provider():
                    if self.download_cancel.is_set():
                        break
                    safe_stem = source_name + "-" + hashlib.sha256(item["url"].encode()).hexdigest()[:20]
                    if any((self.paths.downloads / f"{safe_stem}{ext}").is_file() for ext in IMAGE_EXTENSIONS):
                        skipped += 1
                        continue
                    safe_name = f"{safe_stem}.jpg"
                    try:
                        path, width, height, origin = download_image(item["url"], self.paths.downloads / safe_name, origin_url=item["origin"])
                        self.catalog.upsert_image(str(path), source_name, width, height, path.stat().st_size, item.get("title", ""), origin)
                        completed += 1
                    except (OSError, ValueError):
                        skipped += 1
                self.events.put(("source_complete", {"label": label, "completed": completed, "skipped": skipped}))
            except Exception as exc:
                log.exception("%s download failed", label)
                self.events.put(("error", f"{label} download failed: {exc}"))
        worker = threading.Thread(target=work, name="bing-download", daemon=True)
        self.workers.append(worker)
        worker.start()

    def fetch_quote(self, provider: str | None = None) -> None:
        def work() -> None:
            try:
                try:
                    providers = self.quote_providers or [self.quote_source]
                    selected = provider or providers[self.quote_provider_index % len(providers)]
                    self.quote_provider_index = (self.quote_provider_index + 1) % len(providers)
                    if selected == "custom":
                        quote = random_custom_quote(self.paths.config / "quotes.txt")
                    elif selected == "goodreads":
                        quote = random_custom_quote(self.paths.config / "quotes_goodreads.txt")
                    elif selected == "funny":
                        quote = funny_quote()
                    elif selected == "builtin":
                        quote = fallback_quote()
                    else:
                        quote = fetch_quote(selected, self.quote_tags)
                except Exception:
                    cached = self.catalog.get_setting("last_quote", None)
                    quote = cached if isinstance(cached, dict) and isinstance(cached.get("quote"), str) and isinstance(cached.get("author", ""), str) else fallback_quote()
                self.quote_text, self.quote_author = quote["quote"], quote["author"]
                self.catalog.set_setting("last_quote", quote)
                self.save_settings()
                self.events.put(("quote", f"{self.quote_text} — {self.quote_author}"))
                if self.quote_enabled and self.current and self.current.exists():
                    self._apply(self.current, record_history=False)
            except Exception as exc:
                self.events.put(("error", f"Quote source failed: {exc}"))
        worker = threading.Thread(target=work, name="quote-fetch", daemon=True)
        self.workers.append(worker)
        worker.start()

    def set_interval(self, seconds: int) -> None:
        self.interval = max(30, int(seconds))
        self.save_settings()
        self.wake_event.set()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.save_settings()
        self.events.put(("state", paused))
        self.wake_event.set()

    def set_quote_rotation_interval(self, seconds: int) -> None:
        self.quote_rotation_interval = max(10, int(seconds))
        self.save_settings()
        self.quote_wake_event.set()

    def next(self) -> None:
        self._change_wallpaper()

    def previous(self) -> None:
        history = self.catalog.history(20)
        paths = [Path(row[0]) for row in history if Path(row[0]).exists()]
        distinct = []
        for path in paths:
            if not distinct or path != distinct[-1]:
                distinct.append(path)
        if self.current and distinct and distinct[0] == self.current:
            distinct = distinct[1:]
        if distinct:
            self._apply(distinct[0])
        else:
            self.events.put(("status", "No previous wallpaper is available"))

    def favorite(self) -> None:
        if not self.current or not self.current.exists():
            return
        target = self.paths.favorites / self.current.name
        if target.exists():
            target = target.with_name(f"{target.stem}-{int(time.time())}{target.suffix}")
        try:
            shutil.copy2(self.current, target)
            self.catalog.set_favorite(str(self.current), True)
            self.events.put(("status", f"Saved favorite: {target.name}"))
        except OSError as exc:
            log.exception("Could not save favorite")
            self.events.put(("error", f"Could not save favorite: {exc}"))

    def _rotation_loop(self) -> None:
        while not self.stop_event.is_set():
            if self.paused:
                self.wake_event.wait(1)
                self.wake_event.clear()
                continue
            self._change_wallpaper()
            self.wake_event.wait(self.interval)
            self.wake_event.clear()

    def _quote_rotation_loop(self) -> None:
        while not self.stop_event.is_set():
            if not self.quote_enabled or not self.quote_providers:
                self.quote_wake_event.wait(1)
                self.quote_wake_event.clear()
                continue
            self.quote_wake_event.wait(self.quote_rotation_interval)
            self.quote_wake_event.clear()
            if not self.stop_event.is_set() and self.quote_enabled:
                self.fetch_quote()

    def _change_wallpaper(self) -> None:
        rows = self.catalog.list_images(["local", "bing", "wallhaven", "reddit"], self.min_width, self.landscape, self.pattern)
        candidates = [Path(row["path"]) for row in rows if Path(row["path"]).is_file() and Path(row["path"]) != self.current]
        if not candidates:
            self.events.put(("error", "No matching wallpapers. Add a folder or change filters."))
            return
        self._apply(random.choice(candidates))

    def apply_current(self) -> None:
        if self.current and self.current.exists():
            self._apply(self.current, record_history=False)
        else:
            self.events.put(("error", "Choose a wallpaper before applying the quote overlay."))

    def _apply(self, path: Path, record_history: bool = True) -> None:
        try:
            wallpaper_path = path
            rendered_dir = self.paths.cache / "rendered"
            rendered: Path | None = None
            if self.quote_enabled and self.quote_text.strip():
                stat = path.stat()
                render_config = {"path": str(path), "mtime": stat.st_mtime_ns, "size": stat.st_size, "quote": self.quote_text, "author": self.quote_author, "style": self.quote_style, "font_size": self.quote_font_size, "color": self.quote_color, "opacity": self.quote_bg_opacity, "width": self.quote_width, "hpos": self.quote_hpos, "vpos": self.quote_vpos}
                rendered = rendered_dir / (hashlib.sha256(json.dumps(render_config, sort_keys=True).encode()).hexdigest() + ".jpg")
                if rendered.is_file() and rendered.stat().st_size > 0:
                    os.utime(rendered, None)
                    wallpaper_path = rendered
                else:
                    wallpaper_path = render_quote(path, rendered, self.quote_text, self.quote_author, font_size=self.quote_font_size, text_color=self.quote_color, background_opacity=self.quote_bg_opacity, width_percent=self.quote_width, hpos=self.quote_hpos, vpos=self.quote_vpos, style=self.quote_style)
            with self.apply_lock:
                set_wallpaper(wallpaper_path)
            prune_render_cache(rendered_dir, keep=rendered)
            self.current = path
            self.catalog.set_setting("current", str(path))
            if record_history:
                self.catalog.record_used(str(path))
            self.events.put(("current", str(path)))
        except Exception as exc:
            log.exception("Could not set wallpaper")
            self.events.put(("error", f"Could not set wallpaper: {exc}"))

    def self_test(self) -> dict[str, str]:
        return {"version": __version__, "database": str(self.paths.database), "status": "ok"}
