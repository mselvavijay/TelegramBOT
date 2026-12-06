from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    """Injectable clock interface for deterministic time handling."""

    def now(self) -> datetime:
        """Return the current UTC-aware datetime."""
        ...


class SystemClock:
    """Production clock returning current UTC time."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class FakeClock:
    """Deterministic clock for tests and simulations."""

    def __init__(self, initial: datetime | None = None) -> None:
        self._now = initial or datetime(2026, 1, 5, 9, 0, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: float) -> datetime:
        """Advance the clock by timedelta kwargs (days, hours, minutes, seconds)."""
        self._now = self._now + timedelta(**kwargs)
        return self._now

    def set(self, dt: datetime) -> None:
        """Set the clock to an explicit UTC-aware datetime."""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        self._now = dt
