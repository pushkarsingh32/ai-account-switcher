"""Text next to the menu bar icon for the live Claude account."""

from claude_switcher.account_card import NO_NUMBER, shown_percent, usage_level
from claude_switcher.config import BAR_NAME_MAX, BAR_STYLE_PARTS, AppSettings
from claude_switcher.usage_state import UsageState, UsageWindow

SEPARATOR = " \u00b7 "
_FILLER_WORDS = {"the", "a", "an"}


def default_short_name(name: str) -> str:
    """First meaningful word: 'Acme Robotics Inc' -> 'Acme'."""
    words = name.split()
    return next((word for word in words if word.lower() not in _FILLER_WORDS), name)


def _fit(name: str) -> str:
    return name if len(name) <= BAR_NAME_MAX else name[: BAR_NAME_MAX - 1].rstrip() + "\u2026"


def _parts_for(settings: AppSettings) -> tuple[str, ...]:
    if settings.bar_style in BAR_STYLE_PARTS:
        return BAR_STYLE_PARTS[settings.bar_style]
    chosen = (("name", settings.bar_account), ("5h", settings.bar_session), ("7d", settings.bar_weekly))
    return tuple(part for part, on in chosen if on)


def bar_parts(
    state: UsageState | None,
    name: str | None = None,
    settings: AppSettings | None = None,
    short_name: str | None = None,
) -> list[tuple[str, str]]:
    """(text, usage level) pieces. '~49%' marks last known numbers (rate limited or
    offline) and '--%' a number not read yet, so the icon never looks broken."""
    if state is None:
        return []
    settings = settings or AppSettings()
    windows = {window.label: window.percent for window in state.windows}
    if windows:
        windows["highest"] = max(windows.values())
    wanted = _parts_for(settings)

    pieces = []
    for part in wanted:
        if part in ("name", "short_name"):
            text = name if part == "name" else (short_name or default_short_name(name or ""))
            if text:
                pieces.append((_fit(text), "ok"))
            continue
        percent = windows.get(part)
        text = NO_NUMBER if percent is None else shown_percent(percent, settings.show_remaining, state.stale)
        # A lone 5-hour number needs no label; everything else does.
        if part == "7d" or (part == "5h" and "7d" in wanted):
            text = f"{part} {text}"
        pieces.append((text, "ok" if percent is None else usage_level(percent)))
    return pieces


def usual_width_example(name: str, settings: AppSettings, short_name: str | None) -> str:
    """This account's text with two-digit numbers: the width to reserve for it."""
    state = UsageState(True, "", (UsageWindow("5h", 50.0), UsageWindow("7d", 50.0)))
    return bar_title(state, name, settings, short_name)


def bar_title(*args, **kwargs) -> str:
    return SEPARATOR.join(text for text, _ in bar_parts(*args, **kwargs))
