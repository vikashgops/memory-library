"""Time handling for the memory library.

The engine tracks two clocks for every fact:

* valid time   - when the fact was true in the real world
* recorded time - when the system learned (or stopped knowing) the fact

Both are stored as canonical ISO-8601 UTC strings so they compare correctly
as plain text (``WHERE recorded_at <= ?``) without timezone surprises.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

CANONICAL_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"


def normalize_ts(value: str) -> str:
    """Normalize a user-supplied timestamp to the canonical form.

    Accepts a bare date (``"2026-03-01"``) or any ISO-8601 datetime.
    Naive datetimes are treated as UTC.
    """
    value = value.strip()
    if len(value) == 10:  # date only
        value += "T00:00:00"
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(CANONICAL_FORMAT)


def render(dt: datetime) -> str:
    """Format a datetime in the canonical stored form."""
    return dt.astimezone(timezone.utc).strftime(CANONICAL_FORMAT)


class SystemClock:
    """Wall clock, used in production."""

    def now(self) -> str:
        return render(datetime.now(timezone.utc))


class ManualClock:
    """Deterministic clock for tests and demos.

    Time only moves when ``advance`` is called, so recorded-time queries
    ("what did we know at 10:00?") are reproducible.
    """

    def __init__(self, start: str = "2026-03-01T09:00:00"):
        self._current = datetime.fromisoformat(normalize_ts(start))

    def now(self) -> str:
        return render(self._current)

    def advance(self, **kwargs) -> str:
        """Move the clock forward (kwargs passed to timedelta) and return now."""
        self._current += timedelta(**kwargs)
        return self.now()

    def set(self, timestamp: str) -> str:
        """Jump straight to a time (handy for demos with a fixed timeline)."""
        self._current = datetime.fromisoformat(normalize_ts(timestamp))
        return self.now()
