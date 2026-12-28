"""QWEN-060: task-scheduler business-hours correctness regression tests.

Pinned-clock / explicit timestamps only. Covers next_business_slot + schedule_tasks.
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.task_scheduling import next_business_slot, schedule_tasks


TZ = "America/Chicago"
CHI = ZoneInfo(TZ)
LA = "America/Los_Angeles"
LA_TZ = ZoneInfo(LA)


def test_business_hours_only_and_never_before_window():
    # 07:30 local -> clamps to 08:00
    assert next_business_slot(datetime(2026, 1, 6, 7, 30, tzinfo=CHI), 30, TZ) == datetime(2026, 1, 6, 8, 0, tzinfo=CHI)
    # 08:00 exact start fits
    assert next_business_slot(datetime(2026, 1, 6, 8, 0, tzinfo=CHI), 30, TZ) == datetime(2026, 1, 6, 8, 0, tzinfo=CHI)
    # 18:00 is end boundary (exclusive for starts) -> next business day
    assert next_business_slot(datetime(2026, 1, 6, 18, 0, tzinfo=CHI), 30, TZ) == datetime(2026, 1, 7, 8, 0, tzinfo=CHI)
    # 21:00 after hours -> next day start
    assert next_business_slot(datetime(2026, 1, 6, 21, 0, tzinfo=CHI), 30, TZ) == datetime(2026, 1, 7, 8, 0, tzinfo=CHI)


def test_duration_must_fit_inside_window():
    # 17:30 + 60min crosses 18:00 -> defer to next day
    assert next_business_slot(datetime(2026, 1, 6, 17, 30, tzinfo=CHI), 60, TZ) == datetime(2026, 1, 7, 8, 0, tzinfo=CHI)
    # exact fit: 17:00 + 60min == 18:00
    assert next_business_slot(datetime(2026, 1, 6, 17, 0, tzinfo=CHI), 60, TZ) == datetime(2026, 1, 6, 17, 0, tzinfo=CHI)


def test_weekend_deferral_correct():
    # Saturday -> Monday
    sat = datetime(2026, 1, 10, 10, 0, tzinfo=CHI)  # Sat
    assert sat.weekday() == 5
    assert next_business_slot(sat, 30, TZ) == datetime(2026, 1, 12, 8, 0, tzinfo=CHI)
    # Sunday -> Monday
    sun = datetime(2026, 1, 11, 10, 0, tzinfo=CHI)
    assert sun.weekday() == 6
    assert next_business_slot(sun, 30, TZ) == datetime(2026, 1, 12, 8, 0, tzinfo=CHI)
    # Friday late that can't fit -> Monday (skips weekend)
    fri = datetime(2026, 1, 9, 17, 45, tzinfo=CHI)
    assert fri.weekday() == 4
    assert next_business_slot(fri, 30, TZ) == datetime(2026, 1, 12, 8, 0, tzinfo=CHI)


def test_holiday_skip_days_deferral():
    # Monday is a holiday (skip) -> Tuesday
    mon = datetime(2026, 1, 12, 9, 0, tzinfo=CHI)  # Monday
    slot = next_business_slot(mon, 60, TZ, skip_days={date(2026, 1, 12)})
    assert slot == datetime(2026, 1, 13, 8, 0, tzinfo=CHI)

    # Friday + holiday Monday -> Tuesday
    fri = datetime(2026, 1, 9, 17, 30, tzinfo=CHI)
    slot2 = next_business_slot(fri, 60, TZ, skip_days={date(2026, 1, 12)})
    assert slot2 == datetime(2026, 1, 13, 8, 0, tzinfo=CHI)


def test_overdue_tasks_surface_honestly_by_scheduling_now_not_past():
    # "Overdue" / earliest in the past: scheduler never returns a slot before now.
    now = datetime(2026, 1, 6, 10, 0, tzinfo=CHI)  # Tue 10:00
    overdue_earliest = datetime(2026, 1, 5, 9, 0, tzinfo=CHI)  # yesterday (overdue)
    tasks = [
        {"id": "overdue", "duration_minutes": 60, "earliest": overdue_earliest, "priority": 5},
    ]
    sched = schedule_tasks(tasks, TZ, now)
    assert sched["overdue"] == now  # earliest slot at/after max(now, earliest) is now
    assert sched["overdue"] >= now
    assert sched["overdue"] != overdue_earliest

    # If now is after hours, overdue still defers to next valid business window (never in past/after hours).
    now_after_hours = datetime(2026, 1, 6, 19, 0, tzinfo=CHI)
    sched2 = schedule_tasks(tasks, TZ, now_after_hours)
    assert sched2["overdue"] == datetime(2026, 1, 7, 8, 0, tzinfo=CHI)


def test_priority_ordering_stable_under_ties():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=CHI)
    tasks = [
        {"id": "b", "duration_minutes": 30, "earliest": now, "priority": 5},
        {"id": "a", "duration_minutes": 30, "earliest": now, "priority": 5},
        {"id": "c", "duration_minutes": 30, "earliest": now, "priority": 5},
    ]
    s1 = schedule_tasks(tasks, TZ, now)
    s2 = schedule_tasks(list(reversed(tasks)), TZ, now)
    s3 = schedule_tasks([tasks[2], tasks[0], tasks[1]], TZ, now)
    assert s1 == s2 == s3
    # tie-break by id ascending
    assert s1["a"] == datetime(2026, 1, 6, 8, 0, tzinfo=CHI)
    assert s1["b"] == datetime(2026, 1, 6, 8, 30, tzinfo=CHI)
    assert s1["c"] == datetime(2026, 1, 6, 9, 0, tzinfo=CHI)


def test_priority_beats_earliest_and_schedule_is_non_overlapping():
    now = datetime(2026, 1, 6, 8, 0, tzinfo=CHI)
    tasks = [
        {"id": "low_early", "duration_minutes": 60, "earliest": now, "priority": 1},
        {"id": "high_later_ok", "duration_minutes": 60, "earliest": datetime(2026, 1, 6, 9, 0, tzinfo=CHI), "priority": 10},
        {"id": "mid", "duration_minutes": 60, "earliest": now, "priority": 5},
    ]
    sched = schedule_tasks(tasks, TZ, now)
    assert sched["high_later_ok"] == datetime(2026, 1, 6, 9, 0, tzinfo=CHI)
    assert sched["mid"] == datetime(2026, 1, 6, 8, 0, tzinfo=CHI)
    assert sched["low_early"] == datetime(2026, 1, 6, 10, 0, tzinfo=CHI)
    # no overlaps
    intervals = sorted((v, v + timedelta(minutes=t["duration_minutes"])) for t in tasks for k, v in sched.items() if k == t["id"])
    for (s1, e1), (s2, e2) in zip(intervals, intervals[1:]):
        assert e1 <= s2


def test_dst_spring_forward_business_slots_remain_valid():
    # 2026-03-08 spring forward in Chicago; Sunday is non-business so defers to Monday.
    sun = datetime(2026, 3, 8, 7, 0, tzinfo=CHI)
    assert next_business_slot(sun, 60, TZ) == datetime(2026, 3, 9, 8, 0, tzinfo=CHI)
    # If Sunday is configured as business day, slot is at 08:00 local (CDT, UTC-5) and fits.
    slot = next_business_slot(sun, 60, TZ, weekdays=(0, 1, 2, 3, 4, 5, 6))
    assert slot == datetime(2026, 3, 8, 8, 0, tzinfo=CHI)
    assert slot.utcoffset() == timedelta(hours=-5)
    assert (slot + timedelta(minutes=60)) <= datetime(2026, 3, 8, 18, 0, tzinfo=CHI)
