"""The Settings submenu. Handlers live on the app; this module only lays out the items."""

import rumps

from claude_switcher import menu_views
from claude_switcher.account_display import account_rows
from claude_switcher.config import (
    BAR_STYLE_CUSTOM,
    BAR_STYLE_PARTS,
    REFRESH_MINUTES_CHOICES,
    REFRESH_RANDOM,
    get_short_name,
)
from claude_switcher.menu_bar import default_short_name

BAR_SWITCHES = (("Account name", "bar_account"), ("5-hour usage", "bar_session"), ("Weekly usage", "bar_weekly"))
SWITCHES = (
    ("Auto-start 5h window (Claude)", "auto_start_window"),
    ("Show notifications", "notifications"),
    ("Profile photos (Gravatar)", "profile_photos"),
)


def _item(title: str, callback=None, checked: bool = False, **values) -> rumps.MenuItem:
    """A menu item carrying the values its handler needs (item._setting, item._email, ...)."""
    item = rumps.MenuItem(title, callback=callback)
    item.state = 1 if checked else 0
    for name, value in values.items():
        setattr(item, f"_{name}", value)
    return item


def _submenu(title: str, items) -> rumps.MenuItem:
    menu = rumps.MenuItem(title)
    for item in items:
        menu.add(item)
    return menu


def with_symbol(item: rumps.MenuItem, name: str, description: str) -> rumps.MenuItem:
    image = menu_views.symbol(name, description)
    if image is not None:
        item._menuitem.setImage_(image)
    return item


def _style_title(style: str, sample: str) -> str:
    return f"{style.capitalize()}   {sample}" if sample else style.capitalize()


def refresh_examples(settings_item: rumps.MenuItem, example) -> None:
    """Put the current numbers in the menu bar style examples."""
    for item in settings_item["Menu bar"].values():
        style = getattr(item, "_style", None)
        if style:
            item.title = _style_title(style, example(style))


def _menu_bar_menu(app, settings, accounts, example) -> rumps.MenuItem:
    items = []
    for style in BAR_STYLE_PARTS:
        items.append(_item(_style_title(style, example(style)), app._on_choose_bar_style, settings.bar_style == style, style=style))
    custom = settings.bar_style == BAR_STYLE_CUSTOM
    custom_menu = _submenu("Custom", [
        _item(title, app._on_toggle_bar_part, custom and getattr(settings, name), setting=name)
        for title, name in BAR_SWITCHES
    ])
    custom_menu.state = 1 if custom else 0
    items += [custom_menu, rumps.separator]
    items.append(_item("Account logo instead of app icon", app._on_toggle_setting, settings.bar_logo, setting="bar_logo"))

    # The menu bar only ever shows the active Claude account.
    claude = [account for account in accounts if account.provider == "claude"]
    if claude:
        items.append(_submenu("Short names", [
            _item(
                f"{row.name}: {get_short_name(settings, row.provider, row.email) or default_short_name(row.name)}\u2026",
                app._on_edit_short_name, email=row.email, provider=row.provider, name=row.name,
            )
            for row in account_rows(claude)
        ]))
    return _submenu("Menu bar", items)


def _refresh_menu(app, settings) -> rumps.MenuItem:
    low, high = min(REFRESH_MINUTES_CHOICES), max(REFRESH_MINUTES_CHOICES)
    choices = [(f"{minutes} minutes", minutes) for minutes in REFRESH_MINUTES_CHOICES]
    items = [
        _item(title, app._on_choose_refresh_minutes, settings.refresh_minutes == value, minutes=value)
        for title, value in (*choices, (f"Random ({low}\u2013{high} minutes)", REFRESH_RANDOM))
    ]
    return _submenu("Refresh every", [*items[:-1], rumps.separator, items[-1]])


def _remove_menu(app, accounts) -> rumps.MenuItem:
    # Full email on purpose: removing is destructive, so show exactly which login.
    return _submenu("Remove Account", [
        _item(
            f"{account.email} ({'Claude' if account.provider == 'claude' else 'Codex'})\u2026",
            app._on_remove_account, email=account.email, provider=account.provider,
        )
        for account in accounts
    ])


def build(app, settings, accounts, provider_labels: dict[str, str], example, app_name: str) -> rumps.MenuItem:
    """Everything that is not needed at a glance, so the main menu stays short.

    example(style) gives the menu bar text that style would show right now.
    """
    items = [
        _menu_bar_menu(app, settings, accounts, example),
        _submenu("Usage shown as", [
            _item("Used %", app._on_choose_usage_display, not settings.show_remaining, remaining=False),
            _item("Remaining %", app._on_choose_usage_display, settings.show_remaining, remaining=True),
        ]),
        _refresh_menu(app, settings),
        _submenu("Auto-switch at limit", [
            _item(label, app._on_toggle_auto_switch, settings.auto_switch.get(provider, False), provider=provider)
            for provider, label in provider_labels.items()
        ]),
        *(_item(title, app._on_toggle_setting, getattr(settings, name), setting=name) for title, name in SWITCHES),
    ]
    if accounts:
        items += [rumps.separator, _remove_menu(app, accounts)]
    # The shortcut also works from the main menu, without opening Settings.
    items += [rumps.separator, rumps.MenuItem(f"Quit {app_name}", callback=rumps.quit_application, key="q")]
    return with_symbol(_submenu("Settings", items), "gearshape", "Settings")
