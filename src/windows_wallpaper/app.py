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
from .overlay import render_quote
from .paths import AppPaths, get_paths
from .providers import (
    IMAGE_EXTENSIONS,
    bing_images,
    download_image,
    nasa_apod_images,
    reddit_images,
    scan_folder,
    wallhaven_images,
    wikimedia_featured_images,
)
from .quotes import (
    fallback_quote,
    fetch_quote,
    funny_quote,
    normalize_provider,
    random_custom_quote,
)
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
    ALL_SOURCES = ["local", "bing", "wallhaven", "nasa", "wikimedia", "reddit"]

    def __init__(self, paths: AppPaths | None = None):
        self.paths = (paths or get_paths()).create()
        self.catalog = Catalog(self.paths.database)
        self.folders: list[Path] = [Path(p) for p in self.catalog.get_setting("folders", [])]
        self.interval = max(30, int(self.catalog.get_setting("interval", 300)))
        self.min_width = int(self.catalog.get_setting("min_width", 0))
        self.landscape = bool(self.catalog.get_setting("landscape", True))
        self.pattern = str(self.catalog.get_setting("pattern", ""))
        self.fit_mode = str(self.catalog.get_setting("fit_mode", "fill"))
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
        raw_source = str(self.catalog.get_setting("quote_source", "dummyjson"))
        self.quote_source = normalize_provider(raw_source)
        raw_providers = self.catalog.get_setting("quote_providers", ["dummyjson", "zenquotes"])
        normalized_providers: list[str] = []
        for item in raw_providers:
            norm = normalize_provider(str(item))
            if norm and norm not in normalized_providers:
                normalized_providers.append(norm)
        self.quote_providers = normalized_providers or ["dummyjson", "zenquotes"]
        self.quote_last_source = str(self.catalog.get_setting("quote_last_source", ""))
        self.quote_rotation_interval = max(10, int(self.catalog.get_setting("quote_rotation_interval", 120)))
        self.quote_tags = str(self.catalog.get_setting("quote_tags", ""))
        self.quote_style = str(self.catalog.get_setting("quote_style", "glass"))
        saved_current = self.catalog.get_setting("current", "")
        self.current: Path | None = Path(saved_current) if saved_current and Path(saved_current).is_file() else None
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = threading.Thread(target=self._rotation_loop, name="rotation", daemon=True)
        self.quote_thread = threading.Thread(target=self._quote_rotation_loop, name="quote-rotation", daemon=True)
        self.workers: list[threading.Thread] = []
        self.apply_lock = threading.Lock()
        self.download_lock = threading.Lock()
        self.active_downloads: set[str] = set()
        self.source_cancels: dict[str, threading.Event] = {}
        self.download_cancel = threading.Event()
        self.quote_lock = threading.Lock()
        self.quote_fetching = False
        self.quote_wake_event = threading.Event()
        self.quote_provider_index = 0
        self._action_queue: queue.Queue = queue.Queue()
        self._action_thread = threading.Thread(target=self._action_loop, name="actions", daemon=True)
        self._scan_lock = threading.Lock()

    def start(self) -> None:
        prune_render_cache(self.paths.cache / "rendered")
        if not self._action_thread.is_alive():
            if self._action_thread.ident is not None:
                self._action_thread = threading.Thread(target=self._action_loop, name="actions", daemon=True)
            self._action_thread.start()
        self.scan_async()
        if not self.thread.is_alive():
            if self.thread.ident is not None:
                self.thread = threading.Thread(target=self._rotation_loop, name="rotation", daemon=True)
            self.thread.start()
        if not self.quote_thread.is_alive():
            if self.quote_thread.ident is not None:
                self.quote_thread = threading.Thread(target=self._quote_rotation_loop, name="quote-rotation", daemon=True)
            self.quote_thread.start()

    def _action_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                fn = self._action_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if fn is None:
                break
            try:
                fn()
            except Exception:
                log.exception("Background action failed")

    def enqueue_action(self, fn) -> None:
        self._action_queue.put(fn)

    def scan_async(self) -> None:
        t = threading.Thread(target=self.scan, name="scan", daemon=True)
        self.workers.append(t)
        t.start()

    def close(self) -> None:
        self.stop_event.set()
        self._action_queue.put(None)
        self.download_cancel.set()
        for ev in self.source_cancels.values():
            ev.set()
        self.wake_event.set()
        self.quote_wake_event.set()
        if self._action_thread.is_alive():
            self._action_thread.join(timeout=5)
        if self.thread.is_alive():
            self.thread.join(timeout=10)
        if self.quote_thread.is_alive():
            self.quote_thread.join(timeout=10)
        for worker in self.workers:
            worker.join(timeout=30)
        self.catalog.close()

    def save_settings(self) -> None:
        self.catalog.set_setting("folders", [str(p) for p in self.folders])
        settings = (
            ("interval", self.interval),
            ("min_width", self.min_width),
            ("landscape", self.landscape),
            ("pattern", self.pattern),
            ("fit_mode", self.fit_mode),
            ("paused", self.paused),
            ("quote_enabled", self.quote_enabled),
            ("quote_text", self.quote_text),
            ("quote_author", self.quote_author),
            ("quote_font_size", self.quote_font_size),
            ("quote_color", self.quote_color),
            ("quote_bg_opacity", self.quote_bg_opacity),
            ("quote_width", self.quote_width),
            ("quote_hpos", self.quote_hpos),
            ("quote_vpos", self.quote_vpos),
            ("quote_source", self.quote_source),
            ("quote_providers", self.quote_providers),
            ("quote_last_source", self.quote_last_source),
            ("quote_rotation_interval", self.quote_rotation_interval),
            ("quote_tags", self.quote_tags),
            ("quote_style", self.quote_style),
        )
        for key, value in settings:
            self.catalog.set_setting(key, value)

    def render_cache_stats(self) -> tuple[int, int]:
        rendered_dir = self.paths.cache / "rendered"
        if not rendered_dir.is_dir():
            return 0, 0
        files = 0
        total = 0
        for item in rendered_dir.iterdir():
            if item.is_file():
                files += 1
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
        return files, total

    def clear_render_cache(self) -> tuple[int, int]:
        files, total = self.render_cache_stats()
        removed = prune_render_cache(self.paths.cache / "rendered", keep=None, max_files=0, max_bytes=0)
        new_files, new_total = self.render_cache_stats()
        return removed, max(0, total - new_total)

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
        with self._scan_lock:
            count = 0
            valid_paths: set[str] = set()
            known = self.catalog.local_known_metadata()
            for folder in self.folders:
                for path, width, height, size in scan_folder(folder, known_sizes=known):
                    resolved = str(path.resolve())
                    valid_paths.add(resolved)
                    if resolved not in known or known[resolved] != (size, width, height):
                        self.catalog.upsert_image(resolved, "local", width, height, size)
                    count += 1
            self.catalog.reconcile_local(valid_paths)
            self.events.put(("scan_complete", count))
            self.events.put(("status", f"Library synced · {count} local image(s)"))
            return count

    def download_bing(self) -> bool:
        return self._download_items("bing", bing_images, "Bing Daily")

    def download_wallhaven(self, query: str = "anime", sorting: str = "random") -> bool:
        return self._download_items("wallhaven", lambda: wallhaven_images(query, sorting=sorting), f"Wallhaven · {query or 'landscape'}")

    def download_nasa(self) -> bool:
        return self._download_items("nasa", lambda: nasa_apod_images(8), "NASA Astronomy")

    def download_wikimedia(self) -> bool:
        return self._download_items("wikimedia", lambda: wikimedia_featured_images(10), "Wikimedia Featured")

    def download_reddit(self, subreddit: str = "Animewallpaper") -> bool:
        return self._download_items("reddit", lambda: reddit_images(subreddit), f"Reddit · r/{subreddit}")

    def cancel_source(self, source_key: str) -> None:
        ev = self.source_cancels.get(source_key)
        if ev:
            ev.set()
            self.events.put(("status", f"Cancelling {source_key}…"))

    def _download_items(self, source_key: str, provider, label: str) -> bool:
        with self.download_lock:
            if source_key in self.active_downloads:
                self.events.put(("status", f"{label} is already fetching…"))
                return False
            self.active_downloads.add(source_key)
            cancel_ev = threading.Event()
            self.source_cancels[source_key] = cancel_ev

        def work() -> None:
            completed = 0
            skipped = 0
            failed = 0
            try:
                self.events.put(("source_start", {"source": source_key, "label": label}))
                self.events.put(("status", f"Connecting to {label}…"))
                items = list(provider())
                total = len(items)
                if total == 0:
                    self.events.put(("source_complete", {"source": source_key, "label": label, "added": 0, "skipped": 0, "failed": 0, "cancelled": False}))
                    return
                self.events.put(("source_progress", {"source": source_key, "label": label, "done": 0, "total": total, "added": 0, "skipped": 0, "failed": 0, "title": "Starting downloads…"}))
                for index, item in enumerate(items, start=1):
                    if self.download_cancel.is_set() or cancel_ev.is_set():
                        break
                    safe_stem = source_key + "-" + hashlib.sha256(item["url"].encode()).hexdigest()[:20]
                    existing = next((self.paths.downloads / f"{safe_stem}{ext}" for ext in IMAGE_EXTENSIONS if (self.paths.downloads / f"{safe_stem}{ext}").is_file()), None)
                    if existing is not None:
                        skipped += 1
                        self.events.put(("source_progress", {"source": source_key, "label": label, "done": index, "total": total, "added": completed, "skipped": skipped, "failed": failed, "title": item.get("title", existing.name)}))
                        continue
                    safe_name = f"{safe_stem}.jpg"
                    try:
                        path, width, height, origin = download_image(item["url"], self.paths.downloads / safe_name, origin_url=item.get("origin", ""))
                        self.catalog.upsert_image(str(path), source_key, width, height, path.stat().st_size, item.get("title", ""), origin)
                        completed += 1
                        self.events.put(("source_progress", {"source": source_key, "label": label, "done": index, "total": total, "added": completed, "skipped": skipped, "failed": failed, "title": item.get("title", path.name), "path": str(path)}))
                    except (OSError, ValueError):
                        failed += 1
                        self.events.put(("source_progress", {"source": source_key, "label": label, "done": index, "total": total, "added": completed, "skipped": skipped, "failed": failed, "title": item.get("title", "Failed")}))
                self.events.put(("source_complete", {"source": source_key, "label": label, "added": completed, "skipped": skipped, "failed": failed, "cancelled": cancel_ev.is_set()}))
            except Exception as exc:
                log.exception("%s download failed", label)
                self.events.put(("source_error", {"source": source_key, "label": label, "error": str(exc)}))
                self.events.put(("error", f"{label} failed: {exc}"))
            finally:
                with self.download_lock:
                    self.active_downloads.discard(source_key)
                    self.source_cancels.pop(source_key, None)

        worker = threading.Thread(target=work, name=f"download-{source_key}", daemon=True)
        self.workers.append(worker)
        worker.start()
        return True

    def _fetch_single_quote(self, selected: str) -> dict[str, str]:
        selected = normalize_provider(selected)
        if selected == "custom":
            return random_custom_quote(self.paths.config / "quotes.txt")
        if selected == "goodreads":
            return random_custom_quote(self.paths.config / "quotes_goodreads.txt")
        if selected == "funny":
            return funny_quote()
        if selected == "builtin":
            return fallback_quote()
        return fetch_quote(selected, self.quote_tags)

    def fetch_quote(self, provider: str | None = None) -> bool:
        with self.quote_lock:
            if self.quote_fetching:
                return False
            self.quote_fetching = True

        def work() -> None:
            try:
                self.events.put(("quote_busy", True))
                providers = [normalize_provider(p) for p in (self.quote_providers or [self.quote_source])]
                if provider:
                    ordered = [normalize_provider(provider)]
                else:
                    start_idx = self.quote_provider_index % len(providers)
                    self.quote_provider_index = (self.quote_provider_index + 1) % len(providers)
                    ordered = providers[start_idx:] + providers[:start_idx]

                quote = None
                errors: list[str] = []
                for candidate in ordered:
                    try:
                        quote = self._fetch_single_quote(candidate)
                        break
                    except Exception as exc:
                        log.warning("Quote provider %s failed: %s", candidate, exc)
                        errors.append(f"{candidate}: {exc}")

                warning = ""
                if quote is None:
                    quote = fallback_quote()
                    warning = f"Selected provider(s) failed ({'; '.join(errors)}); used Built-in fallback"

                self.quote_text = quote["quote"]
                self.quote_author = quote["author"]
                self.quote_last_source = quote.get("source", ordered[0] if ordered else "Built-in")
                self.catalog.set_setting("last_quote", quote)
                self.save_settings()
                self.events.put(("quote", {"quote": self.quote_text, "author": self.quote_author, "source": self.quote_last_source, "warning": warning}))
                if warning:
                    self.events.put(("error", warning))
                else:
                    self.events.put(("status", f"Quote updated from {self.quote_last_source}"))
                if self.quote_enabled and self.current and self.current.exists():
                    self._apply(self.current, record_history=False)
            except Exception as exc:
                self.events.put(("error", f"Quote source failed: {exc}"))
            finally:
                with self.quote_lock:
                    self.quote_fetching = False
                self.events.put(("quote_busy", False))

        worker = threading.Thread(target=work, name="quote-fetch", daemon=True)
        self.workers.append(worker)
        worker.start()
        return True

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

    def next_async(self) -> None:
        self.enqueue_action(self._change_wallpaper)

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

    def previous_async(self) -> None:
        self.enqueue_action(self.previous)

    def apply_async(self, path: Path, record_history: bool = True) -> None:
        self.enqueue_action(lambda: self._apply(path, record_history=record_history))

    def apply_current_async(self) -> None:
        self.enqueue_action(self.apply_current)

    def favorite(self, path: Path | None = None) -> None:
        target_src = path or self.current
        if not target_src or not target_src.exists():
            return
        row = self.catalog.image(str(target_src))
        is_fav = bool(row["favorite"]) if row else False
        new_fav = not is_fav
        self.catalog.set_favorite(str(target_src), new_fav)
        if new_fav:
            target = self.paths.favorites / target_src.name
            if not target.exists():
                try:
                    shutil.copy2(target_src, target)
                except OSError as exc:
                    log.exception("Could not copy favorite")
                    self.events.put(("error", f"Could not save favorite: {exc}"))
                    return
            self.events.put(("status", f"Favorited: {target_src.name}"))
        else:
            self.events.put(("status", f"Removed favorite: {target_src.name}"))
        self.events.put(("favorite_changed", str(target_src)))

    def delete_wallpaper(self, path: Path) -> bool:
        resolved = path.resolve()
        self.catalog.delete_image(str(path))
        self.catalog.delete_image(str(resolved))
        try:
            downloads_dir = self.paths.downloads.resolve()
            if downloads_dir in resolved.parents and resolved.is_file():
                resolved.unlink(missing_ok=True)
        except OSError:
            pass
        if self.current and self.current.resolve() == resolved:
            self.current = None
            self.catalog.set_setting("current", "")
        self.events.put(("library_changed", str(path)))
        self.events.put(("status", f"Removed from library: {path.name}"))
        return True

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
        rows = self.catalog.list_images(self.ALL_SOURCES, self.min_width, self.landscape, self.pattern)
        candidates = [Path(row["path"]) for row in rows if Path(row["path"]).is_file() and Path(row["path"]) != self.current]
        if not candidates:
            self.events.put(("error", "No matching wallpapers. Add a folder or fetch an online source."))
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
                render_config = {
                    "path": str(path),
                    "mtime": stat.st_mtime_ns,
                    "size": stat.st_size,
                    "quote": self.quote_text,
                    "author": self.quote_author,
                    "style": self.quote_style,
                    "font_size": self.quote_font_size,
                    "color": self.quote_color,
                    "opacity": self.quote_bg_opacity,
                    "width": self.quote_width,
                    "hpos": self.quote_hpos,
                    "vpos": self.quote_vpos,
                }
                rendered = rendered_dir / (hashlib.sha256(json.dumps(render_config, sort_keys=True).encode()).hexdigest() + ".jpg")
                if rendered.is_file() and rendered.stat().st_size > 0:
                    os.utime(rendered, None)
                    wallpaper_path = rendered
                else:
                    wallpaper_path = render_quote(
                        path,
                        rendered,
                        self.quote_text,
                        self.quote_author,
                        font_size=self.quote_font_size,
                        text_color=self.quote_color,
                        background_opacity=self.quote_bg_opacity,
                        width_percent=self.quote_width,
                        hpos=self.quote_hpos,
                        vpos=self.quote_vpos,
                        style=self.quote_style,
                    )
            with self.apply_lock:
                set_wallpaper(wallpaper_path, fit_mode=self.fit_mode)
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
