"""The user's symptom: with 3+ accounts, a row showed another account's usage or none."""

from unittest.mock import patch

import pytest
from dataclasses import replace

from claude_switcher import claude_rows, core, usage
from claude_switcher.config import AccountInfo, add_account

from tests.test_live_account import FakeKeychain, LIVE, blob

PERCENT_BY_TOKEN = {"live-b": 34.0, "saved-a": 63.0, "saved-c": 10.0}


def fake_request(token):
    if token not in PERCENT_BY_TOKEN:
        return {"error": {"code": "unauthorized"}}
    return {"five_hour": {"utilization": PERCENT_BY_TOKEN[token], "resets_at": "2099-01-01T00:00:00Z"}}


@pytest.fixture
def three_accounts(tmp_path):
    """Config says A is active; the live login is B (changed via /login); C is idle."""
    config = tmp_path / "accounts.json"
    for email, active in (("a@x.com", True), ("b@x.com", False), ("c@x.com", False)):
        uuid = "uuid-" + email[0]
        add_account(AccountInfo(email, "max", "", active, "user",
                                oauth_account={"emailAddress": email, "accountUuid": uuid}), config)
    kc = FakeKeychain({
        LIVE: blob("uuid-b", "live-b"),
        "claude-switcher:a@x.com": blob("uuid-a", "saved-a"),
        "claude-switcher:b@x.com": blob("uuid-b", "", ""),
        "claude-switcher:c@x.com": blob("uuid-c", "saved-c"),
    })
    with patch.object(core, "keychain", kc), patch.object(usage, "keychain", kc), \
         patch.object(core, "_read_oauth_account", return_value={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), \
         patch.object(core, "_write_oauth_account"), \
         patch.object(usage, "_request_usage", side_effect=fake_request):
        yield config, kc


def test_each_row_shows_its_own_account(three_accounts):
    config, _ = three_accounts
    live, states = claude_rows.all_rows(config)
    assert live.email == "b@x.com"
    assert states["a@x.com"].windows[0].percent == 63.0
    assert states["b@x.com"].windows[0].percent == 34.0
    assert states["c@x.com"].windows[0].percent == 10.0


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def test_rate_limit_keeps_last_numbers_and_waits_retry_after(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    calls = []

    def limited_for_c(token):
        calls.append(token)
        if token == "saved-c" and len([t for t in calls if t == "saved-c"]) > 1:
            return {"error": {"code": "rate_limited", "retry_after": 3600.0}}
        return fake_request(token)

    with patch.object(usage, "_request_usage", side_effect=limited_for_c):
        _, first = poller.all_rows(config)
        assert first["c@x.com"].windows[0].percent == 10.0

        clock.now += claude_rows.SAVED_INTERVAL_SECONDS + 1
        _, second = poller.all_rows(config)
        # 429: still shows the last real numbers, marked as stale
        assert second["c@x.com"].windows[0].percent == 10.0
        assert "as of" in second["c@x.com"].display

        c_calls = calls.count("saved-c")
        clock.now += claude_rows.SAVED_INTERVAL_SECONDS + 1  # 10 min later, still inside Retry-After
        poller.all_rows(config)
        assert calls.count("saved-c") == c_calls  # did not ask again

        clock.now += 3600
        poller.all_rows(config)
        assert calls.count("saved-c") == c_calls + 1


def test_saved_accounts_poll_less_often_than_live(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    calls = []
    with patch.object(usage, "_request_usage", side_effect=lambda t: (calls.append(t), fake_request(t))[1]):
        poller.all_rows(config)
        clock.now += claude_rows.LIVE_INTERVAL_SECONDS + 1
        poller.all_rows(config)
    assert calls.count("live-b") == 2
    assert calls.count("saved-a") == 1 and calls.count("saved-c") == 1


def test_rate_limited_with_no_history_says_when(three_accounts):
    config, _ = three_accounts
    poller = claude_rows.UsagePoller(clock=Clock())
    with patch.object(usage, "_request_usage", return_value={"error": {"code": "rate_limited", "retry_after": 1800.0}}):
        _, states = poller.all_rows(config)
    assert states["c@x.com"].display == "Rate limited by Anthropic, retry in 30m"


def test_manual_refresh_does_not_bypass_retry_after(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    calls = []

    def limited(token):
        calls.append(token)
        return {"error": {"code": "rate_limited", "retry_after": 3600.0}}

    with patch.object(usage, "_request_usage", side_effect=limited):
        poller.all_rows(config)
        n = len(calls)
        poller.poll_now()
        clock.now += 5
        poller.all_rows(config)
    assert len(calls) == n


def test_menu_open_refreshes_only_numbers_older_than_a_minute(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    calls = []
    with patch.object(usage, "_request_usage", side_effect=lambda t: (calls.append(t), fake_request(t))[1]):
        poller.all_rows(config)
        n = len(calls)
        clock.now += 30
        poller.refresh_stale()  # menu opened 30 s later: nothing is old enough
        poller.all_rows(config)
        assert len(calls) == n
        clock.now += claude_rows.MENU_OPEN_MIN_AGE_SECONDS
        poller.refresh_stale()  # opened again past the minimum age: every account refreshes
        poller.all_rows(config)
        assert len(calls) == n + 3


def test_menu_open_never_bypasses_retry_after(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    calls = []

    def limited(token):
        calls.append(token)
        return {"error": {"code": "rate_limited", "retry_after": 3600.0}}

    with patch.object(usage, "_request_usage", side_effect=limited):
        poller.all_rows(config)
        n = len(calls)
        clock.now += 120
        poller.refresh_stale()
        poller.all_rows(config)
    assert len(calls) == n


def test_last_numbers_survive_a_restart(three_accounts, tmp_path):
    config, _ = three_accounts
    store = tmp_path / "last_usage.json"
    clock = Clock()
    with patch.object(usage, "_request_usage", side_effect=fake_request):
        claude_rows.UsagePoller(clock=clock, store_path=store).all_rows(config)
    assert store.exists() and oct(store.stat().st_mode & 0o777) == "0o600"

    # App restarts while Anthropic is rate limiting.
    restarted = claude_rows.UsagePoller(clock=clock, store_path=store)
    with patch.object(usage, "_request_usage", return_value={"error": {"code": "rate_limited", "retry_after": 1800.0}}):
        _, states = restarted.all_rows(config)
    assert states["c@x.com"].windows[0].percent == 10.0
    assert "as of" in states["c@x.com"].display


def test_corrupt_store_is_ignored(three_accounts, tmp_path):
    config, _ = three_accounts
    store = tmp_path / "last_usage.json"
    store.write_text("{not json")
    with patch.object(usage, "_request_usage", side_effect=fake_request):
        _, states = claude_rows.UsagePoller(clock=Clock(), store_path=store).all_rows(config)
    assert states["a@x.com"].windows[0].percent == 63.0


def test_old_snapshot_shows_date():
    assert claude_rows._as_of(2_000_000_000.0 - 3 * 86400, now=2_000_000_000.0)[:3].isalpha()
    assert ":" in claude_rows._as_of(2_000_000_000.0 - 60, now=2_000_000_000.0)


def test_rate_limit_countdown_moves_while_waiting(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    with patch.object(usage, "_request_usage", return_value={"error": {"code": "rate_limited", "retry_after": 1800.0}}):
        _, first = poller.all_rows(config)
        assert first["c@x.com"].display.endswith("retry in 30m")
        clock.now += 600  # 10 minutes later, still inside the wait, no new request
        _, later = poller.all_rows(config)
    assert later["c@x.com"].display.endswith("retry in 20m")


def test_menu_bar_title_always_shows_something():
    from claude_switcher.usage_state import UsageState, UsageWindow
    live = UsageState(True, "5h 49%", (UsageWindow("5h", 49.0),))
    assert claude_rows.menu_bar_title(live) == "49%"
    assert claude_rows.menu_bar_title(replace(live, stale=True)) == "~49%"
    assert claude_rows.menu_bar_title(UsageState(False, "Rate limited by Anthropic, retry in 12m")) == "--%"
    assert claude_rows.menu_bar_title(None) == ""  # no Claude account at all


def test_rate_limited_row_with_saved_numbers_is_marked_stale(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    with patch.object(usage, "_request_usage", side_effect=fake_request):
        poller.all_rows(config)
    clock.now += claude_rows.LIVE_INTERVAL_SECONDS + 1
    with patch.object(usage, "_request_usage", return_value={"error": {"code": "rate_limited", "retry_after": 600.0}}):
        live, states = poller.all_rows(config)
    assert claude_rows.menu_bar_title(states[live.email]) == "~34%"


def test_live_interval_follows_setting(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    poller.live_interval = 120
    calls = []
    with patch.object(usage, "_request_usage", side_effect=lambda t: (calls.append(t), fake_request(t))[1]):
        poller.all_rows(config)
        clock.now += 121
        poller.all_rows(config)
    assert calls.count("live-b") == 2
    assert calls.count("saved-a") == 1  # saved accounts keep their own 10-minute interval


def _two_windows(stale=False):
    from claude_switcher.usage_state import UsageState, UsageWindow
    return UsageState(True, "", (UsageWindow("5h", 49.0), UsageWindow("7d", 20.4)), stale=stale)


def test_menu_bar_title_parts_are_optional():
    from claude_switcher.config import AppSettings
    title = claude_rows.menu_bar_title
    state = _two_windows()
    assert title(state, "Lyzr", AppSettings()) == "49%"  # default unchanged
    assert title(state, "Lyzr", AppSettings(bar_account=True)) == "Lyzr · 49%"
    assert title(state, "Lyzr", AppSettings(bar_session=False, bar_weekly=True)) == "7d 20%"
    both = AppSettings(bar_account=True, bar_weekly=True)
    assert title(state, "Lyzr", both) == "Lyzr · 5h 49% · 7d 20%"
    assert title(_two_windows(stale=True), "Lyzr", both) == "Lyzr · 5h ~49% · 7d ~20%"
    assert title(state, "Lyzr", AppSettings(bar_session=False)) == ""  # icon only


def test_menu_bar_title_shortens_long_names():
    from claude_switcher.config import AppSettings
    out = claude_rows.menu_bar_title(_two_windows(), "International Business Machines", AppSettings(bar_account=True))
    assert out == "International… · 49%"


def _counting(calls):
    return lambda token: (calls.append(token), fake_request(token))[1]


def test_refresh_spam_requests_each_account_at_most_once_a_minute(three_accounts):
    config, _ = three_accounts
    clock = Clock()
    poller = claude_rows.UsagePoller(clock=clock)
    calls = []
    with patch.object(usage, "_request_usage", side_effect=_counting(calls)):
        poller.all_rows(config)
        first = len(calls)
        for _ in range(5):  # clicking the refresh button over and over
            clock.now += 10
            poller.poll_now()
            _, states = poller.all_rows(config)
        assert len(calls) == first
        assert states["b@x.com"].available  # numbers stay on screen meanwhile
        clock.now += 11  # now 61 s after the first request
        poller.poll_now()
        poller.all_rows(config)
    assert len(calls) == 2 * first


def test_retry_after_survives_a_restart(three_accounts, tmp_path):
    config, _ = three_accounts
    store = tmp_path / "last_usage.json"
    clock = Clock()
    limited = {"error": {"code": "rate_limited", "retry_after": 1800.0}}
    with patch.object(usage, "_request_usage", return_value=limited):
        claude_rows.UsagePoller(clock=clock, store_path=store).all_rows(config)
    clock.now += 600
    calls = []
    with patch.object(usage, "_request_usage", side_effect=_counting(calls)):
        _, states = claude_rows.UsagePoller(clock=clock, store_path=store).all_rows(config)
    assert calls == []
    assert "retry in 20m" in states["b@x.com"].display


def test_relaunch_within_a_minute_does_not_request_again(three_accounts, tmp_path):
    config, _ = three_accounts
    store = tmp_path / "last_usage.json"
    clock = Clock()
    with patch.object(usage, "_request_usage", side_effect=fake_request):
        claude_rows.UsagePoller(clock=clock, store_path=store).all_rows(config)
    clock.now += 20
    calls = []
    with patch.object(usage, "_request_usage", side_effect=_counting(calls)):
        _, states = claude_rows.UsagePoller(clock=clock, store_path=store).all_rows(config)
    assert calls == []
    assert states["b@x.com"].available and states["b@x.com"].stale  # saved numbers shown


def test_saved_timing_from_a_wrong_clock_cannot_block_for_long(three_accounts, tmp_path):
    import json
    config, _ = three_accounts
    store = tmp_path / "last_usage.json"
    clock = Clock()
    far = clock.now + 30 * 86400  # written while the clock was a month ahead
    (tmp_path / claude_rows.POLL_STATE_FILE).write_text(json.dumps(
        {"b@x.com": {"polled": far, "retry_until": far}, "a@x.com": {"polled": "junk"}, "c@x.com": 5}
    ))
    poller = claude_rows.UsagePoller(clock=clock, store_path=store)
    calls = []
    with patch.object(usage, "_request_usage", side_effect=_counting(calls)):
        poller.all_rows(config)
        assert "live-b" not in calls  # still honours a recent-looking limit...
        clock.now += claude_rows.MAX_SAVED_WAIT_SECONDS + 1
        poller.all_rows(config)
    assert "live-b" in calls  # ...but never longer than the cap
    assert "saved-a" in calls and "saved-c" in calls  # malformed entries ignored


def test_removed_accounts_are_pruned_from_saved_timing(three_accounts, tmp_path):
    import json
    config, _ = three_accounts
    store = tmp_path / "last_usage.json"
    (tmp_path / claude_rows.POLL_STATE_FILE).write_text(json.dumps({"gone@x.com": {"polled": 1.0}}))
    with patch.object(usage, "_request_usage", side_effect=fake_request):
        claude_rows.UsagePoller(clock=Clock(), store_path=store).all_rows(config)
    saved = json.loads((tmp_path / claude_rows.POLL_STATE_FILE).read_text())
    assert "gone@x.com" not in saved and "b@x.com" in saved
    assert oct((tmp_path / claude_rows.POLL_STATE_FILE).stat().st_mode & 0o777) == "0o600"
