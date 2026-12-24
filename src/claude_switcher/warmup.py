"""Start an idle Claude 5-hour usage window by sending a 1-token message.

The 5-hour window only starts counting at an account's first message. Starting it as
soon as the previous one ends means it also resets sooner.
"""

import json
import urllib.error
import urllib.request

from claude_switcher import net
from datetime import datetime, timezone

from claude_switcher import keychain
from claude_switcher.usage import USER_AGENT, _oauth

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
HELLO_MODEL = "claude-haiku-5-5"
# OAuth (subscription) tokens are only accepted with Claude Code's system prompt.
CLAUDE_CODE_SYSTEM = "You are Claude Code, Anthropic's official CLI for Claude."
COOLDOWN_SECONDS = 15 * 60


def window_idle(usage: dict | None, now: datetime | None = None) -> bool:
    """True when usage was read and the 5-hour window has no future reset time."""
    if not isinstance(usage, dict) or "error" in usage:
        return False
    five_hour = usage.get("five_hour")
    if five_hour is None and "seven_day" in usage:
        return True  # valid response with no 5-hour block: no window running
    if not isinstance(five_hour, dict):
        return False
    resets_at = five_hour.get("resets_at")
    if not resets_at:
        return True
    try:
        reset = datetime.fromisoformat(str(resets_at).replace("Z", "+00:00"))
    except ValueError:
        return False
    return reset <= (now or datetime.now(timezone.utc))


def send_hello(token: str) -> bool:
    """Send the smallest possible message. Returns True on success."""
    body = json.dumps({
        "model": HELLO_MODEL,
        "max_tokens": 1,
        "system": CLAUDE_CODE_SYSTEM,
        "messages": [{"role": "user", "content": "hi"}],
    }).encode()
    req = urllib.request.Request(
        MESSAGES_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with net.urlopen(req, timeout=30) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def start_window(email: str, is_live: bool) -> bool:
    """Send a hello with the account's current token (live slot or saved backup)."""
    service = keychain.CLAUDE_SERVICE if is_live else f"claude-switcher:{email}"
    token = _oauth(keychain.read_credentials(service)).get("accessToken")
    return bool(token) and send_hello(token)
