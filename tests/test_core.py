import os
from pathlib import Path

import pytest

from windows_wallpaper import app as app_module
from windows_wallpaper.app import RENDER_CACHE_MAX_FILES, WallpaperApp, prune_render_cache
from windows_wallpaper.paths import AppPaths, get_asset_path, get_paths
from windows_wallpaper.overlay import STYLES, render_quote, render_quote_image
from windows_wallpaper.providers import download_image
from windows_wallpaper.storage import Catalog
from windows_wallpaper.quotes import QUOTE_PROVIDERS, funny_quote, normalize_provider
from windows_wallpaper.wallpaper import WALLPAPER_FIT_MODES
from PIL import Image


def test_portable_paths(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.executable", str(tmp_path / "WindowsWallpaper.exe"))
    paths = get_paths(True)
    assert paths.database == tmp_path / "data" / "wallpapers.sqlite3"


def test_catalog_persists_settings(tmp_path):
    catalog = Catalog(tmp_path / "db.sqlite3")
    catalog.set_setting("interval", 123)
    assert catalog.get_setting("interval") == 123
    catalog.upsert_image(str(tmp_path / "a.jpg"), "local", 1920, 1080, 100)
    assert len(catalog.list_images(["local"], 1000, True)) == 1
    catalog.close()


def test_catalog_persists_current_wallpaper(tmp_path):
    database = tmp_path / "db.sqlite3"
    catalog = Catalog(database)
    catalog.set_setting("current", str(tmp_path / "wallpaper.jpg"))
    catalog.close()
    reopened = Catalog(database)
    assert reopened.get_setting("current") == str(tmp_path / "wallpaper.jpg")
    reopened.close()


def test_download_rejects_unsafe_urls(tmp_path):
    with pytest.raises(ValueError):
        download_image("file:///etc/passwd", tmp_path / "x.jpg")
    with pytest.raises(ValueError):
        download_image("https://user:pass@example.com/x.jpg", tmp_path / "x.jpg")


def test_catalog_reconciles_deleted_local_images(tmp_path):
    catalog = Catalog(tmp_path / "db.sqlite3")
    image = tmp_path / "Summer.JPG"
    catalog.upsert_image(str(image), "local", 1920, 1080, 100)
    assert len(catalog.list_images(["local"], pattern="summer")) == 1
    assert catalog.reconcile_local(set()) == 1
    assert catalog.list_images(["local"]) == []
    catalog.close()


def test_quote_overlay_writes_a_new_wallpaper_copy(tmp_path):
    source = tmp_path / "original.jpg"
    rendered = tmp_path / "cache" / "rendered.jpg"
    Image.new("RGB", (1280, 720), "#345").save(source)
    render_quote(source, rendered, "Keep going", "Variety", font_size=42, hpos=50, vpos=78)
    assert rendered.exists()
    assert Image.open(source).size == Image.open(rendered).size
    assert source.read_bytes() != rendered.read_bytes()


def test_quote_styles_include_multiple_visual_presets():
    assert {"classic", "minimal", "paper", "sunset", "ocean", "matrix", "glass", "royal", "ember"}.issubset(STYLES)


def test_funny_quote_provider_returns_attributed_quote():
    item = funny_quote()
    assert item["quote"]
    assert item["author"]
    assert item["source"] == "Funny quotes"


def test_catalog_persists_quote_rotation_settings(tmp_path):
    catalog = Catalog(tmp_path / "db.sqlite3")
    catalog.set_setting("quote_providers", ["quotable", "funny"])
    catalog.set_setting("quote_rotation_interval", 45)
    assert catalog.get_setting("quote_providers") == ["quotable", "funny"]
    assert catalog.get_setting("quote_rotation_interval") == 45
    catalog.close()


def test_prune_render_cache_caps_files_and_bytes_and_preserves_keep(tmp_path):
    cache_dir = tmp_path / "rendered"
    cache_dir.mkdir(parents=True)
    files = []
    for index in range(5):
        p = cache_dir / f"item-{index}.jpg"
        p.write_bytes(b"x" * 100)
        os.utime(p, (1000 + index, 1000 + index))
        files.append(p)

    removed = prune_render_cache(cache_dir, keep=files[0], max_files=3, max_bytes=250)
    remaining = {p.name for p in cache_dir.iterdir()}
    assert removed == 3
    assert remaining == {"item-0.jpg", "item-4.jpg"}


def test_apply_reuses_cached_render_and_prunes_old_renders(monkeypatch, tmp_path):
    root = tmp_path / "app"
    paths = AppPaths(root, root / "config", root / "cache", root / "logs", root / "downloads", root / "favorites", root / "wallpapers.sqlite3")
    source = tmp_path / "wall.jpg"
    Image.new("RGB", (1280, 720), "#234").save(source)

    render_calls = 0
    real_render = render_quote

    def counting_render(*args, **kwargs):
        nonlocal render_calls
        render_calls += 1
        return real_render(*args, **kwargs)

    monkeypatch.setattr(app_module, "render_quote", counting_render)
    monkeypatch.setattr(app_module, "set_wallpaper", lambda _path, **_kw: None)

    app = WallpaperApp(paths)
    try:
        app.quote_enabled = True
        for i in range(5):
            app.quote_text = f"Quote number {i}"
            app._apply(source)
        assert render_calls == 5

        app._apply(source)
        assert render_calls == 5

        rendered_files = list((paths.cache / "rendered").iterdir())
        assert len(rendered_files) <= RENDER_CACHE_MAX_FILES
    finally:
        app.close()


def test_legacy_quotable_provider_migrates_to_live_provider(tmp_path):
    assert normalize_provider("quotable") == "dummyjson"
    assert any(key == "zenquotes" for key, _ in QUOTE_PROVIDERS)
    root = tmp_path / "app"
    paths = AppPaths(root, root / "config", root / "cache", root / "logs", root / "downloads", root / "favorites", root / "wallpapers.sqlite3").create()
    catalog = Catalog(paths.database)
    catalog.set_setting("quote_providers", ["quotable"])
    catalog.close()

    app = WallpaperApp(paths)
    try:
        assert app.quote_providers == ["dummyjson"]
    finally:
        app.close()


def test_assets_and_fit_modes_and_in_memory_preview():
    assert get_asset_path("prismwall.png").is_file()
    assert get_asset_path("prismwall.ico").is_file()
    assert {"fill", "fit", "stretch", "tile", "center", "span"}.issubset(WALLPAPER_FIT_MODES)
    base = Image.new("RGB", (460, 260), "#112233")
    out = render_quote_image(base, "Stay sharp", "PrismWall", style="glass", scale_width=1920)
    assert out.size == base.size
    assert out.tobytes() != base.tobytes()
