"""Fetch Claude API usage stats via the OAuth usage endpoint."""

import json
import time
import urllib.error
import urllib.request

from claude_switcher import net
from datetime import datetime, timezone

from claude_switcher import keychain
from claude_switcher.usage_state import UsageState, UsageWindow

USAGE_URL = "https://api.anthropic.com/oauth/usage"
# Confirmed from the Claude Code binary (2.1.357) and a live invalid_grant probe.
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
# The token endpoint answers 429 to unknown user agents.
USER_AGENT = "claude-cli/2.1.357 (external, cli)"
REFRESH_MARGIN_SECONDS = 300

ERROR_LABELS = {
    "login_required": "Login required (log in again)",
    "rate_limited": "Rate limited, retrying later",
    "offline": "Offline",
    "live_expired": "Token expired (run claude once to refresh)",
}


class LoginRequired(Exception):
    """The saved refresh token is blank or was rejected; the user must log in again."""


def _error(code: str) -> dict:
    return {"error": {"code": code}}


def _error_code(usage: dict | None) -> str | None:
    error = (usage or {}).get("error")
    return error.get("code") if isinstance(error, dict) else None


def _oauth(creds_json: str | None) -> dict:
    try:
        oauth = json.loads(creds_json or "").get("claudeAiOauth")
        return oauth if isinstance(oauth, dict) else {}
    except (json.JSONDecodeError, AttributeError):
        return {}


def _extract_token(creds_json: str) -> str | None:
    """Extract the OAuth access token from a credentials JSON blob."""
    return _oauth(creds_json).get("accessToken") or None


def _request_usage(token: str) -> dict:
    """GET the usage endpoint. Returns usage JSON or an {"error": {"code": ...}} dict."""
    req = urllib.request.Request(
        USAGE_URL,
        headers={
            "Accept": "application/json",
            "anthropic-beta": "oauth-2025-04-20",
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with net.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return _error("unauthorized")
        if exc.code == 429:
            error = _error("rate_limited")
            try:
                error["error"]["retry_after"] = float(exc.headers.get("Retry-After", 0))
            except (TypeError, ValueError, AttributeError):
                pass
            return error
        return _error("http_error")
    except (urllib.error.URLError, TimeoutError, OSError):
        return _error("offline")
    except json.JSONDecodeError:
        return _error("http_error")


def _post_refresh(refresh_token: str) -> dict | None:
    """POST to the token endpoint. Returns the token JSON, None on a temporary failure.

    Raises LoginRequired on 400/401 (invalid_grant: token revoked or already used).
    """
    body = json.dumps({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": CLIENT_ID,
    }).encode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with net.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 401):
            raise LoginRequired() from exc
        return None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def refresh_credentials(creds_json: str) -> str | None:
    """Exchange the blob's refresh token for new tokens.

    Returns the updated blob, None on a temporary failure, or raises LoginRequired
    if the refresh token is blank or rejected. The old refresh token stops working
    once this succeeds, so the caller must save the result before anything else.
    """
    data = json.loads(creds_json)
    oauth = data.get("claudeAiOauth") or {}
    if not oauth.get("refreshToken"):
        raise LoginRequired()
    tokens = _post_refresh(oauth["refreshToken"])
    if not tokens or not tokens.get("access_token"):
        return None
    oauth["accessToken"] = tokens["access_token"]
    if tokens.get("refresh_token"):
        oauth["refreshToken"] = tokens["refresh_token"]
    if tokens.get("expires_in"):
        oauth["expiresAt"] = int((time.time() + float(tokens["expires_in"])) * 1000)
    data["claudeAiOauth"] = oauth
    return json.dumps(data)


def _needs_refresh(oauth: dict) -> bool:
    expires_at = oauth.get("expiresAt")
    if not expires_at:
        return True
    return expires_at / 1000 - time.time() < REFRESH_MARGIN_SECONDS


def fetch_usage(service: str) -> dict | None:
    """Fetch usage with the token in a Keychain entry, without refreshing it."""
    token = _extract_token(keychain.read_credentials(service) or "")
    if not token:
        return None
    return _request_usage(token)


def _same_login(saved: str | None, live: str | None) -> bool:
    """True if a backup is the account currently in the live Claude Code slot."""
    a, b = _oauth(saved), _oauth(live)
    if a.get("accountUuid") and a.get("accountUuid") == b.get("accountUuid"):
        return True
    return bool(a.get("refreshToken")) and a.get("refreshToken") == b.get("refreshToken")


def refresh_saved_account(email: str) -> str | None:
    """Refresh a saved account's tokens and store them. Returns the new blob.

    Raises LoginRequired. Never use on the account in the live Claude Code slot:
    rotating its refresh token would break running Claude Code sessions.
    """
    service = f"claude-switcher:{email}"
    with keychain.CREDENTIALS_LOCK:
        # Read inside the lock: a switch or another refresh may have just changed it.
        creds = keychain.read_credentials(service)
        if not creds:
            return None
        if _same_login(creds, keychain.read_credentials(keychain.CLAUDE_SERVICE)):
            return None
        refreshed = refresh_credentials(creds)
        if refreshed:
            account_attr = keychain.read_account_attribute(service) or email
            keychain.write_credentials(service, account_attr, refreshed)
        return refreshed


def fetch_usage_for_account(email: str) -> dict | None:
    """Fetch usage for a saved (not live) account, refreshing its token when needed."""
    creds = keychain.read_credentials(f"claude-switcher:{email}")
    if not creds:
        return None
    oauth = _oauth(creds)
    can_refresh = bool(oauth.get("refreshToken"))

    # 1. Token still valid (or nothing to refresh with): try it as-is.
    if oauth.get("accessToken") and (not can_refresh or not _needs_refresh(oauth)):
        usage = _request_usage(oauth["accessToken"])
        if _error_code(usage) != "unauthorized":
            return usage
    # 2. Token expired or rejected: refresh once, then retry.
    if not can_refresh:
        return _error("login_required")
    try:
        refreshed = refresh_saved_account(email)
    except LoginRequired:
        return _error("login_required")
    if not refreshed:
        return _error("offline")
    return _request_usage(_oauth(refreshed)["accessToken"])


def fetch_active_usage() -> dict | None:
    """Fetch usage for the live Claude Code session. Claude Code refreshes this token itself."""
    usage = fetch_usage(keychain.CLAUDE_SERVICE)
    if _error_code(usage) == "unauthorized":
        return _error("live_expired")
    return usage


def _format_reset_delta(resets_at: str) -> str:
    """Convert an ISO 8601 resets_at timestamp to a human-readable relative time."""
    try:
        cleaned = resets_at.replace("Z", "+00:00")
        reset_dt = datetime.fromisoformat(cleaned)
        now = datetime.now(timezone.utc)
        diff = int((reset_dt - now).total_seconds())

        if diff <= 0:
            return "now"

        days = diff // 86400
        hours = (diff % 86400) // 3600
        minutes = (diff % 3600) // 60

        if days > 0:
            return f"{days}d {hours}h"
        elif hours > 0:
            return f"{hours}h {minutes}m"
        else:
            return f"{minutes}m"
    except (ValueError, TypeError, AttributeError):
        return "?"


def claude_usage_state(usage: dict | None) -> UsageState:
    """Convert Claude usage data into a normalized usage state."""
    if not usage:
        return UsageState(available=False, display="Usage unavailable")

    code = _error_code(usage)
    if code:
        return UsageState(available=False, display=ERROR_LABELS.get(code, "Usage unavailable"))

    parts = []
    windows = []
    for label, key in (("5h", "five_hour"), ("7d", "seven_day")):
        window = usage.get(key)
        if not isinstance(window, dict) or window.get("utilization") is None:
            continue
        try:
            percent = float(window["utilization"])
        except (TypeError, ValueError):
            continue

        reset = _format_reset_delta(window["resets_at"]) if window.get("resets_at") else None
        reset_suffix = f" ({reset})" if reset else ""
        parts.append(f"{label} {percent:.0f}%{reset_suffix}")
        windows.append(UsageWindow(label=label, percent=percent, resets_in=reset))

    if not parts:
        return UsageState(available=False, display="Usage unavailable")

    return UsageState(available=True, display=" | ".join(parts), windows=tuple(windows))


def format_usage(usage: dict | None) -> str:
    """Format usage data into a readable string."""
    return claude_usage_state(usage).display
