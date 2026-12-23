"""Decide where each Claude account's usage comes from, for the menu rows."""

from collections.abc import Callable
from pathlib import Path

from claude_switcher import warmup
from claude_switcher.config import AccountInfo, DEFAULT_CONFIG_PATH, load_accounts
from claude_switcher.core import reconcile_live_account, saved_login_belongs_to_account
from claude_switcher.usage import ERROR_LABELS, claude_usage_state, fetch_active_usage, fetch_usage_for_account
from claude_switcher.usage_state import UsageState

CLOBBERED_LABEL = "Saved login is another account's: remove and re-add"
LOGIN_REQUIRED_LABEL = ERROR_LABELS["login_required"]


def row_state(
    account: AccountInfo,
    is_live: bool,
    auto_start: bool = False,
    may_send_hello: Callable[[str], bool] = lambda email: False,
) -> UsageState:
    """Usage for one row: the live slot for the live account, its own backup otherwise."""
    if not is_live and not saved_login_belongs_to_account(account):
        return UsageState(available=False, display=CLOBBERED_LABEL)

    def fetch():
        return fetch_active_usage() if is_live else fetch_usage_for_account(account.email)

    usage = fetch()
    if auto_start and warmup.window_idle(usage) and may_send_hello(account.email):
        if warmup.start_window(account.email, is_live):
            usage = fetch()
    return claude_usage_state(usage)


def all_rows(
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
    for account in load_accounts(config_path):
        if account.provider != "claude":
            continue
        is_live = bool(live) and account.email == live.email
        try:
            states[account.email] = row_state(account, is_live, auto_start, may_send_hello)
        except Exception:
            states[account.email] = UsageState(available=False, display="Usage unavailable")
    return live, states
