"""Images for menu rows, fetched once and cached.

Company logos: the company's own site first; only if it has no usable icon is the
domain (never the email) sent to Google's favicon service.
Personal accounts (opt-in): the Gravatar photo, looked up by a SHA-256 hash of the
email, which works for any mail provider. The email itself is never sent.
"""

import hashlib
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
# d=404: answer 404 instead of a generated placeholder when there is no photo.
GRAVATAR_URL = "https://gravatar.com/avatar/{digest}?s=64&d=404"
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


def _paths(key: str) -> tuple[Path, Path]:
    # ".miss", not the older ".none": misses cached before 0.5.7 came from a TLS bug.
    return CACHE_DIR / f"{key}.img", CACHE_DIR / f"{key}.miss"


def _cached(key: str) -> Path | None:
    image, _ = _paths(key)
    return image if image.exists() else None


def _stale(key: str) -> bool:
    for path in _paths(key):
        if path.exists() and time.time() - path.stat().st_mtime < CACHE_DAYS * 86400:
            return False
    return True


def _store(key: str, data: bytes | None) -> Path | None:
    """Save an image, or remember a miss so the key is not retried for a week."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    image_path, miss_path = _paths(key)
    if _is_image(data):
        tmp = image_path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(image_path)
        miss_path.unlink(missing_ok=True)
        return image_path
    miss_path.touch()
    return _cached(key)


def cached_logo(domain: str | None) -> Path | None:
    """Logo file for a domain if already downloaded."""
    if not domain or not _DOMAIN_RE.match(domain):
        return None
    return _cached(domain)


def needs_fetch(domain: str | None) -> bool:
    return bool(domain) and bool(_DOMAIN_RE.match(domain)) and _stale(domain)


def fetch_logo(domain: str) -> Path | None:
    """Download and cache the domain's icon. Remembers misses so it does not retry for a week."""
    if not needs_fetch(domain):
        return cached_logo(domain)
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
            return _store(domain, data)
    return _store(domain, None)


def _avatar_key(email: str) -> tuple[str, str]:
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    return f"gravatar-{digest}", digest


def cached_avatar(email: str) -> Path | None:
    return _cached(_avatar_key(email)[0])


def avatar_needs_fetch(email: str) -> bool:
    return _stale(_avatar_key(email)[0])


def fetch_avatar(email: str) -> Path | None:
    """Download and cache the Gravatar photo for an email, if the person has one."""
    key, digest = _avatar_key(email)
    if not _stale(key):
        return _cached(key)
    return _store(key, _get(GRAVATAR_URL.format(digest=digest), MAX_BYTES))
