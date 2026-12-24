from unittest.mock import patch

from claude_switcher import logos

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


def test_own_site_icon_wins_and_google_is_not_called(tmp_path):
    with patch.object(logos, "CACHE_DIR", tmp_path), patch.object(logos, "_get") as get:
        get.side_effect = lambda url, limit: b"<html></html>" if url.endswith(".io/") else PNG
        assert logos.fetch_logo("acme.io").read_bytes() == PNG
    assert not any("google.com" in c.args[0] for c in get.call_args_list)


def test_google_is_fallback_when_site_has_no_usable_icon(tmp_path):
    def fake(url, limit):
        if "google.com" in url:
            return PNG
        return b"<html>not an image</html>"

    with patch.object(logos, "CACHE_DIR", tmp_path), patch.object(logos, "_get", side_effect=fake) as get:
        assert logos.fetch_logo("acme.io").read_bytes() == PNG
    assert "google.com/s2/favicons?domain=acme.io" in get.call_args_list[-1].args[0]


def test_miss_is_remembered(tmp_path):
    with patch.object(logos, "CACHE_DIR", tmp_path), patch.object(logos, "_get", return_value=None):
        assert logos.fetch_logo("acme.io") is None
        assert logos.needs_fetch("acme.io") is False


def test_invalid_domain_is_never_fetched(tmp_path):
    with patch.object(logos, "CACHE_DIR", tmp_path), patch.object(logos, "_get") as get:
        assert logos.needs_fetch("../../etc") is False
        assert logos.cached_logo("a/b.com") is None
    get.assert_not_called()


def test_misses_recorded_by_older_builds_are_retried(tmp_path, monkeypatch):
    # Builds before 0.5.7 could not verify HTTPS on Macs without Homebrew and cached
    # every logo as a miss; those markers must not block a retry.
    monkeypatch.setattr(logos, "CACHE_DIR", tmp_path)
    (tmp_path / "example.com.none").write_text("")
    assert logos.needs_fetch("example.com")


def test_gravatar_sends_only_a_hash_and_caches(tmp_path):
    import hashlib
    email = "  Someone@Example.com "
    digest = hashlib.sha256(b"someone@example.com").hexdigest()
    with patch.object(logos, "CACHE_DIR", tmp_path), patch.object(logos, "_get", return_value=PNG) as get:
        assert logos.fetch_avatar(email).read_bytes() == PNG
        assert logos.cached_avatar(email) is not None
        assert logos.avatar_needs_fetch(email) is False
    url = get.call_args.args[0]
    assert url == f"https://gravatar.com/avatar/{digest}?s=64&d=404"
    assert "example" not in url.lower()


def test_gravatar_miss_is_remembered(tmp_path):
    with patch.object(logos, "CACHE_DIR", tmp_path), patch.object(logos, "_get", return_value=None):
        assert logos.fetch_avatar("nobody@example.com") is None
        assert logos.avatar_needs_fetch("nobody@example.com") is False
