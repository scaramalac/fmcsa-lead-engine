from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.task_scheduling import next_business_slot, schedule_tasks


TZ = "America/Chicago"


def test_next_slot_same_day():
    after = datetime(2026, 1, 6, 9, 0, tzinfo=ZoneInfo(TZ))  # Tuesday
    slot = next_business_slot(after, 60, TZ)
    assert slot == after


def test_next_slot_before_start_clamps_to_start():
    after = datetime(2026, 1, 6, 7, 30, tzinfo=ZoneInfo(TZ))
    slot = next_business_slot(after, 30, TZ)
    assert slot == datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))


def test_exact_boundary_at_start():
    after = datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    slot = next_business_slot(after, 60, TZ)
    assert slot == after


def test_exact_boundary_at_end_fits():
    # 17:00 + 60min == 18:00 fits exactly (end is exclusive boundary for start, inclusive for fit)
    after = datetime(2026, 1, 6, 17, 0, tzinfo=ZoneInfo(TZ))
    slot = next_business_slot(after, 60, TZ)
    assert slot == after


def test_duration_crossing_end_hour_rolls_to_next_day():
    after = datetime(2026, 1, 6, 17, 30, tzinfo=ZoneInfo(TZ))
    slot = next_business_slot(after, 60, TZ)
    assert slot == datetime(2026, 1, 7, 8, 0, tzinfo=ZoneInfo(TZ))


def test_weekend_jump():
    # Friday 17:30, 60-min can't fit -> Monday 08:00
    after = datetime(2026, 1, 9, 17, 30, tzinfo=ZoneInfo(TZ))  # Friday
    slot = next_business_slot(after, 60, TZ)
    assert slot == datetime(2026, 1, 12, 8, 0, tzinfo=ZoneInfo(TZ))  # Monday


def test_skip_days_honored():
    # 2026-01-06 is Tuesday; skip it
    after = datetime(2026, 1, 6, 9, 0, tzinfo=ZoneInfo(TZ))
    slot = next_business_slot(after, 30, TZ, skip_days={date(2026, 1, 6)})
    assert slot == datetime(2026, 1, 7, 8, 0, tzinfo=ZoneInfo(TZ))


def test_dst_spring_forward_day():
    # US DST spring forward 2026-03-08 in America/Chicago: 02:00 jumps to 03:00 (23-hour local day).
    # 2026-03-08 is a Sunday (non-business day by default) so it must be skipped.
    after = datetime(2026, 3, 8, 7, 0, tzinfo=ZoneInfo(TZ))  # Sunday
    slot = next_business_slot(after, 60, TZ)
    assert slot == datetime(2026, 3, 9, 8, 0, tzinfo=ZoneInfo(TZ))  # Monday

    # Verify the actual 23-hour spring-forward day when it IS configured as a business day.
    # Local business window 08:00-18:00 still exists; a 60-min slot at 08:00 fits.
    # (08:00 is after the 02:00->03:00 jump, so offset is CDT -5.)
    slot_sun = next_business_slot(after, 60, TZ, weekdays=(0, 1, 2, 3, 4, 5, 6))
    assert slot_sun == datetime(2026, 3, 8, 8, 0, tzinfo=ZoneInfo(TZ))
    assert slot_sun.utcoffset() == timedelta(hours=-5)
    # 17:00 + 60min ends at 18:00 local (CDT by then) and must fit exactly.
    slot_sun_end = next_business_slot(
        datetime(2026, 3, 8, 17, 0, tzinfo=ZoneInfo(TZ)), 60, TZ, weekdays=(0, 1, 2, 3, 4, 5, 6)
    )
    assert slot_sun_end == datetime(2026, 3, 8, 17, 0, tzinfo=ZoneInfo(TZ))
    assert (slot_sun_end + timedelta(minutes=60)).hour == 18

    # Monday after spring-forward is in DST (UTC-5).
    mon = datetime(2026, 3, 9, 7, 0, tzinfo=ZoneInfo(TZ))
    slot_mon = next_business_slot(mon, 60, TZ)
    assert slot_mon == datetime(2026, 3, 9, 8, 0, tzinfo=ZoneInfo(TZ))
    assert slot_mon.utcoffset() == timedelta(hours=-5)


def test_naive_input_treated_as_utc():
    # naive 14:00 treated as UTC; in America/Chicago (UTC-6 in winter) that's 08:00 local
    after = datetime(2026, 1, 6, 14, 0, 0)  # naive -> UTC
    slot = next_business_slot(after, 60, TZ)
    assert slot == datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))


def test_schedule_tasks_priority_ordering():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))  # Tuesday
    tasks = [
        {"id": "low", "duration_minutes": 60, "earliest": now, "priority": 1},
        {"id": "high", "duration_minutes": 60, "earliest": now, "priority": 10},
    ]
    sched = schedule_tasks(tasks, TZ, now)
    assert sched["high"] == datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    assert sched["low"] == datetime(2026, 1, 6, 9, 0, tzinfo=ZoneInfo(TZ))


def test_schedule_tasks_tie_break_by_id():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    tasks = [
        {"id": "b", "duration_minutes": 30, "earliest": now, "priority": 5},
        {"id": "a", "duration_minutes": 30, "earliest": now, "priority": 5},
    ]
    sched = schedule_tasks(tasks, TZ, now)
    assert sched["a"] == datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    assert sched["b"] == datetime(2026, 1, 6, 8, 30, tzinfo=ZoneInfo(TZ))


def test_schedule_tasks_respects_earliest():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    tasks = [
        {"id": "later", "duration_minutes": 60, "earliest": datetime(2026, 1, 6, 10, 0, tzinfo=ZoneInfo(TZ)), "priority": 10},
        {"id": "now", "duration_minutes": 60, "earliest": now, "priority": 1},
    ]
    sched = schedule_tasks(tasks, TZ, now)
    # high priority "later" is placed first but at its earliest (10:00)
    assert sched["later"] == datetime(2026, 1, 6, 10, 0, tzinfo=ZoneInfo(TZ))
    # "now" placed around it (can't overlap 10-11) so goes at 08:00
    assert sched["now"] == datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))


def test_schedule_tasks_horizon_omits_unschedulable():
    now = datetime(2026, 1, 6, 17, 30, tzinfo=ZoneInfo(TZ))  # Tue late
    tasks = [
        {"id": "big", "duration_minutes": 601, "earliest": now, "priority": 1},  # >10 hours, never fits in 8-18
    ]
    sched = schedule_tasks(tasks, TZ, now, horizon_days=3)
    assert "big" not in sched


def test_schedule_tasks_empty():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    assert schedule_tasks([], TZ, now) == {}
    assert schedule_tasks(None, TZ, now) == {}


def test_schedule_tasks_deterministic():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=ZoneInfo(TZ))
    tasks = [
        {"id": "x", "duration_minutes": 30, "earliest": now, "priority": 2},
        {"id": "y", "duration_minutes": 30, "earliest": now, "priority": 2},
        {"id": "z", "duration_minutes": 30, "earliest": now, "priority": 3},
    ]
    s1 = schedule_tasks(tasks, TZ, now)
    s2 = schedule_tasks(list(reversed(tasks)), TZ, now)
    assert s1 == s2
