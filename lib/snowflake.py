#!/usr/bin/env python3
"""X snowflake ID math. Pure functions, no I/O.

A snowflake encodes its creation time in the high bits, so ID comparison IS time
comparison. That gives the capture stage two things for free:

  * an exact "already captured" test — `status_id <= high_water_mark` — with no
    set of every ID ever seen, and
  * a numeric window boundary, so the 10h cutoff and the dedupe check are the
    same kind of comparison and neither has to trust `posted_at` parsing.

    >>> to_dt(2095618811689128021).isoformat()
    '2026-09-03T21:03:54...'
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

# Twitter's snowflake epoch: 2010-11-04T01:42:54.657Z
EPOCH_MS = 1_288_834_974_657
_SHIFT = 22


def to_ms(status_id: int | str) -> int:
    return (int(status_id) >> _SHIFT) + EPOCH_MS


def to_dt(status_id: int | str) -> datetime:
    return datetime.fromtimestamp(to_ms(status_id) / 1000, tz=timezone.utc)


def floor_id_for(dt: datetime) -> int:
    """Smallest plausible ID at `dt` — the numeric form of a time cutoff."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, (int(dt.timestamp() * 1000) - EPOCH_MS) << _SHIFT)


def is_snowflake(status_id: str | int | None) -> bool:
    """Guard against a scraped string that is not an ID at all."""
    s = str(status_id or "")
    if not s.isdigit() or not (15 <= len(s) <= 20):
        return False
    try:
        dt = to_dt(s)
    except (ValueError, OverflowError, OSError):
        return False
    now = datetime.now(timezone.utc)
    return datetime(2010, 11, 4, tzinfo=timezone.utc) <= dt <= now + timedelta(days=1)
