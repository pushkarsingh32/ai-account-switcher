"""What one account's card says. Plain data only: card_views.py draws it."""

from collections.abc import Callable
from dataclasses import dataclass

from claude_switcher.account_display import AccountRow
from claude_switcher.auto_switch import account_key
from claude_switcher.config import AccountInfo
from claude_switcher.usage_state import UsageState, UsageWindow, format_countdown

# Usage colors, by percent used.
WARN_PERCENT = 75
CRITICAL_PERCENT = 90
# From here the menu suggests switching to an account with more room.
NEAR_LIMIT_PERCENT = 85
NO_NUMBER = "--%"
DEFAULT_WINDOWS = ("5h", "7d")
MAX_SHORTCUTS = 9


def usage_level(percent: float) -> str:
    """'ok', 'warn' or 'critical'. Always from percent used, also when showing what is left."""
    if percent >= CRITICAL_PERCENT:
        return "critical"
    return "warn" if percent >= WARN_PERCENT else "ok"


def shown_percent(percent: float, remaining: bool = False, stale: bool = False) -> str:
    """'21%', or '79%' when showing what is left; '~' marks last known numbers."""
    value = max(0.0, 100 - percent) if remaining else percent
    return f"{'~' if stale else ''}{value:.0f}%"


@dataclass(frozen=True)
class UsageBar:
    label: str
    value: str
    fraction: float  # filled part, 0-1
    level: str  # "ok" | "warn" | "critical" | "unknown"
    reset: str = ""


@dataclass(frozen=True)
class AccountCard:
    name: str
    plan: str
    active: bool
    enabled: bool
    status: str
    problem: bool  # the status needs attention
    bars: tuple[UsageBar, ...]
    shortcut: str
    tooltip: str

    @property
    def spoken(self) -> str:
        """The card as one line, for VoiceOver."""
        parts = [f"{self.name} ({self.plan})", "active" if self.active else "", self.status]
        parts += [f"{bar.label} {bar.value} {bar.reset}".strip() for bar in self.bars]
        return ", ".join(part for part in parts if part)


def _bar(window: UsageWindow, now: float, remaining: bool, stale: bool) -> UsageBar:
    if window.ended(now):
        return UsageBar(window.label, NO_NUMBER, 0.0, "unknown", "just reset")
    used = min(max(window.percent / 100, 0.0), 1.0)
    if window.resets_at is not None:
        reset = f"resets {format_countdown(window.resets_at - now)}"
    else:
        reset = "not started" if window.percent == 0 else ""
    return UsageBar(
        window.label,
        shown_percent(window.percent, remaining, stale) + (" left" if remaining else ""),
        1 - used if remaining else used,
        usage_level(window.percent),
        reset,
    )


def _age(seconds: float) -> str:
    return "just now" if seconds < 60 else f"{format_countdown(seconds)} ago"


def _status(state: UsageState | None, has_login: bool, now: float) -> tuple[str, bool]:
    """The line under the name, and whether it reports a problem."""
    if not has_login:
        return "No saved login: remove and add again", True
    if state is None:
        return "Loading usage\u2026", False
    if not state.available:
        return state.note or state.display, True
    age = f"updated {_age(now - state.read_at)}" if state.read_at is not None else ""
    if state.stale:
        return " \u00b7 ".join(part for part in (state.note, age) if part) or "Last known numbers", bool(state.note)
    return age, False


def build_card(
    row: AccountRow,
    state: UsageState | None,
    *,
    active: bool,
    has_login: bool = True,
    remaining: bool = False,
    position: int = 0,
    now: float,
    format_time: Callable[[float], str] = str,
) -> AccountCard:
    """position: 1-based place in the menu; the first nine get a Command-number shortcut."""
    status, problem = _status(state, has_login, now)
    known = has_login and state is not None and state.available
    if known:
        bars = tuple(_bar(window, now, remaining, state.stale) for window in state.windows)
    else:
        bars = tuple(UsageBar(label, NO_NUMBER, 0.0, "unknown") for label in DEFAULT_WINDOWS)

    tooltip = [row.tooltip]
    if problem:
        tooltip.append(status if state is None or state.available else state.display)
    if known:
        tooltip += [
            f"{window.label} resets {format_time(window.resets_at)}"
            for window in state.windows
            if window.resets_at is not None and window.resets_at > now
        ]
    return AccountCard(
        name=row.name,
        plan=row.plan,
        active=active,
        enabled=has_login,
        status=status[:1].upper() + status[1:],
        problem=problem,
        bars=bars,
        shortcut=f"\u2318{position}" if 1 <= position <= MAX_SHORTCUTS and has_login else "",
        tooltip="\n".join(tooltip),
    )


@dataclass(frozen=True)
class Suggestion:
    """'You are near the limit here; this account has the most room.'"""

    provider: str
    active_email: str
    target_email: str
    target_percent: float


def suggest_switch(
    provider: str,
    accounts: list[AccountInfo],
    usage_by_account: dict[tuple[str, str], UsageState],
    can_switch_to: Callable[[AccountInfo], bool],
) -> Suggestion | None:
    """The account with the lowest known usage, once the active one is near its limit.

    usage_by_account must hold current numbers only: see UsageState.at.
    """
    accounts = [account for account in accounts if account.provider == provider]
    active = next((account for account in accounts if account.active), None)

    def percent(account: AccountInfo) -> float | None:
        state = usage_by_account.get(account_key(account))
        return state.max_percent if state and state.available else None

    if active is None or (percent(active) or 0) < NEAR_LIMIT_PERCENT:
        return None
    known = [(percent(account), account) for account in accounts if not account.active]
    with_room = [(used, account) for used, account in known if used is not None and used < NEAR_LIMIT_PERCENT]
    # Checked last, lowest usage first: it reads the Keychain.
    for used, account in sorted(with_room, key=lambda pair: pair[0]):
        if can_switch_to(account):
            return Suggestion(provider, active.email, account.email, used)
    return None
