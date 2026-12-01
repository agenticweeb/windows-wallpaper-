from __future__ import annotations

import hashlib
import ipaddress
import socket
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from PIL import Image

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
USER_AGENT = "PrismWall/1.0 (Windows desktop wallpaper manager)"


def _safe_remote_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or not parsed.hostname:
        raise ValueError("Only public unauthenticated HTTP(S) URLs are allowed")
    if parsed.hostname.lower() in {"localhost", "localhost.localdomain"}:
        raise ValueError("Local hosts are not valid image sources")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        for item in addresses:
            ip = ipaddress.ip_address(item[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                raise ValueError("Private or reserved image hosts are not allowed")
    except socket.gaierror as exc:
        raise ValueError("Could not resolve image host") from exc


def scan_folder(folder: Path, limit: int = 10000, known_sizes: dict[str, tuple[int, int, int]] | None = None):
    count = 0
    if not folder.exists():
        return
    try:
        paths = folder.rglob("*")
        for path in paths:
            if count >= limit:
                break
            try:
                if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
                    size = path.stat().st_size
                    resolved = str(path.resolve())
                    if known_sizes and resolved in known_sizes:
                        k_size, k_w, k_h = known_sizes[resolved]
                        if k_size == size and k_w >= 200 and k_h >= 200:
                            yield path, k_w, k_h, size
                            count += 1
                            continue
                    with Image.open(path) as image:
                        width, height = image.width, image.height
                    if width >= 200 and height >= 200:
                        yield path, width, height, size
                        count += 1
            except Exception:
                continue
    except OSError:
        return


def download_image(url: str, target: Path, timeout: tuple[int, int] = (10, 30), max_bytes: int = 30 * 1024 * 1024, origin_url: str = "") -> tuple[Path, int, int, str]:
    _safe_remote_url(url)
    target.parent.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.max_redirects = 5
    current_url = url
    response = None
    try:
        for _ in range(6):
            _safe_remote_url(current_url)
            response = session.get(current_url, stream=True, timeout=timeout, allow_redirects=False, headers={"User-Agent": USER_AGENT})
            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("Redirect is missing its target")
                current_url = urljoin(current_url, location)
                continue
            break
        else:
            raise ValueError("Too many redirects")
        response.raise_for_status()
        _safe_remote_url(current_url)
        length = int(response.headers.get("Content-Length", "0") or 0)
        if length > max_bytes:
            raise ValueError("Remote image is too large")
        with tempfile.NamedTemporaryFile(prefix="wallpaper-", suffix=".partial", dir=target.parent, delete=False) as handle:
            partial = Path(handle.name)
            total = 0
            for chunk in response.iter_content(1024 * 128):
                total += len(chunk)
                if total > max_bytes:
                    partial.unlink(missing_ok=True)
                    raise ValueError("Remote image is too large")
                handle.write(chunk)
    finally:
        if response is not None:
            response.close()
        session.close()
    try:
        with Image.open(partial) as image:
            image.verify()
        with Image.open(partial) as image:
            width, height = image.width, image.height
            image_format = (image.format or "JPEG").upper()
            if width < 200 or height < 200:
                raise ValueError("Image is too small")
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    extension = {"JPEG": ".jpg", "JPG": ".jpg", "PNG": ".png", "BMP": ".bmp", "WEBP": ".webp", "TIFF": ".tiff"}.get(image_format, ".jpg")
    target = target.with_suffix(extension)
    if target.exists():
        target = target.with_name(f"{target.stem}-{hashlib.sha256(url.encode()).hexdigest()[:8]}{target.suffix}")
    partial.replace(target)
    return target, width, height, origin_url or url


def bing_images() -> list[dict[str, str]]:
    response = requests.get("https://www.bing.com/HPImageArchive.aspx?format=js&idx=0&n=8&mkt=en-US", timeout=(10, 20), headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    items = []
    for item in response.json().get("images", []):
        if item.get("wp") is False:
            continue
        base = item.get("urlbase")
        if base:
            items.append({"url": "https://www.bing.com" + base + "_UHD.jpg", "origin": "https://www.bing.com" + item.get("url", ""), "title": item.get("copyright", "Bing Photo of the Day")})
    return items


def wallhaven_images(query: str = "anime", page: int = 1, sorting: str = "random") -> list[dict[str, str]]:
    sort_mode = sorting if sorting in {"random", "toplist", "date_added", "favorites", "views"} else "random"
    response = requests.get(
        "https://wallhaven.cc/api/v1/search",
        params={"q": query or "landscape", "categories": "111", "purity": "100", "sorting": sort_mode, "atleast": "1920x1080", "page": page},
        timeout=(10, 20),
        headers={"User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    return [{"url": item["path"], "origin": item.get("url", "https://wallhaven.cc"), "title": f"{query or 'Wallhaven'} · {item.get('resolution', '')}".strip(" ·")} for item in response.json().get("data", []) if item.get("path")]


def nasa_apod_images(count: int = 8) -> list[dict[str, str]]:
    response = requests.get(
        "https://api.nasa.gov/planetary/apod",
        params={"api_key": "DEMO_KEY", "count": min(12, max(1, count))},
        timeout=(10, 20),
        headers={"User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        return []
    items = []
    for entry in payload:
        if entry.get("media_type") != "image":
            continue
        img_url = entry.get("hdurl") or entry.get("url", "")
        if img_url:
            items.append({
                "url": img_url,
                "origin": f"https://apod.nasa.gov/apod/astropix.html",
                "title": entry.get("title", "NASA Astronomy Picture"),
            })
    return items


def wikimedia_featured_images(limit: int = 10) -> list[dict[str, str]]:
    response = requests.get(
        "https://commons.wikimedia.org/w/api.php",
        params={
            "action": "query",
            "generator": "categorymembers",
            "gcmtitle": "Category:Featured_pictures_on_Wikimedia_Commons",
            "gcmtype": "file",
            "gcmlimit": min(20, max(1, limit)),
            "gcmsort": "timestamp",
            "gcmdir": "desc",
            "prop": "imageinfo",
            "iiprop": "url|size|extmetadata",
            "iiurlwidth": "2560",
            "format": "json",
        },
        timeout=(10, 20),
        headers={"User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    pages = response.json().get("query", {}).get("pages", {})
    items = []
    for page in pages.values():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        if width < 1200 or height < 720:
            continue
        url = info.get("thumburl") or info.get("url")
        if not url or not url.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png", ".webp")):
            continue
        title = str(page.get("title", "Wikimedia Featured")).removeprefix("File:").rsplit(".", 1)[0]
        items.append({"url": url, "origin": info.get("descriptionurl", "https://commons.wikimedia.org"), "title": title})
    return items


def reddit_images(subreddit: str = "Animewallpaper", limit: int = 30) -> list[dict[str, str]]:
    response = requests.get(
        f"https://www.reddit.com/r/{subreddit.strip() or 'Animewallpaper'}/hot.json",
        params={"limit": min(100, max(1, limit))},
        timeout=(10, 20),
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismWall/1.0"},
    )
    response.raise_for_status()
    items = []
    for child in response.json().get("data", {}).get("children", []):
        data = child.get("data", {})
        url = data.get("url_overridden_by_dest") or data.get("url", "")
        if url.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png", ".webp")):
            items.append({"url": url, "origin": f"https://www.reddit.com{data.get('permalink', '')}", "title": data.get("title", subreddit)})
    return items
