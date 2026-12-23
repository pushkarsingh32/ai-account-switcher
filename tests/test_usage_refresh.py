"""Saved (inactive) accounts: access tokens expire after hours, so usage must refresh them."""

import json
import time
from unittest.mock import patch

import pytest

from claude_switcher import usage
from claude_switcher.usage import claude_usage_state, fetch_usage_for_account

OK_USAGE = {"five_hour": {"utilization": 12.0, "resets_at": None}, "seven_day": {"utilization": 3.0}}


def blob(token="old-tok", refresh="old-ref", expires_in_s=-60):
    return json.dumps({"claudeAiOauth": {
        "accessToken": token, "refreshToken": refresh,
        "expiresAt": int((time.time() + expires_in_s) * 1000), "accountUuid": "u",
    }})


class FakeKC:
    CLAUDE_SERVICE = "Claude Code-credentials"
    CREDENTIALS_LOCK = __import__("threading").RLock()

    def __init__(self, entries):
        self.entries = dict(entries)

    def read_credentials(self, s):
        return self.entries.get(s)

    def write_credentials(self, s, a, p):
        self.entries[s] = p

    def read_account_attribute(self, s):
        return "user"


@pytest.fixture
def kc():
    fake = FakeKC({"claude-switcher:a@x.com": blob()})
    with patch.object(usage, "keychain", fake):
        yield fake


def test_expired_token_is_refreshed_and_saved(kc):
    new_tokens = {"access_token": "new-tok", "refresh_token": "new-ref", "expires_in": 28800}
    with patch.object(usage, "_post_refresh", return_value=new_tokens), \
         patch.object(usage, "_request_usage", return_value=OK_USAGE) as req:
        result = fetch_usage_for_account("a@x.com")
    assert result == OK_USAGE
    req.assert_called_once_with("new-tok")
    saved = json.loads(kc.entries["claude-switcher:a@x.com"])["claudeAiOauth"]
    assert saved["accessToken"] == "new-tok" and saved["refreshToken"] == "new-ref"
    assert saved["expiresAt"] > time.time() * 1000


def test_rejected_refresh_shows_login_required(kc):
    with patch.object(usage, "_post_refresh", side_effect=usage.LoginRequired()):
        state = claude_usage_state(fetch_usage_for_account("a@x.com"))
    assert state.display.startswith("Login required")
    # The backup is left as it was, not blanked.
    assert json.loads(kc.entries["claude-switcher:a@x.com"])["claudeAiOauth"]["refreshToken"] == "old-ref"


def test_blank_backup_shows_login_required_without_network(kc):
    kc.entries["claude-switcher:a@x.com"] = blob("", "")
    with patch.object(usage, "_post_refresh") as post, patch.object(usage, "_request_usage") as req:
        state = claude_usage_state(fetch_usage_for_account("a@x.com"))
    assert state.display.startswith("Login required")
    post.assert_not_called()
    req.assert_not_called()


def test_valid_token_is_not_refreshed(kc):
    kc.entries["claude-switcher:a@x.com"] = blob(expires_in_s=3600)
    with patch.object(usage, "_post_refresh") as post, \
         patch.object(usage, "_request_usage", return_value=OK_USAGE):
        assert fetch_usage_for_account("a@x.com") == OK_USAGE
    post.assert_not_called()


def test_401_on_valid_looking_token_refreshes_once(kc):
    kc.entries["claude-switcher:a@x.com"] = blob(expires_in_s=3600)
    with patch.object(usage, "_post_refresh", return_value={"access_token": "new-tok"}) as post, \
         patch.object(usage, "_request_usage", side_effect=[{"error": {"code": "unauthorized"}}, OK_USAGE]):
        assert fetch_usage_for_account("a@x.com") == OK_USAGE
    post.assert_called_once()


@pytest.mark.parametrize("code,label", [
    ("rate_limited", "Rate limited"), ("offline", "Offline"), ("live_expired", "Token expired"),
])
def test_error_labels(code, label):
    assert claude_usage_state({"error": {"code": code}}).display.startswith(label)


def test_never_refreshes_the_live_login(kc):
    """Rotating the live refresh token would log out running Claude Code sessions."""
    kc.entries["Claude Code-credentials"] = kc.entries["claude-switcher:a@x.com"]
    with patch.object(usage, "_post_refresh") as post:
        fetch_usage_for_account("a@x.com")
    post.assert_not_called()
