from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo


def _parse_dt(value: datetime | str) -> datetime:
    """Parse datetime/ISO string. Naive datetimes are treated as UTC.

    This matches the project convention (see app/sla.py, app/response_time.py).
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    else:
        raise TypeError(f"unsupported datetime type: {type(value)!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _localize_day(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    """Create an aware datetime in tz for the given local day/hour/minute."""
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)


def _is_business_day(day: date, weekdays: tuple[int, ...], skip_days: set[date]) -> bool:
    return day.weekday() in weekdays and day not in skip_days


def next_business_slot(
    after: datetime | str,
    duration_minutes: int,
    tz_name: str,
    start_hour: int = 8,
    end_hour: int = 18,
    weekdays: tuple[int, ...] = (0, 1, 2, 3, 4),
    skip_days: set[date] | None = None,
) -> datetime:
    """Return earliest business slot starting at or after `after`.

    The slot must fit ENTIRELY within business hours [start_hour, end_hour) on a
    business day (weekday in weekdays and not in skip_days).

    - Aware in, aware out (returned in tz_name).
    - Naive `after` is treated as UTC (documented project convention).
    - Uses zoneinfo; never fixed offsets.
    """
    if duration_minutes < 0:
        raise ValueError("duration_minutes must be non-negative")
    if start_hour < 0 or end_hour > 24 or start_hour >= end_hour:
        raise ValueError("invalid business hours")
    skip = set(skip_days or ())
    tz = ZoneInfo(tz_name)
    after_dt = _parse_dt(after).astimezone(tz)

    # Start searching from the local day of `after`.
    day = after_dt.date()
    # Safety bound to avoid infinite loops on impossible configs.
    for _ in range(3660):  # ~10 years
        if not _is_business_day(day, weekdays, skip):
            day = day + timedelta(days=1)
            continue

        window_start = _localize_day(day, start_hour, 0, tz)
        window_end = _localize_day(day, end_hour, 0, tz)

        # Candidate is max(after_dt, window_start) but only if on same day/context.
        if after_dt > window_end:
            day = day + timedelta(days=1)
            continue

        candidate = after_dt if after_dt > window_start else window_start
        # If candidate is before window_start (e.g., after_dt on prev day), clamp.
        if candidate < window_start:
            candidate = window_start
        # If after_dt is on a later day than this window, skip forward.
        if candidate.date() != day:
            # after_dt is after this day; move to after_dt's day (handled by loop)
            day = after_dt.date()
            continue

        # Must start within window.
        if candidate < window_start or candidate >= window_end:
            # after_dt is past window_end on this day
            if candidate >= window_end:
                day = day + timedelta(days=1)
                continue
            candidate = window_start

        slot_end = candidate + timedelta(minutes=duration_minutes)
        # Compare in absolute time; window_end is aware in same tz.
        if slot_end <= window_end:
            return candidate

        # Doesn't fit today; try next day.
        day = day + timedelta(days=1)

    raise ValueError("no business slot found within search bound")


def schedule_tasks(
    tasks: list[dict[str, Any]] | None,
    tz_name: str,
    now: datetime | str,
    horizon_days: int = 14,
    start_hour: int = 8,
    end_hour: int = 18,
    weekdays: tuple[int, ...] = (0, 1, 2, 3, 4),
    skip_days: set[date] | None = None,
) -> dict[str, datetime]:
    """Greedy priority-ordered packing into sequential business slots.

    tasks: list of {id, duration_minutes, earliest, priority}
    - higher priority value scheduled first.
    - deterministic tie-break by id (ascending, stringified).
    - each task gets the earliest slot at/after max(now, earliest) that fits
      within business hours and does not overlap previously scheduled tasks.
    - unschedulable within horizon omitted.
    - returns {id: slot_start} in tz_name.
    """
    tz = ZoneInfo(tz_name)
    now_dt = _parse_dt(now).astimezone(tz)
    horizon_end = now_dt + timedelta(days=horizon_days)
    skip = set(skip_days or ())

    # Normalize and sort tasks: priority desc, id asc.
    normalized: list[dict[str, Any]] = []
    for t in tasks or []:
        tid = t.get("id")
        if tid is None:
            continue
        duration = int(t.get("duration_minutes", 0) or 0)
        earliest_raw = t.get("earliest", now_dt)
        earliest_dt = _parse_dt(earliest_raw).astimezone(tz)
        priority = t.get("priority", 0)
        try:
            priority_val = float(priority)
        except (TypeError, ValueError):
            priority_val = 0
        normalized.append(
            {
                "id": str(tid),
                "duration_minutes": duration,
                "earliest": earliest_dt,
                "priority": priority_val,
            }
        )

    normalized.sort(key=lambda x: (-x["priority"], x["id"]))

    scheduled: dict[str, datetime] = {}
    # Keep scheduled intervals per local day not necessary; global list is small.
    intervals: list[tuple[datetime, datetime]] = []

    def overlaps(start: datetime, end: datetime) -> bool:
        for s, e in intervals:
            if start < e and end > s:
                return True
        return False

    for task in normalized:
        base = task["earliest"] if task["earliest"] > now_dt else now_dt
        candidate = base
        placed = False
        # Try to find a non-overlapping slot.
        for _ in range(5000):
            try:
                slot = next_business_slot(
                    candidate,
                    task["duration_minutes"],
                    tz_name,
                    start_hour=start_hour,
                    end_hour=end_hour,
                    weekdays=weekdays,
                    skip_days=skip,
                )
            except ValueError:
                break
            slot_end = slot + timedelta(minutes=task["duration_minutes"])
            if slot > horizon_end:
                break
            if not overlaps(slot, slot_end):
                scheduled[task["id"]] = slot
                intervals.append((slot, slot_end))
                placed = True
                break
            # advance candidate past the earliest conflicting interval end
            # find the conflicting interval that ends latest among those overlapping
            new_candidate = candidate
            for s, e in intervals:
                if slot < e and slot_end > s:
                    if e > new_candidate:
                        new_candidate = e
            if new_candidate <= candidate:
                new_candidate = candidate + timedelta(minutes=1)
            candidate = new_candidate
        # if not placed, omit
        _ = placed

    return scheduled
