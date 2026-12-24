"""Company logos for menu rows, fetched from the company's own website and cached.

The company's own site is tried first. Only if it has no usable icon is the domain
(never the email) sent to Google's favicon service.
"""

import re
import time
import urllib.error
import urllib.request

from claude_switcher import net
from pathlib import Path

from claude_switcher.account_display import logo_candidates_from_html

CACHE_DIR = Path.home() / "Library" / "Caches" / "ai-account-switcher" / "logos"
CACHE_DAYS = 7
MAX_BYTES = 512 * 1024
GOOGLE_FAVICON_URL = "https://www.google.com/s2/favicons?domain={domain}&sz=64"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
_DOMAIN_RE = re.compile(r"^[a-z0-9.-]{1,253}\.[a-z]{2,63}$")
# PNG, ICO, JPEG, GIF, WebP signatures: refuse HTML error pages served as /favicon.ico.
_IMAGE_MAGIC = (b"\x89PNG", b"\x00\x00\x01\x00", b"\xff\xd8\xff", b"GIF8", b"RIFF")


def _get(url: str, limit: int) -> bytes | None:
    if not url.startswith("https://"):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with net.urlopen(req, timeout=8) as resp:
            return resp.read(limit + 1)[:limit]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _is_image(data: bytes | None) -> bool:
    return bool(data) and len(data) < MAX_BYTES and data.startswith(_IMAGE_MAGIC)


def _paths(domain: str) -> tuple[Path, Path]:
    # ".miss", not the older ".none": misses cached before 0.5.7 came from a TLS bug.
    return CACHE_DIR / f"{domain}.img", CACHE_DIR / f"{domain}.miss"


def cached_logo(domain: str | None) -> Path | None:
    """Logo file for a domain if already downloaded."""
    if not domain or not _DOMAIN_RE.match(domain):
        return None
    image, _ = _paths(domain)
    return image if image.exists() else None


def needs_fetch(domain: str | None) -> bool:
    if not domain or not _DOMAIN_RE.match(domain):
        return False
    for path in _paths(domain):
        if path.exists() and time.time() - path.stat().st_mtime < CACHE_DAYS * 86400:
            return False
    return True


def fetch_logo(domain: str) -> Path | None:
    """Download and cache the domain's icon. Remembers misses so it does not retry for a week."""
    if not needs_fetch(domain):
        return cached_logo(domain)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    image_path, miss_path = _paths(domain)
    base = f"https://{domain}/"
    html = _get(base, 256 * 1024)
    if html is None:
        html = _get(f"https://www.{domain}/", 256 * 1024)
        base = f"https://www.{domain}/"
    candidates = logo_candidates_from_html((html or b"").decode("utf-8", "replace"), base)
    # Last resort: Google's favicon service (handles SVG-only sites). Only reached when the
    # company's own site gave nothing usable, so most domains never go to Google.
    candidates = candidates[:6] + [GOOGLE_FAVICON_URL.format(domain=domain)]
    for url in candidates:
        data = _get(url, MAX_BYTES)
        if _is_image(data):
            tmp = image_path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(image_path)
            miss_path.unlink(missing_ok=True)
            return image_path
    miss_path.touch()
    return cached_logo(domain)
