"""Provider-independent usage state helpers."""

from dataclasses import dataclass, replace


def format_countdown(seconds: float) -> str:
    """'2d 21h', '4h 38m', '12m', or 'now' once the time has passed."""
    seconds = int(seconds)
    if seconds <= 0:
        return "now"
    days, hours, minutes = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


@dataclass(frozen=True)
class UsageWindow:
    label: str
    percent: float
    resets_in: str | None = None
    resets_at: float | None = None  # Unix time, so a card can count down between refreshes

    def ended(self, now: float) -> bool:
        """The window reset after this number was read, so the number no longer applies."""
        return self.resets_at is not None and self.resets_at <= now


@dataclass(frozen=True)
class UsageState:
    available: bool
    display: str
    windows: tuple[UsageWindow, ...] = ()
    stale: bool = False  # last known numbers, shown while fresh ones cannot be read
    read_at: float | None = None  # when the numbers were read
    note: str = ""  # short reason why the numbers are stale or missing

    def at(self, now: float) -> "UsageState":
        """Without the windows that have reset since they were read."""
        return replace(self, windows=tuple(window for window in self.windows if not window.ended(now)))

    @property
    def max_percent(self) -> float | None:
        """Return the highest known utilization percentage."""
        return max((window.percent for window in self.windows), default=None)

    def is_exhausted(self, threshold: float = 100.0) -> bool:
        """Return whether any known usage window has reached the threshold."""
        max_percent = self.max_percent
        return max_percent is not None and max_percent >= threshold
