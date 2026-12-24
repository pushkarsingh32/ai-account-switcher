"""Decide where each Claude account's usage comes from, for the menu rows."""

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from claude_switcher import warmup
from claude_switcher.config import AccountInfo, AppSettings, DEFAULT_CONFIG_PATH, DEFAULT_REFRESH_MINUTES, load_accounts
from claude_switcher.jsonfile import read_json_dict, write_private_json
from claude_switcher.core import reconcile_live_account, saved_login_belongs_to_account
from claude_switcher.usage import ERROR_LABELS, claude_usage_state, fetch_active_usage, fetch_usage_for_account
from claude_switcher.usage_state import UsageState

CLOBBERED_LABEL = "Saved login is another account's: remove and re-add"
LOGIN_REQUIRED_LABEL = ERROR_LABELS["login_required"]


LIVE_INTERVAL_SECONDS = DEFAULT_REFRESH_MINUTES * 60
SAVED_INTERVAL_SECONDS = 600
# Opening the menu refreshes numbers older than this, so frequent opens cannot flood the API.
MENU_OPEN_MIN_AGE_SECONDS = 60
# Hard floor per account for every path (timer, menu open, refresh button, relaunch).
MIN_GAP_SECONDS = 60
# A saved Retry-After further ahead than this came from a wrong clock (longest seen: ~1 h).
MAX_SAVED_WAIT_SECONDS = 2 * 3600
POLL_STATE_FILE = "poll_state.json"
DEFAULT_BACKOFF_SECONDS = 900
# Application Support, not Caches: macOS may clear Caches, and these numbers are what
# the menu shows after a restart while Anthropic is rate limiting.
LAST_USAGE_PATH = Path.home() / "Library" / "Application Support" / "ai-account-switcher" / "last_usage.json"


def _as_of(at: float, now: float | None = None) -> str:
    """'14:05' for today, 'Dec 22 14:05' for older snapshots."""
    now = time.time() if now is None else now
    same_day = time.localtime(at)[:3] == time.localtime(now)[:3]
    return time.strftime("%H:%M" if same_day else "%b %d %H:%M", time.localtime(at))


def _fetch_with_warmup(account, is_live, auto_start, may_send_hello) -> dict | None:
    """Raw usage for one row: the live slot for the live account, its own backup otherwise."""
    usage = fetch_active_usage() if is_live else fetch_usage_for_account(account.email)
    if auto_start and warmup.window_idle(usage) and may_send_hello(account.email):
        # No second request: the new window's numbers come with the next refresh.
        warmup.start_window(account.email, is_live)
    return usage


def _usage_fields(usage: dict) -> dict:
    """Keep only what the menu needs from a usage response."""
    return {key: usage[key] for key in ("five_hour", "seven_day") if isinstance(usage.get(key), dict)}


BAR_NAME_MAX = 14


def menu_bar_title(state: UsageState | None, name: str | None = None, settings: AppSettings | None = None) -> str:
    """Text next to the menu bar icon for the live Claude account.

    Parts are chosen in Settings -> Menu bar shows: account name, 5-hour usage,
    weekly usage. '~49%' marks last known numbers (rate limited or offline) and
    '--%' a number not read yet, so the icon never looks broken.
    """
    if state is None:
        return ""
    settings = settings or AppSettings()
    windows = {w.label: w for w in state.windows}

    def percent(label: str) -> str:
        window = windows.get(label)
        if window is None:
            return "--%"
        return f"{'~' if state.stale else ''}{window.percent:.0f}%"

    parts = []
    if settings.bar_account and name:
        parts.append(name if len(name) <= BAR_NAME_MAX else name[:BAR_NAME_MAX - 1].rstrip() + "\u2026")
    both = settings.bar_session and settings.bar_weekly
    if settings.bar_session:
        parts.append(f"5h {percent('5h')}" if both else percent("5h"))
    if settings.bar_weekly:
        parts.append(f"7d {percent('7d')}")
    return " \u00b7 ".join(parts)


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

    def __init__(self, clock: Callable[[], float] = time.time, store_path: Path | None = None):
        self._clock = clock
        self._store_path = store_path
        self.live_interval = LIVE_INTERVAL_SECONDS  # set from Settings -> Refresh every
        # Raw usage response + when it was read, so reset countdowns are recomputed later.
        self._last_good: dict[str, tuple[dict, float]] = self._load()
        self._last_shown: dict[str, UsageState] = {}
        self._next_poll: dict[str, float] = {}
        # Both survive a restart (POLL_STATE_FILE), so relaunching never re-asks too soon.
        self._retry_until: dict[str, float] = {}  # from Anthropic's Retry-After; never cleared early
        self._last_polled: dict[str, float] = {}
        self._load_poll_state()

    def refresh_stale(self, min_age: float = MENU_OPEN_MIN_AGE_SECONDS) -> None:
        """On menu open: make numbers older than min_age due now. Retry-After still holds."""
        for email, polled_at in self._last_polled.items():
            self._next_poll[email] = min(self._next_poll.get(email, 0), polled_at + min_age)

    def poll_now(self) -> None:
        """Skip the normal intervals on the next refresh (manual refresh, switch). Retry-After still holds."""
        self._next_poll.clear()

    def _poll_state_path(self) -> Path | None:
        return self._store_path.with_name(POLL_STATE_FILE) if self._store_path else None

    def _load(self) -> dict[str, tuple[dict, float]]:
        if not self._store_path:
            return {}
        good = {}
        for email, entry in read_json_dict(self._store_path).items():
            try:
                if isinstance(entry.get("usage"), dict):
                    good[email] = (entry["usage"], float(entry["at"]))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        return good

    def _load_poll_state(self) -> None:
        path = self._poll_state_path()
        now = self._clock()
        for email, entry in (read_json_dict(path) if path else {}).items():
            try:
                polled, retry = float(entry["polled"]), float(entry.get("retry_until", 0))
                # Clamp times from a clock that has since moved back.
                self._last_polled[email] = min(polled, now)
                self._retry_until[email] = min(retry, now + MAX_SAVED_WAIT_SECONDS)
            except (AttributeError, KeyError, TypeError, ValueError):
                continue

    def _save(self) -> None:
        """Persist last numbers and request timing; never break a refresh over it."""
        if not self._store_path:
            return
        usage = {email: {"usage": u, "at": at} for email, (u, at) in self._last_good.items()}
        timing = {
            email: {"polled": polled, "retry_until": self._retry_until.get(email, 0)}
            for email, polled in self._last_polled.items()
        }
        try:
            write_private_json(self._store_path, usage)
            write_private_json(self._poll_state_path(), timing)
        except OSError:
            pass

    def _forget_removed(self, current: set[str]) -> None:
        for per_account in (self._last_good, self._last_shown, self._next_poll, self._retry_until, self._last_polled):
            for email in set(per_account) - current:
                del per_account[email]

    def _wait_until(self, email: str) -> float:
        """Earliest time this account may be asked again: the normal interval, Anthropic's
        Retry-After, and never sooner than MIN_GAP after the last request, whoever asks."""
        return max(
            self._next_poll.get(email, 0),
            self._retry_until.get(email, 0),
            self._last_polled.get(email, 0) + MIN_GAP_SECONDS,
        )

    def _waiting_state(self, email: str, now: float) -> UsageState:
        """What to show for an account that is not asked this time."""
        if now < self._retry_until.get(email, 0):
            return self._rate_limited_state(email, now)
        if email in self._last_shown:
            return self._last_shown[email]
        return self._stale(email, "Usage unavailable")  # just relaunched: saved numbers

    def _rate_limited_state(self, email: str, now: float) -> UsageState:
        """Built from the stored deadline each time, so the countdown moves."""
        wait = max(0.0, self._retry_until.get(email, now) - now)
        return self._stale(email, f"Rate limited by Anthropic, retry in {_format_wait(wait)}")

    def _stale(self, email: str, reason: str) -> UsageState:
        good = self._last_good.get(email)
        state = claude_usage_state(good[0]) if good else None
        if not state or not state.available:
            return UsageState(available=False, display=reason)
        return replace(state, display=f"{state.display} (as of {_as_of(good[1], self._clock())})", stale=True)

    def _poll(self, account, is_live, auto_start, may_send_hello) -> UsageState:
        now = self._clock()
        email = account.email
        self._last_polled[email] = now
        interval = self.live_interval if is_live else SAVED_INTERVAL_SECONDS
        if not is_live and not saved_login_belongs_to_account(account):
            self._next_poll[email] = now + interval
            return UsageState(available=False, display=CLOBBERED_LABEL)

        usage = _fetch_with_warmup(account, is_live, auto_start, may_send_hello)
        error = (usage or {}).get("error") if isinstance(usage, dict) else None
        if isinstance(error, dict) and error.get("code") == "rate_limited":
            wait = float(error.get("retry_after") or 0)
            if not wait > 0:  # missing, zero or invalid header
                wait = DEFAULT_BACKOFF_SECONDS
            self._retry_until[email] = now + wait
            self._next_poll[email] = now + interval
            return self._rate_limited_state(email, now)

        self._next_poll[email] = now + interval
        state = claude_usage_state(usage)
        if state.available:
            self._last_good[email] = (_usage_fields(usage), now)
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
        asked = False
        for account in load_accounts(config_path):
            if account.provider != "claude":
                continue
            email = account.email
            is_live = bool(live) and email == live.email
            if now < self._wait_until(email):
                states[email] = self._waiting_state(email, now)
                continue
            try:
                states[email] = self._poll(account, is_live, auto_start, may_send_hello)
            except Exception:
                states[email] = UsageState(available=False, display="Usage unavailable")
            self._last_shown[email] = states[email]
            asked = True
        if asked:
            self._forget_removed(set(states))
            self._save()  # once per refresh, after 429s too, so a relaunch honours them
        return live, states


def all_rows(
    config_path: Path = DEFAULT_CONFIG_PATH,
    auto_start: bool = False,
    may_send_hello: Callable[[str], bool] = lambda email: False,
) -> tuple[AccountInfo | None, dict[str, UsageState]]:
    """One-off poll of every account (no history, no backoff)."""
    return UsagePoller().all_rows(config_path, auto_start, may_send_hello)
