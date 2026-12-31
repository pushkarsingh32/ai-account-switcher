"""Cases an adversarial review of the card menu found."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from AppKit import NSEvent

from claude_switcher import app as appmod
from claude_switcher import core, menu_views
from claude_switcher.config import AccountInfo, add_account, get_active_account, load_accounts, remove_account

from tests.test_app_end_to_end import card, press, world  # noqa: F401
from tests.test_live_account import LIVE, blob


@pytest.fixture(autouse=True)
def no_real_dialogs():
    with patch.object(appmod.menu_views, "bring_to_front"):
        yield


def remove_item(app, email):
    return next(item for item in app.menu["Settings"]["Remove Account"].values() if item._email == email)


def test_account_that_became_active_while_asking_is_not_removed(world):  # noqa: F811
    app = world.launch()

    def switch_then_confirm(**_):
        core.switch_account("c@x.com", world.config)  # auto-switch finishing on its own thread
        return 1

    appmod.rumps.alert.side_effect = switch_then_confirm
    press(remove_item(app, "c@x.com"))
    assert "c@x.com" in [account.email for account in load_accounts(world.config)]
    assert "claude-switcher:c@x.com" in world.kc.entries


def test_logged_out_shows_no_usage_in_the_menu_bar(world):  # noqa: F811
    app = world.launch()
    world.kc.entries.pop(LIVE)
    world.now.t += 700
    app._on_refresh_usage(None)
    assert app.title in ("", None)


def test_restored_login_is_shown_as_working(world):  # noqa: F811
    world.kc.entries.pop("claude-switcher:b@x.com")
    app = world.launch()  # the first refresh saves the live login again
    assert card(app, "b@x.com").enabled


def test_no_suggestion_from_a_window_that_has_reset(world):  # noqa: F811
    world.web.percent = {"b": 95.0}
    app = world.launch()
    assert app._suggestions["claude"]
    key = ("claude", "b@x.com")
    raw, read_at = app._claude_poller._last_good["b@x.com"]
    raw["five_hour"]["resets_at"] = "2027-01-15T09:00:00Z"  # an hour after the test clock starts
    world.web.offline = True
    world.now.t += 7200
    app._on_refresh_usage(None)
    app._on_menu_open()
    assert app._usage_state_cache[key].windows[0].percent == 95
    assert app._suggestions["claude"] is None
    assert app._suggestion_items["claude"][0]._menuitem.isHidden()
    assert app.title == "--%"


def test_same_local_part_at_two_providers(world):  # noqa: F811
    for domain in ("gmail.com", "outlook.com"):
        add_account(AccountInfo(f"sam@{domain}", "max", "", False, "user"), world.config)
    app = world.launch()
    assert len(app.menu["Settings"]["Menu bar"]["Short names"].values()) == 5
    assert card(app, "sam@gmail.com").name == "Personal \u00b7 sam@gmail.com"


def test_long_email_does_not_widen_the_menu(world):  # noqa: F811
    app = world.launch()
    width = app.menu._menu.size().width
    add_account(AccountInfo(f"{'long.name.' * 6}@acme.com", "team", "Acme", False, "user"), world.config)
    app._rebuild_menu()
    assert app.menu._menu.size().width == width


def test_releasing_the_mouse_elsewhere_does_not_switch(world):  # noqa: F811
    app = world.launch()
    view = next(row.view for row in app._card_rows if row.account.email == "a@x.com")
    event = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        2, (5000, 5000), 0, 0, 0, None, 0, 1, 0)
    view.mouseUp_(event)
    assert get_active_account(world.config).email == "b@x.com"


def test_wrong_login_message_goes_away_after_adding_again(world):  # noqa: F811
    world.kc.entries["claude-switcher:c@x.com"] = blob("uuid-a", "saved-a")
    app = world.launch()
    assert card(app, "c@x.com").status.startswith("Wrong saved login")
    appmod.rumps.alert.return_value = 1
    press(remove_item(app, "c@x.com"))
    world.kc.entries["claude-switcher:c@x.com"] = blob("uuid-c", "saved-c")
    add_account(AccountInfo("c@x.com", "team", "Acme Corp", False, "user",
                            oauth_account={"emailAddress": "c@x.com", "accountUuid": "uuid-c"}), world.config)
    world.now.t += 61
    app._rebuild_menu()
    app._on_refresh_usage(None)
    assert card(app, "c@x.com").bars[0].value == "34%"


@pytest.mark.parametrize("providers_left", [(), ("codex",)])
def test_few_or_no_accounts(world, providers_left):  # noqa: F811
    for account in load_accounts(world.config):
        if account.provider not in providers_left:
            remove_account(account.email, world.config, provider=account.provider)
    world.kc.entries.pop(LIVE)
    app = world.launch()
    app._on_menu_open()
    assert len(app._card_rows) == len(providers_left)
    assert app.title in ("", None)


@pytest.mark.parametrize("settings", [
    None, [], {"bar_style": ["x"], "short_names": {"claude:b@x.com": 3}, "refresh_minutes": {}},
    {"bar_style": {}, "short_names": [1], "auto_switch": 3, "show_remaining": "no"},
])
def test_damaged_settings_still_open(world, settings):  # noqa: F811
    data = json.loads(world.config.read_text())
    data["settings"] = settings
    data["accounts"][0].update(subscription_type=None, org_name=None)
    world.config.write_text(json.dumps(data))
    app = world.launch()
    app._on_menu_open()
    assert len(app._card_rows) == 4


def test_menu_bar_item_keeps_its_width_between_accounts():
    class Button:
        def setAttributedTitle_(self, title):
            self.title = title

    texts = ["Acme \u00b7 5h 50% \u00b7 7d 50%", "Personal \u00b7 5h 50% \u00b7 7d 50%"]
    widths = set()
    for name, session, level in (("Acme", "5h 7%", "ok"), ("Personal", "5h 34%", "ok"), ("Acme", "5h 92%", "critical")):
        button = Button()
        menu_views.style_status_item(
            SimpleNamespace(button=lambda b=button: b), [(name, "ok"), (session, level), ("7d 20%", "ok")], " \u00b7 ", texts)
        widths.add(round(button.title.size().width, 1))
    assert len(widths) == 1
