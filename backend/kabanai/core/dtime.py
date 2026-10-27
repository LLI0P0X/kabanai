"""ISO-8601 UTC TEXT timestamps (docs/03-notes).

One fixed rendering keeps TEXT comparison correct: every stamp carries
microseconds and an explicit +00:00 offset, so lexicographic order equals
chronological order.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"

MINUTES_PER_DAY = 60 * 24  # unit conversion: TTLs stated in days read as minutes


def now() -> datetime:
    return datetime.now(UTC)


def now_text() -> str:
    return to_text(now())


def to_text(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("naive datetime refused: stamps are UTC only")
    return moment.astimezone(UTC).strftime(STAMP_FORMAT)


def from_text(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def plus_minutes(stamp: str, minutes: int) -> str:
    return to_text(from_text(stamp) + timedelta(minutes=minutes))


def plus_days(stamp: str, days: int) -> str:
    return to_text(from_text(stamp) + timedelta(days=days))


def expired(stamp: str) -> bool:
    """True when now has moved past the given stamp."""

    return now_text() > stamp


def older_than(stamp: str, minutes: int) -> bool:
    """True when `stamp` is older than the given window ending now."""

    window_start = to_text(now() - timedelta(minutes=minutes))
    return stamp < window_start
