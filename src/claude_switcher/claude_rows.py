"""Decide where each Claude account's usage comes from, for the menu rows."""

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from claude_switcher import warmup
from claude_switcher.config import AccountInfo, DEFAULT_CONFIG_PATH, load_accounts
from claude_switcher.core import reconcile_live_account, saved_login_belongs_to_account
from claude_switcher.usage import ERROR_LABELS, claude_usage_state, fetch_active_usage, fetch_usage_for_account
from claude_switcher.usage_state import UsageState

CLOBBERED_LABEL = "Saved login is another account's: remove and re-add"
LOGIN_REQUIRED_LABEL = ERROR_LABELS["login_required"]


LIVE_INTERVAL_SECONDS = 300
SAVED_INTERVAL_SECONDS = 600
# Opening the menu refreshes numbers older than this, so frequent opens cannot flood the API.
MENU_OPEN_MIN_AGE_SECONDS = 60
DEFAULT_BACKOFF_SECONDS = 900


def _fetch_with_warmup(account, is_live, auto_start, may_send_hello) -> dict | None:
    """Raw usage for one row: the live slot for the live account, its own backup otherwise."""
    def fetch():
        return fetch_active_usage() if is_live else fetch_usage_for_account(account.email)

    usage = fetch()
    if auto_start and warmup.window_idle(usage) and may_send_hello(account.email):
        if warmup.start_window(account.email, is_live):
            usage = fetch()
    return usage


def _format_wait(seconds: float) -> str:
    minutes = max(1, int(seconds // 60))
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


class UsagePoller:
    """Polls Claude usage politely: the usage endpoint has a strict per-account limit.

    Observed 2026-12-23: polling every account every 2 minutes, on top of Claude Code's
    own polling of the live account, got a 429 with Retry-After of about an hour. So:
    the live account is polled every LIVE_INTERVAL, saved accounts every SAVED_INTERVAL,
    Retry-After is honoured, and the last real numbers stay on screen meanwhile.
    """

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._last_good: dict[str, tuple[UsageState, float]] = {}
        self._last_shown: dict[str, UsageState] = {}
        self._next_poll: dict[str, float] = {}
        self._retry_until: dict[str, float] = {}  # from Anthropic's Retry-After; never cleared early
        self._last_polled: dict[str, float] = {}

    def refresh_stale(self, min_age: float = MENU_OPEN_MIN_AGE_SECONDS) -> None:
        """On menu open: make numbers older than min_age due now. Retry-After still holds."""
        for email, polled_at in self._last_polled.items():
            self._next_poll[email] = min(self._next_poll.get(email, 0), polled_at + min_age)

    def poll_now(self) -> None:
        """Skip the normal intervals on the next refresh (manual refresh, switch). Retry-After still holds."""
        self._next_poll.clear()

    def _stale(self, email: str, reason: str) -> UsageState:
        good = self._last_good.get(email)
        if not good:
            return UsageState(available=False, display=reason)
        state, at = good
        stamp = time.strftime("%H:%M", time.localtime(at))
        return replace(state, display=f"{state.display} (as of {stamp})")

    def _poll(self, account, is_live, auto_start, may_send_hello) -> UsageState:
        now = self._clock()
        email = account.email
        self._last_polled[email] = now
        interval = LIVE_INTERVAL_SECONDS if is_live else SAVED_INTERVAL_SECONDS
        if not is_live and not saved_login_belongs_to_account(account):
            self._next_poll[email] = now + interval
            return UsageState(available=False, display=CLOBBERED_LABEL)

        usage = _fetch_with_warmup(account, is_live, auto_start, may_send_hello)
        error = (usage or {}).get("error") if isinstance(usage, dict) else None
        if isinstance(error, dict) and error.get("code") == "rate_limited":
            wait = float(error.get("retry_after") or 0) or DEFAULT_BACKOFF_SECONDS
            self._retry_until[email] = now + wait
            self._next_poll[email] = now + interval
            return self._stale(email, f"Rate limited by Anthropic, retry in {_format_wait(wait)}")

        self._next_poll[email] = now + interval
        state = claude_usage_state(usage)
        if state.available:
            self._last_good[email] = (state, now)
            return state
        if isinstance(error, dict) and error.get("code") == "offline":
            return self._stale(email, state.display)
        return state

    def all_rows(
        self,
        config_path: Path = DEFAULT_CONFIG_PATH,
        auto_start: bool = False,
        may_send_hello: Callable[[str], bool] = lambda email: False,
    ) -> tuple[AccountInfo | None, dict[str, UsageState]]:
        """Reconcile with the live login, then return (live account, state per email)."""
        try:
            live = reconcile_live_account(config_path)
        except Exception:
            live = None
        states = {}
        now = self._clock()
        for account in load_accounts(config_path):
            if account.provider != "claude":
                continue
            email = account.email
            is_live = bool(live) and email == live.email
            wait_until = max(self._next_poll.get(email, 0), self._retry_until.get(email, 0))
            if email in self._last_shown and now < wait_until:
                states[email] = self._last_shown[email]
                continue
            try:
                states[email] = self._poll(account, is_live, auto_start, may_send_hello)
            except Exception:
                states[email] = UsageState(available=False, display="Usage unavailable")
            self._last_shown[email] = states[email]
        return live, states


def all_rows(
    config_path: Path = DEFAULT_CONFIG_PATH,
    auto_start: bool = False,
    may_send_hello: Callable[[str], bool] = lambda email: False,
) -> tuple[AccountInfo | None, dict[str, UsageState]]:
    """One-off poll of every account (no history, no backoff)."""
    return UsagePoller().all_rows(config_path, auto_start, may_send_hello)
