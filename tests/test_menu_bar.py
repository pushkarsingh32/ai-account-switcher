from dataclasses import replace

import pytest

from claude_switcher.config import AppSettings
from claude_switcher.menu_bar import bar_parts, bar_title, default_short_name
from claude_switcher.usage_state import UsageState, UsageWindow

BOTH = UsageState(True, "", (UsageWindow("5h", 49.0), UsageWindow("7d", 20.4)))


def test_always_shows_something():
    live = UsageState(True, "5h 49%", (UsageWindow("5h", 49.0),))
    assert bar_title(live) == "49%"
    assert bar_title(replace(live, stale=True)) == "~49%"
    assert bar_title(UsageState(False, "Rate limited")) == "--%"
    assert bar_title(UsageState(False, ""), "Acme", AppSettings(bar_style="minimal")) == "--%"
    assert bar_title(None) == ""  # no Claude account at all


@pytest.mark.parametrize("settings, expected", [
    ({}, "49%"),
    ({"bar_account": True}, "Acme Corp \u00b7 49%"),
    ({"bar_session": False, "bar_weekly": True}, "7d 20%"),
    ({"bar_account": True, "bar_weekly": True}, "Acme Corp \u00b7 5h 49% \u00b7 7d 20%"),
    ({"bar_session": False}, ""),  # icon only
    ({"bar_style": "minimal"}, "49%"),
    ({"bar_style": "compact"}, "Acme \u00b7 5h 49% \u00b7 7d 20%"),
    ({"bar_style": "full"}, "Acme Corp \u00b7 5h 49% \u00b7 7d 20%"),
    ({"bar_style": "full", "show_remaining": True}, "Acme Corp \u00b7 5h 51% \u00b7 7d 80%"),
    ({"bar_style": "minimal", "show_remaining": True}, "51%"),  # still the window closest to its limit
])
def test_styles_and_parts(settings, expected):
    assert bar_title(BOTH, "Acme Corp", AppSettings(**settings)) == expected


def test_names():
    assert bar_title(BOTH, "International Business Machines", AppSettings(bar_account=True)) == "International\u2026 \u00b7 49%"
    assert bar_title(BOTH, "Acme Corp", AppSettings(bar_style="compact"), "Work").startswith("Work \u00b7")
    assert default_short_name("The Acme Company") == "Acme"
    assert default_short_name("The") == "The"
    assert default_short_name("") == ""


def test_levels_follow_usage_even_when_showing_what_is_left():
    state = UsageState(True, "", (UsageWindow("5h", 95.0), UsageWindow("7d", 80.0)))
    parts = bar_parts(state, "Acme", AppSettings(bar_style="full", show_remaining=True))
    assert parts == [("Acme", "ok"), ("5h 5%", "critical"), ("7d 20%", "warn")]
