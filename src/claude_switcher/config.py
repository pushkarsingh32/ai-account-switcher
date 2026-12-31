"""Account list persistence in ~/.config/claude-switcher/accounts.json."""

import json
import random
from dataclasses import dataclass, asdict, field
from pathlib import Path

from claude_switcher.jsonfile import write_private_json

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "claude-switcher" / "accounts.json"
CONFIG_VERSION = 2
DEFAULT_PROVIDERS = ("claude", "codex")
# Background refresh of the active account. Below 2 minutes Anthropic's usage
# endpoint starts answering 429 (seen 2026-12-23), so 2 is the floor.
REFRESH_MINUTES_CHOICES = (2, 3, 4, 5)
DEFAULT_REFRESH_MINUTES = 5
# Wait a different random time, within the range above, before each refresh.
REFRESH_RANDOM = "random"
# Ready-made menu bar styles and the parts each one shows (menu_bar.py turns them into text).
BAR_STYLE_PARTS = {
    "minimal": ("highest",),
    "compact": ("short_name", "5h", "7d"),
    "full": ("name", "5h", "7d"),
}
BAR_STYLE_CUSTOM = "custom"
BAR_STYLES = (*BAR_STYLE_PARTS, BAR_STYLE_CUSTOM)
BAR_NAME_MAX = 14


@dataclass
class AccountInfo:
    email: str
    subscription_type: str
    org_name: str
    active: bool
    keychain_account: str
    oauth_account: dict | None = None
    provider: str = "claude"


@dataclass
class AppSettings:
    auto_switch: dict[str, bool] = field(
        default_factory=lambda: {provider: False for provider in DEFAULT_PROVIDERS}
    )
    auto_switch_threshold: float = 100.0
    # Send a 1-token message when an account's 5-hour window is idle, so it starts now.
    auto_start_window: bool = False
    # Routine notifications (switched, added, removed). Problem alerts always show.
    notifications: bool = True
    refresh_minutes: int | str = DEFAULT_REFRESH_MINUTES  # a REFRESH_MINUTES_CHOICES value or REFRESH_RANDOM
    # What the menu bar shows next to the icon for the active Claude account.
    bar_account: bool = False
    bar_session: bool = True
    bar_weekly: bool = False
    # One of BAR_STYLES; "custom" follows the three switches above.
    bar_style: str = BAR_STYLE_CUSTOM
    bar_logo: bool = False  # the active account's logo instead of the app icon
    show_remaining: bool = False  # percent left instead of percent used
    short_names: dict[str, str] = field(default_factory=dict)  # "provider:email" -> menu bar name
    # Personal accounts: look up a Gravatar photo (sends a SHA-256 hash of the email).
    profile_photos: bool = False


def _default_settings_dict() -> dict:
    return asdict(AppSettings())


def _read_config_data(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    """Read raw config JSON. Returns a valid empty config shape on failure."""
    if not path.exists():
        return {"version": CONFIG_VERSION, "settings": _default_settings_dict(), "accounts": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"version": CONFIG_VERSION, "settings": _default_settings_dict(), "accounts": []}
    if not isinstance(data, dict):
        return {"version": CONFIG_VERSION, "settings": _default_settings_dict(), "accounts": []}
    return data


def _write_config_data(data: dict, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Write raw config JSON with private file permissions."""
    data.setdefault("version", CONFIG_VERSION)
    data.setdefault("settings", _default_settings_dict())
    data.setdefault("accounts", [])
    write_private_json(path, data, indent=2)


def _settings_from_dict(data: dict | None) -> AppSettings:
    defaults = AppSettings()
    if not isinstance(data, dict):
        return defaults

    auto_switch = dict(defaults.auto_switch)
    raw_auto_switch = data.get("auto_switch")
    if isinstance(raw_auto_switch, dict):
        for provider, enabled in raw_auto_switch.items():
            if isinstance(provider, str):
                auto_switch[provider] = bool(enabled)

    threshold = defaults.auto_switch_threshold
    try:
        threshold = float(data.get("auto_switch_threshold", threshold))
    except (TypeError, ValueError):
        threshold = defaults.auto_switch_threshold

    return AppSettings(
        auto_switch=auto_switch,
        auto_switch_threshold=threshold,
        auto_start_window=bool(data.get("auto_start_window", defaults.auto_start_window)),
        notifications=bool(data.get("notifications", defaults.notifications)),
        refresh_minutes=_valid_refresh_minutes(data.get("refresh_minutes")) or DEFAULT_REFRESH_MINUTES,
        bar_account=bool(data.get("bar_account", defaults.bar_account)),
        bar_session=bool(data.get("bar_session", defaults.bar_session)),
        bar_weekly=bool(data.get("bar_weekly", defaults.bar_weekly)),
        profile_photos=bool(data.get("profile_photos", defaults.profile_photos)),
        bar_style=data.get("bar_style") if data.get("bar_style") in BAR_STYLES else BAR_STYLE_CUSTOM,
        bar_logo=bool(data.get("bar_logo", defaults.bar_logo)),
        show_remaining=bool(data.get("show_remaining", defaults.show_remaining)),
        short_names=_valid_short_names(data.get("short_names")),
    )


def clean_short_name(name) -> str:
    """One line, trimmed, at most BAR_NAME_MAX characters; '' if there is nothing left."""
    return " ".join(str(name).split())[:BAR_NAME_MAX].rstrip()


def _valid_short_names(value) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    cleaned = {key: clean_short_name(name) for key, name in value.items() if isinstance(name, str)}
    return {key: name for key, name in cleaned.items() if name}


def _valid_refresh_minutes(value) -> int | str | None:
    if value == REFRESH_RANDOM:
        return REFRESH_RANDOM
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None
    return minutes if minutes in REFRESH_MINUTES_CHOICES else None


def load_accounts(path: Path = DEFAULT_CONFIG_PATH) -> list[AccountInfo]:
    """Load accounts from JSON file. Returns empty list if file doesn't exist."""
    data = _read_config_data(path)
    accounts = data.get("accounts", [])
    if not isinstance(accounts, list):
        return []

    loaded = []
    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        fields = {k: v for k, v in acc.items() if k in AccountInfo.__dataclass_fields__}
        try:
            loaded.append(AccountInfo(**fields))
        except TypeError:
            continue
    return loaded


def save_accounts(accounts: list[AccountInfo], path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Save accounts to JSON file, preserving app settings."""
    data = _read_config_data(path)
    data["version"] = CONFIG_VERSION
    data["settings"] = asdict(_settings_from_dict(data.get("settings")))
    data["accounts"] = [asdict(acc) for acc in accounts]
    _write_config_data(data, path)


def add_account(account: AccountInfo, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Add an account, or update it in place: its position is its row in the menu."""
    accounts = load_accounts(path)
    known = [(a.email, a.provider) for a in accounts]
    key = (account.email, account.provider)
    if key in known:
        accounts[known.index(key)] = account
    else:
        accounts.append(account)
    save_accounts(accounts, path)


def remove_account(email: str, path: Path = DEFAULT_CONFIG_PATH, provider: str = "claude") -> None:
    """Remove an account by email and provider."""
    accounts = load_accounts(path)
    accounts = [a for a in accounts if not (a.email == email and a.provider == provider)]
    save_accounts(accounts, path)
    if get_short_name(load_settings(path), provider, email):
        set_short_name(provider, email, "", path)


def get_active_account(
    path: Path = DEFAULT_CONFIG_PATH, provider: str = "claude"
) -> AccountInfo | None:
    """Return the active account for a provider, or None."""
    for acc in load_accounts(path):
        if acc.active and acc.provider == provider:
            return acc
    return None


def set_active_account(
    email: str, path: Path = DEFAULT_CONFIG_PATH, provider: str = "claude"
) -> None:
    """Set an account active within a provider, deactivating only that provider."""
    accounts = load_accounts(path)
    for acc in accounts:
        if acc.provider == provider:
            acc.active = (acc.email == email)
    save_accounts(accounts, path)


def load_settings(path: Path = DEFAULT_CONFIG_PATH) -> AppSettings:
    """Load persisted app settings with defaults for missing fields."""
    data = _read_config_data(path)
    return _settings_from_dict(data.get("settings"))


def save_settings(settings: AppSettings, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Persist app settings without modifying accounts."""
    data = _read_config_data(path)
    data["version"] = CONFIG_VERSION
    data["settings"] = asdict(settings)
    data["accounts"] = data.get("accounts", [])
    _write_config_data(data, path)


# Changed through set_auto_switch_enabled / set_short_name, not update_settings.
_OWN_SETTER = ("auto_switch", "auto_switch_threshold", "short_names")


def update_settings(path: Path = DEFAULT_CONFIG_PATH, **changes) -> AppSettings:
    """Change settings by name (e.g. notifications=False, refresh_minutes=3) and save them."""
    settings = load_settings(path)
    for name, value in changes.items():
        if name not in AppSettings.__dataclass_fields__ or name in _OWN_SETTER:
            raise ValueError(f"Unknown setting: {name}")
        if name == "refresh_minutes":
            minutes = _valid_refresh_minutes(value)
            if minutes is None:
                raise ValueError(f"refresh_minutes must be one of {REFRESH_MINUTES_CHOICES} or {REFRESH_RANDOM!r}")
            settings.refresh_minutes = minutes
        elif name == "bar_style":
            if value not in BAR_STYLES:
                raise ValueError(f"bar_style must be one of {BAR_STYLES}")
            settings.bar_style = value
        else:
            setattr(settings, name, bool(value))
    save_settings(settings, path)
    return settings


def is_auto_switch_enabled(provider: str, path: Path = DEFAULT_CONFIG_PATH) -> bool:
    """Return whether auto-switch is enabled for a provider."""
    settings = load_settings(path)
    return bool(settings.auto_switch.get(provider, False))


def set_auto_switch_enabled(
    provider: str, enabled: bool, path: Path = DEFAULT_CONFIG_PATH
) -> None:
    """Enable or disable auto-switch for one provider."""
    settings = load_settings(path)
    settings.auto_switch[provider] = bool(enabled)
    save_settings(settings, path)


def _short_name_key(provider: str, email: str) -> str:
    return f"{provider}:{email}"


def get_short_name(settings: AppSettings, provider: str, email: str) -> str | None:
    """The menu bar name chosen by the user, or None."""
    return settings.short_names.get(_short_name_key(provider, email))


def set_short_name(provider: str, email: str, name: str, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Choose an account's menu bar name; an empty name goes back to the automatic one."""
    settings = load_settings(path)
    key, name = _short_name_key(provider, email), clean_short_name(name)
    if name:
        settings.short_names[key] = name
    else:
        settings.short_names.pop(key, None)
    save_settings(settings, path)


def next_refresh_delay(setting, rng: random.Random | None = None) -> float:
    """Seconds until the next background refresh for a refresh_minutes setting."""
    if setting == REFRESH_RANDOM:
        low, high = min(REFRESH_MINUTES_CHOICES) * 60, max(REFRESH_MINUTES_CHOICES) * 60
        return (rng or random).uniform(low, high)
    minutes = _valid_refresh_minutes(setting)
    return (minutes if isinstance(minutes, int) else DEFAULT_REFRESH_MINUTES) * 60
