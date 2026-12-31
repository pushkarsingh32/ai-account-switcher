from dataclasses import replace

import pytest

from claude_switcher.account_card import build_card, shown_percent, suggest_switch, usage_level
from claude_switcher.account_display import account_rows
from claude_switcher.card_views import PALETTE, TINTS
from claude_switcher.codex_usage import codex_usage_state
from claude_switcher.config import (
    AccountInfo, AppSettings, add_account, get_short_name, load_settings, remove_account, save_settings,
    set_short_name, update_settings,
)
from claude_switcher.usage import claude_usage_state
from claude_switcher.usage_state import UsageState, UsageWindow

NOW = 1_800_000_000.0
ACCOUNT = AccountInfo("a@acme.com", "team", "Acme Corp", True, "user")
ROW = account_rows([ACCOUNT])[0]


def state(session=21.0, weekly=37.0, resets=3600.0, **changes):
    windows = (UsageWindow("5h", session, None, NOW + resets), UsageWindow("7d", weekly, None, NOW + 250_000))
    return replace(UsageState(True, "", windows, read_at=NOW - 10), **changes)


def card(usage, **options):
    return build_card(ROW, usage, **{"active": False, "now": NOW, **options})


def test_normal_card():
    shown = card(state(), active=True, position=2, format_time=lambda at: f"at {at - NOW:.0f}")
    assert (shown.name, shown.plan, shown.status, shown.shortcut) == ("Acme Corp", "team", "Updated just now", "\u23182")
    assert [(b.label, b.value, b.level, b.reset) for b in shown.bars] == [
        ("5h", "21%", "ok", "resets 1h 0m"), ("7d", "37%", "ok", "resets 2d 21h")]
    assert "a@acme.com" in shown.tooltip and "5h resets at 3600" in shown.tooltip
    assert shown.spoken.startswith("Acme Corp (team), active, Updated just now, 5h 21% resets 1h 0m")


@pytest.mark.parametrize("usage, options, status, problem", [
    (None, {}, "Loading usage\u2026", False),
    (state(), {"has_login": False}, "No saved login: remove and add again", True),
    (UsageState(False, "Login required (log in again)"), {}, "Login required (log in again)", True),
    (state(stale=True, note="Rate limited, retry in 34m"), {}, "Rate limited, retry in 34m \u00b7 updated just now", True),
    (state(stale=True, note="", read_at=NOW - 7200), {}, "Updated 2h 0m ago", False),  # right after a relaunch
    (state(stale=True, note="", read_at=None), {}, "Last known numbers", False),
])
def test_states(usage, options, status, problem):
    shown = card(usage, **options)
    assert (shown.status, shown.problem) == (status, problem)
    assert len(shown.bars) == 2


def test_countdown_moves_without_a_refresh_and_ends():
    assert card(state(), now=NOW + 1800).bars[0].reset == "resets 30m"
    ended = card(state(session=88.0), now=NOW + 3601).bars[0]
    assert (ended.value, ended.level, ended.fraction, ended.reset) == ("--%", "unknown", 0.0, "just reset")


def test_window_not_started():
    idle = claude_usage_state({"five_hour": {"utilization": 0, "resets_at": None}, "seven_day": {"utilization": 3}})
    assert [bar.reset for bar in card(idle).bars] == ["not started", ""]


def test_remaining_flips_number_and_bar_but_not_color():
    bar = card(state(session=88.0), remaining=True).bars[0]
    assert (bar.value, bar.level) == ("12% left", "warn")
    assert bar.fraction == pytest.approx(0.12)
    assert shown_percent(130, remaining=True) == "0%"
    assert card(state(session=130.0)).bars[0].fraction == 1.0


def test_levels():
    assert [usage_level(p) for p in (0, 74.9, 75, 89.9, 90, 100)] == ["ok", "ok", "warn", "warn", "critical", "critical"]


def test_shortcuts_stop_at_nine():
    assert card(state(), position=9).shortcut == "\u23189"
    assert card(state(), position=10).shortcut == ""


def suggest(usage, can=lambda account: True):
    accounts = [AccountInfo(f"{n}@x.com", "team", "", n == "a", "user") for n in "abc"]
    accounts.append(AccountInfo("z@x.com", "plus", "", False, "user", provider="codex"))
    states = {("claude", f"{n}@x.com"): value for n, value in usage.items()}
    states[("codex", "z@x.com")] = state(0, 0)
    found = suggest_switch("claude", accounts, states, can)
    return found and found.target_email


def test_suggestion():
    assert suggest({"a": state(84), "b": state(1)}) is None
    assert suggest({"a": state(10, 86), "b": state(50), "c": state(20)}) == "c@x.com"
    assert suggest({"a": state(99), "b": state(50), "c": state(5)}, lambda a: a.email != "c@x.com") == "b@x.com"
    assert suggest({"a": state(99), "b": state(90), "c": UsageState(False, "Offline")}) is None
    assert suggest({}) is None


def test_codex_window_names_come_from_their_length():
    def labels(*seconds):
        keys = ("primary_window", "secondary_window")
        windows = {k: {"used_percent": 5, "limit_window_seconds": s, "reset_at": NOW} for k, s in zip(keys, seconds)}
        return [w.label for w in codex_usage_state({"rate_limit": windows}).windows]

    assert labels(18000, 604800) == ["5h", "7d"]
    assert labels(604800) == ["7d"]
    assert labels(None, "x") == ["1h", "7d"]  # unknown length: the earlier names


def test_short_names_and_bar_settings_are_kept_and_cleaned(tmp_path):
    config = tmp_path / "accounts.json"
    add_account(ACCOUNT, config)
    set_short_name("claude", ACCOUNT.email, "  A very long name indeed ", config)
    assert get_short_name(load_settings(config), "claude", ACCOUNT.email) == "A very long na"
    assert get_short_name(load_settings(config), "codex", ACCOUNT.email) is None
    add_account(ACCOUNT, config)  # signing in again keeps the name
    assert load_settings(config).short_names
    remove_account(ACCOUNT.email, config)
    assert load_settings(config).short_names == {}
    with pytest.raises(ValueError):
        update_settings(config, bar_style="huge")
    save_settings(AppSettings(bar_style=["bad"], short_names={"claude:a": 5, "claude:b": " "}), config)
    assert (load_settings(config).bar_style, load_settings(config).short_names) == ("custom", {})


def _luminance(rgb):
    channels = [(rgb >> shift & 255) / 255 for shift in (16, 8, 0)]
    red, green, blue = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _over(background, tint):
    """A background under one of the cards' see-through fills."""
    white, alpha = tint
    channels = [(background >> shift & 255) * (1 - alpha) + 255 * white * alpha for shift in (16, 8, 0)]
    return sum(round(channel) << shift for channel, shift in zip(channels, (16, 8, 0)))


# The menu lets the windows behind it shine through, so its background varies. These are
# the least favourable ones measured on screen: (light, dark).
MENU_BACKGROUND = (0xBBBBC0, 0x544950)


@pytest.mark.parametrize("theme", [0, 1], ids=["light", "dark"])
@pytest.mark.parametrize("name, fill", [
    ("text", None), ("muted", None), ("warn_text", None), ("critical_text", None),
    ("text", "active"), ("muted", "active"), ("ok_text", "active"), ("warn_text", "active"), ("critical_text", "active"),
])
def test_text_is_readable(name, fill, theme):
    background = _over(MENU_BACKGROUND[theme], TINTS[fill][theme]) if fill else MENU_BACKGROUND[theme]
    light, dark = sorted((_luminance(PALETTE[name][theme]), _luminance(background)), reverse=True)
    assert (light + 0.05) / (dark + 0.05) >= 4.5
