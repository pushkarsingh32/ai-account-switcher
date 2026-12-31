"""Drives the real app object. Only the network, Keychain and clock are fakes, so these
count the requests that would actually leave the app."""

import functools
import io
import json
import random
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from claude_switcher import app as appmod
from claude_switcher import claude_rows, codex_usage, core, logos, usage, warmup
from claude_switcher.config import AccountInfo, add_account, load_settings, remove_account, update_settings

from tests.test_live_account import FakeKeychain, LIVE, blob

FLOOR = claude_rows.MIN_GAP_SECONDS
OWNER = {"live-b": "b", "saved-a": "a", "saved-c": "c", "codex-z": "z"}


class Web:
    """Stands in for urllib.request.urlopen."""

    def __init__(self, clock):
        self.clock = clock
        self.log = []  # (time, account)
        self.limited = {}  # account -> Retry-After header
        self.offline = False
        self.idle = False  # no 5-hour window running
        self.percent = {}  # account -> 5-hour usage, 34 unless set
        self.during_request = None

    def __call__(self, request, timeout=None, context=None):
        assert context is not None, "every request must use the shared TLS context"
        who = OWNER[request.get_header("Authorization").removeprefix("Bearer ")]
        self.log.append((self.clock(), who))
        if self.during_request:
            self.during_request()
        if self.offline:
            raise urllib.error.URLError("offline")
        if who in self.limited:
            raise urllib.error.HTTPError(request.full_url, 429, "limited", {"Retry-After": self.limited[who]}, io.BytesIO())
        if who == "z":
            body = {"rate_limit": {"primary_window": {"used_percent": 12, "limit_window_seconds": 18000}}}
        else:
            body = {
                "five_hour": {"utilization": self.percent.get(who, 34.0), "resets_at": "2099-01-01T00:00:00Z"},
                "seven_day": {"utilization": 20.0, "resets_at": "2099-01-01T00:00:00Z"},
            }
            if self.idle:
                body["five_hour"] = None
        return io.BytesIO(json.dumps(body).encode())

    def count(self, who):
        return sum(1 for _, account in self.log if account == who)

    def smallest_gap(self, who):
        times = [at for at, account in self.log if account == who]
        return min((b - a for a, b in zip(times, times[1:])), default=float("inf"))


class InlineThread:
    def __init__(self, target, args=(), daemon=None):
        self._run = functools.partial(target, *args)

    def start(self):
        self._run()


@pytest.fixture
def world(tmp_path):
    config = tmp_path / "accounts.json"
    for name in "abc":
        add_account(AccountInfo(f"{name}@x.com", "team", "Acme Corp", name == "b", "user",
                                oauth_account={"emailAddress": f"{name}@x.com", "accountUuid": f"uuid-{name}"}), config)
    add_account(AccountInfo("z@x.com", "plus", "", False, "user", provider="codex"), config)
    kc = FakeKeychain({
        LIVE: blob("uuid-b", "live-b"),
        "claude-switcher:a@x.com": blob("uuid-a", "saved-a"),
        "claude-switcher:b@x.com": blob("uuid-b", "live-b"),
        "claude-switcher:c@x.com": blob("uuid-c", "saved-c"),
        "codex-switcher:z@x.com": json.dumps(
            {"tokens": {"access_token": "codex-z", "account_id": "acc", "refresh_token": "r", "id_token": "i"}}),
    })
    now = SimpleNamespace(t=1_800_000_000.0)
    clock = lambda: now.t  # noqa: E731
    web = Web(clock)
    apps = []

    def launch():
        app = appmod.ClaudeSwitcherApp()
        apps.append(app)
        return app

    patches = [patch.object(m, "keychain", kc) for m in (core, usage, codex_usage, appmod)]
    patches += [
        patch.object(core, "_read_oauth_account", return_value=None),
        patch.object(core, "_write_oauth_account"),
        patch.object(core, "get_auth_status", return_value=None),  # never run the real claude CLI
        patch("urllib.request.urlopen", web),
        patch.object(appmod, "DEFAULT_CONFIG_PATH", config),
        patch.object(appmod, "time", SimpleNamespace(time=clock)),
        patch.object(appmod, "threading", SimpleNamespace(Thread=InlineThread)),
        patch.object(appmod, "_on_main_thread", lambda fn: fn()),
        patch.object(appmod.rumps, "notification"),
        patch.object(appmod.rumps, "alert"),
        patch.object(claude_rows, "LAST_USAGE_PATH", tmp_path / "last_usage.json"),
        patch.object(claude_rows, "UsagePoller", functools.partial(claude_rows.UsagePoller, clock=clock)),
        patch.object(logos, "CACHE_DIR", tmp_path / "logos"),
        patch.object(logos, "_get", return_value=None),
        patch.object(warmup, "send_hello", side_effect=AssertionError("no hello unless enabled")),
    ]
    for p in patches:
        p.start()
    try:
        yield SimpleNamespace(launch=launch, web=web, now=now, config=config, kc=kc)
    finally:
        for app in apps:
            app._auto_switch_timer.stop()
        for p in reversed(patches):
            p.stop()


def card(app, email):
    """The card currently drawn for an account."""
    return next(r.view._card for r in app._card_rows if r.account.email == email)


def press(item):
    item.callback(item)


def spam(app):
    for _ in range(10):
        app._on_refresh_usage(None)
        app._on_menu_open()
        app._on_tick(None)


def test_launch_asks_each_account_once(world):
    app = world.launch()
    assert sorted(who for _, who in world.web.log) == ["a", "b", "c", "z"]
    assert app.title == "34%"


def test_clicking_everything_asks_each_account_at_most_once_a_minute(world):
    app = world.launch()
    world.now.t += FLOOR - 1
    spam(app)
    assert {w: world.web.count(w) for w in "abcz"} == dict.fromkeys("abcz", 1)
    assert card(app, "b@x.com").bars[0].value == "34%"  # numbers stay on screen
    world.now.t += 1
    spam(app)
    assert {w: world.web.count(w) for w in "abcz"} == dict.fromkeys("abcz", 2)


def test_rate_limit_blocks_only_that_account_even_across_relaunches(world):
    world.launch()
    world.web.limited["b"] = "3537"
    world.now.t += 61
    app = world.launch()
    assert app.title == "~34%"
    asked = world.web.count("b")
    for _ in range(5):
        world.now.t += 600
        app = world.launch()
        spam(app)
        assert app.title == "~34%"
    assert world.web.count("b") == asked  # 3000 s in: still waiting
    assert world.web.count("a") > 5  # the others carry on
    world.web.limited.clear()
    world.now.t += 600
    app = world.launch()
    assert world.web.count("b") == asked + 1 and app.title == "34%"


@pytest.mark.parametrize("header", ["", "soon", "-5", "0", "Wed, 21 Oct 2026 07:28:00 GMT"])
def test_odd_retry_after_still_backs_off(world, header):
    world.web.limited["b"] = header
    app = world.launch()
    assert app.title == "--%"
    world.now.t += 300
    spam(app)
    assert world.web.count("b") == 1


def test_offline_keeps_numbers_and_recovers(world):
    app = world.launch()
    world.web.offline = True
    world.now.t += 61
    app._on_refresh_usage(None)
    assert app.title == "~34%"
    world.web.offline = False
    world.now.t += 61
    app._on_refresh_usage(None)
    assert app.title == "34%"


def test_refresh_during_a_refresh_is_ignored(world):
    app = world.launch()
    world.now.t += 61
    world.web.during_request = lambda: app._on_refresh_usage(None)
    app._on_refresh_usage(None)
    assert world.web.count("b") == 2


def test_switching_back_and_forth_does_not_ask_again(world):
    app = world.launch()
    for email in ("a@x.com", "b@x.com", "a@x.com"):
        world.now.t += 5
        core.switch_account(email, world.config)
        app._claude_poller.poll_now()
        app._fetch_all_usage()
    assert {w: world.web.count(w) for w in "abc"} == dict.fromkeys("abc", 1)
    assert core.get_active_account(world.config).email == "a@x.com"
    assert app.title == "34%"


def test_a_random_day_never_breaks_the_floor(world):
    rng = random.Random(1)
    update_settings(world.config, refresh_minutes="random")
    app = world.launch()
    for _ in range(1500):
        world.now.t += rng.choice((1, 5, 20, 30, 30, 30))
        app._on_tick(None)
        action = rng.random()
        if action < 0.2:
            app._on_refresh_usage(None)
        elif action < 0.4:
            app._on_menu_open()
        elif action < 0.42:
            app = world.launch()
    for who in "abc":  # Codex timing is not saved, so a relaunch may ask it again
        assert world.web.smallest_gap(who) >= FLOOR, who
        assert world.web.count(who) > 50  # it does keep refreshing


def test_idle_app_keeps_the_chosen_interval(world):
    app = world.launch()
    for _ in range(120):  # one hour of ticks
        world.now.t += appmod.TICK_SECONDS
        app._on_tick(None)
    assert world.web.count("b") == 13  # launch + every 5 minutes
    assert world.web.count("a") == 7  # launch + every 10 minutes


def bar_menu(app):
    return app.menu["Settings"]["Menu bar"]


def test_menu_bar_choices_from_the_real_menu_survive_relaunch(world):
    app = world.launch()
    for title in ("Account name", "Weekly usage"):
        press(bar_menu(app)["Custom"][title])
    assert app.title == "Acme Corp \u00b7 5h 34% \u00b7 7d 20%"
    world.now.t += 61
    assert world.launch().title == app.title
    for title in ("Account name", "Weekly usage", "5-hour usage"):
        press(bar_menu(app)["Custom"][title])
    assert app.title in ("", None)
    assert load_settings(world.config).bar_session is False


def style_item(app, style):
    return next(item for item in bar_menu(app).values() if getattr(item, "_style", None) == style)


def test_menu_bar_styles_match_their_examples(world):
    app = world.launch()
    app._on_menu_open()  # fills in the examples
    for style, title in (("minimal", "34%"), ("compact", "Acme \u00b7 5h 34% \u00b7 7d 20%"),
                         ("full", "Acme Corp \u00b7 5h 34% \u00b7 7d 20%")):
        assert style_item(app, style).title.endswith(f"   {title}")
        press(style_item(app, style))
        assert app.title == title
        assert style_item(app, style).state == 1
    press(bar_menu(app)["Custom"]["Weekly usage"])  # a click from a ready-made style means "show this"
    assert app.title == "5h 34% \u00b7 7d 20%"


def test_remaining_percent_everywhere(world):
    app = world.launch()
    press(app.menu["Settings"]["Usage shown as"]["Remaining %"])
    assert app.title == "66%"
    assert [bar.value for bar in card(app, "b@x.com").bars] == ["66% left", "80% left"]


def test_short_name_edit_cancel_and_reset(world):
    update_settings(world.config, bar_style="compact")
    app = world.launch()
    for clicked, text, expected in ((1, "  My\nwork ", "My work"), (0, "Ignored", "My work"), (1, "  ", "Acme")):
        item = next(i for i in bar_menu(app)["Short names"].values() if i._email == "b@x.com")
        with patch.object(appmod.rumps, "Window") as window, patch.object(appmod.menu_views, "bring_to_front"):
            window.return_value.run.return_value = SimpleNamespace(clicked=clicked, text=text)
            press(item)
        assert app.title.split(" \u00b7 ")[0] == expected


def test_main_menu_only_has_accounts_add_and_settings(world):
    app = world.launch()
    titles = [i.title() for i in app.menu._menu.itemArray() if not i.isSeparatorItem() and not i.isHidden() and not i.view()]
    assert titles == ["Add Account", "Settings"]
    assert app.menu["Settings"][f"Quit {appmod.APP_NAME}"]._menuitem.keyEquivalent() == "q"


def test_remove_asks_first_with_the_full_email(world):
    app = world.launch()
    with patch.object(appmod.menu_views, "bring_to_front"):
        for answer, still_there in ((0, True), (1, False)):
            appmod.rumps.alert.return_value = answer
            press(next(i for i in app.menu["Settings"]["Remove Account"].values() if i._email == "c@x.com"))
            assert "c@x.com" in appmod.rumps.alert.call_args.kwargs["title"]
            assert ("claude:c@x.com" in app.menu) is still_there
            assert ("claude-switcher:c@x.com" in world.kc.entries) is still_there


def test_near_limit_suggestion_switches_to_the_account_with_most_room(world):
    world.web.percent = {"b": 88.0, "a": 60.0, "c": 12.0}
    app = world.launch()
    item, view = app._suggestion_items["claude"]
    assert not item._menuitem.isHidden()
    assert "20% used" in view._texts[1]  # c: 5h 12%, 7d 20%
    press(item)
    assert core.get_active_account(world.config).email == "c@x.com"
    app._on_menu_open()
    assert app._suggestion_items["claude"][0]._menuitem.isHidden()


def test_problem_states_reach_the_cards(world):
    app = world.launch()
    world.web.limited["b"] = "2040"
    world.now.t += 61
    app._on_refresh_usage(None)
    limited = card(app, "b@x.com")
    assert limited.status == "Rate limited, retry in 34m \u00b7 updated 1m ago"
    assert limited.bars[0].value == "~34%"
    world.now.t += 600
    app._on_menu_open()
    assert card(app, "b@x.com").status == "Rate limited, retry in 24m \u00b7 updated 11m ago"
    del world.kc.entries["claude-switcher:c@x.com"]
    app = world.launch()
    missing = card(app, "c@x.com")
    assert not missing.enabled and missing.shortcut == ""
    assert app.menu["claude:c@x.com"].callback is None


def test_removed_account_and_empty_config(world):
    app = world.launch()
    remove_account("c@x.com", world.config)
    world.now.t += 700
    app._on_refresh_usage(None)
    assert world.web.count("c") == 1
    for email in ("a@x.com", "b@x.com"):
        remove_account(email, world.config)
    remove_account("z@x.com", world.config, provider="codex")
    world.kc.entries.clear()
    app = world.launch()
    assert app.title in ("", None)


def test_auto_start_hello_does_not_add_a_second_usage_request(world):
    update_settings(world.config, auto_start_window=True)
    world.web.idle = True
    with patch.object(warmup, "start_window", return_value=True) as hello:
        app = world.launch()
        assert hello.call_count == 3  # one per Claude account
        spam(app)
        assert hello.call_count == 3
    assert {w: world.web.count(w) for w in "abc"} == dict.fromkeys("abc", 1)
    world.web.idle = False
    world.now.t += 61
    app._on_refresh_usage(None)
    assert app.title == "34%"  # the new window shows on the next refresh
