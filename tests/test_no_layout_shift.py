"""Switching accounts must not move, resize or rebuild anything in the menu."""

from unittest.mock import patch

from claude_switcher import app as appmod
from claude_switcher import core
from claude_switcher.config import AccountInfo, add_account, load_accounts, update_settings

from tests.test_app_end_to_end import card, world  # noqa: F401


def order(config):
    return [account.email for account in load_accounts(config)]


def test_updating_an_account_keeps_its_place(tmp_path):
    config = tmp_path / "accounts.json"
    for name in "abc":
        add_account(AccountInfo(f"{name}@x.com", "team", "", False, "user"), config)
    add_account(AccountInfo("a@x.com", "max", "", True, "user"), config)
    assert order(config) == ["a@x.com", "b@x.com", "c@x.com"]
    assert load_accounts(config)[0].subscription_type == "max"


def test_rows_stay_put_when_claude_code_rewrites_its_profile(world):  # noqa: F811
    """Claude Code updates ~/.claude.json after a switch; that used to send the row to the bottom."""
    app = world.launch()
    before = order(world.config)
    profile = {"emailAddress": "a@x.com", "accountUuid": "uuid-a", "displayName": "New field"}
    app._switch_account("claude", "a@x.com")
    with patch.object(core, "_read_oauth_account", return_value=profile):
        world.now.t += 61
        app._on_refresh_usage(None)
    assert load_accounts(world.config)[0].oauth_account == profile
    assert order(world.config) == before


def test_menu_bar_goes_straight_to_the_new_accounts_numbers(world):  # noqa: F811
    update_settings(world.config, bar_account=True, bar_weekly=True)
    app = world.launch()
    world.web.percent = {"a": 5.0}
    world.now.t += 700
    app._on_refresh_usage(None)
    assert app.title == "Acme Corp \u00b7 5h 34% \u00b7 7d 20%"
    seen = []
    prop = appmod.ClaudeSwitcherApp.title
    recorder = property(prop.fget, lambda self, value: (seen.append(value), prop.fset(self, value)))
    with patch.object(appmod.ClaudeSwitcherApp, "title", recorder):
        app._switch_account("claude", "a@x.com")
    assert set(seen) == {"Acme Corp \u00b7 5h 5% \u00b7 7d 20%"}


def layout(app):
    """Every visible row of the menu with its position's height."""
    items = [item for item in app.menu._menu.itemArray() if not item.isHidden()]
    return [(id(item), item.view().frame().size.height if item.view() else None) for item in items]


def test_switching_with_the_menu_open_changes_nothing_but_the_text(world):  # noqa: F811
    world.web.percent = {"a": 95.0, "c": 1.0}
    app = world.launch()
    app._on_menu_open()
    before = layout(app)
    with patch.object(app, "_rebuild_menu", side_effect=AssertionError("a switch must not rebuild the menu")):
        app._switch_account("claude", "a@x.com")  # near its limit, so a suggestion is due
        assert layout(app) == before
        assert card(app, "a@x.com").active and not card(app, "b@x.com").active
        app._on_menu_close()
        app._on_menu_open()  # it shows from the next opening on
        assert len(layout(app)) == len(before) + 1
        shown = layout(app)
        app._switch_account("claude", "c@x.com")
        assert layout(app) == shown  # and does not vanish under the pointer either
        app._on_menu_close()
        app._on_menu_open()
        assert layout(app) == before


def test_cards_keep_their_height_while_usage_loads_or_fails(world):  # noqa: F811
    with patch.object(appmod.ClaudeSwitcherApp, "_fetch_all_usage"):
        app = world.launch()
    before = layout(app)
    assert card(app, "z@x.com").status.startswith("Loading")
    app._fetch_all_usage()
    assert len(card(app, "z@x.com").bars) == 1  # Codex answers with one window here
    world.web.offline = True
    world.now.t += 700
    app._on_refresh_usage(None)
    assert layout(app) == before


def test_a_logo_arrives_without_a_rebuild(world):  # noqa: F811
    app = world.launch()
    before = layout(app)
    app._fetch_image_in_background("x.com", lambda key: "found")
    assert layout(app) == before
