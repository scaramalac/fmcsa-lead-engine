"""Deep scheduling/timezone proofs (test-only).

Pinned clocks / explicit timestamps only. Covers uncovered edges:
- recipient-local window across DST transitions and weekend boundaries
- cross-config business timezone / hour configs (FMCSA_BUSINESS_TZ, task_scheduling)
- holiday + business-hours/policy combinations
- business-hours edge intersections (boundaries, malformed, inverted)
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import app.clock as clock
from app.ses import (
    business_day_bounds_utc,
    business_tzinfo,
    recipient_window,
    send_window_open,
    sending_policy,
)
from app.task_scheduling import next_business_slot, schedule_tasks


UTC = timezone.utc
CHICAGO = ZoneInfo("America/Chicago")
LA = ZoneInfo("America/Los_Angeles")
NY = ZoneInfo("America/New_York")


def _policy_conn(**settings):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for k, v in settings.items():
        conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?, ?, '')", (k, str(v)))
    return conn


def _window_settings(**overrides):
    s = {"send_window_start": "08:00", "send_window_end": "18:00", "send_weekdays_only": "0"}
    s.update(overrides)
    return s


# --- recipient_window: recipient-local DST edges ---


def test_recipient_window_spring_forward_open_close_boundaries(monkeypatch):
    # Chicago recipient on 2026-03-08 spring-forward (CST->CDT). 08:00 CDT == 13:00 UTC.
    settings = _window_settings()
    try:
        clock.clock_override = datetime(2026, 3, 8, 12, 59, 59, tzinfo=UTC)  # 06:59:59 CST
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt == datetime(2026, 3, 8, 8, 0, tzinfo=CHICAGO)
        assert nxt.utcoffset() == timedelta(hours=-5)

        clock.clock_override = datetime(2026, 3, 8, 13, 0, 0, tzinfo=UTC)  # 08:00 CDT
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        clock.clock_override = datetime(2026, 3, 8, 23, 0, 0, tzinfo=UTC)  # 18:00 CDT close boundary
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        clock.clock_override = datetime(2026, 3, 8, 23, 1, 0, tzinfo=UTC)  # 18:01 CDT
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt == datetime(2026, 3, 9, 8, 0, tzinfo=CHICAGO)
    finally:
        clock.clock_override = None


def test_recipient_window_fall_back_ambiguous_hour(monkeypatch):
    # Chicago recipient on 2026-11-01 fall-back. 01:30 local is ambiguous; zoneinfo default fold=0.
    # Window 01:00-02:00: open is 01:00 fold=0 (CDT, 06:00 UTC). close is 02:00 local which exists
    # only as CST post-fall-back (08:00 UTC). This means the naive local window spans both 1:30
    # occurrences in absolute time (a 2-hour UTC span) — pinned current behavior.
    settings = _window_settings(send_window_start="01:00", send_window_end="02:00")
    try:
        # 01:30 CDT (first occurrence, UTC-5) is 06:30 UTC.
        clock.clock_override = datetime(2026, 11, 1, 6, 30, 0, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        # 01:30 CST (second occurrence, UTC-6) is 07:30 UTC - also inside because close is 08:00 UTC.
        clock.clock_override = datetime(2026, 11, 1, 7, 30, 0, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        # After close (02:30 CST == 08:30 UTC) is outside.
        clock.clock_override = datetime(2026, 11, 1, 8, 30, 0, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt == datetime(2026, 11, 2, 1, 0, tzinfo=CHICAGO)
    finally:
        clock.clock_override = None


def test_recipient_window_weekend_policy_boundary_with_weekdays_only(monkeypatch):
    # Saturday in recipient local time defers to Monday open when weekdays_only=1.
    settings = _window_settings(send_weekdays_only="1")
    try:
        clock.clock_override = datetime(2026, 3, 7, 16, 0, 0, tzinfo=UTC)  # Sat 10:00 CST
        ok, nxt = recipient_window(settings, "TX")
        assert ok is False
        assert nxt == datetime(2026, 3, 9, 8, 0, tzinfo=CHICAGO)  # Monday
        assert nxt.weekday() == 0

        # Sunday also defers to Monday.
        clock.clock_override = datetime(2026, 3, 8, 16, 0, 0, tzinfo=UTC)  # Sun 11:00 CDT (spring-forward day)
        ok, nxt = recipient_window(settings, "TX")
        assert ok is False
        assert nxt == datetime(2026, 3, 9, 8, 0, tzinfo=CHICAGO)

        # Monday open.
        clock.clock_override = datetime(2026, 3, 9, 13, 0, 0, tzinfo=UTC)  # Mon 08:00 CDT
        ok, nxt = recipient_window(settings, "TX")
        assert ok is True and nxt is None
    finally:
        clock.clock_override = None


def test_recipient_window_unknown_state_falls_back_to_business_window(monkeypatch):
    # Unknown/empty state defaults to Chicago tz (deterministic).
    settings = _window_settings()
    try:
        clock.clock_override = datetime(2026, 1, 7, 15, 0, 0, tzinfo=UTC)  # Wed 09:00 CST
        ok, nxt = recipient_window(settings, "")
        assert ok is True and nxt is None
        ok2, nxt2 = recipient_window(settings, "ZZ")
        assert ok2 is True and nxt2 is None
    finally:
        clock.clock_override = None


# --- business-hours edge intersections / malformed ---


def test_send_window_open_malformed_or_inverted_is_permissive_or_closed(monkeypatch):
    try:
        clock.clock_override = datetime(2026, 1, 7, 15, 0, 0, tzinfo=UTC)  # Wed 09:00 CST
        # malformed -> permissive True (existing defensive behavior)
        assert send_window_open({"send_window_start": "bad", "send_window_end": "18:00"}) is True
        # inverted window -> minute-comparison yields False (pinned current behavior)
        assert send_window_open({"send_window_start": "18:00", "send_window_end": "08:00"}) is False
        # empty window -> open (no gating)
        assert send_window_open({"send_window_start": "", "send_window_end": ""}) is True
    finally:
        clock.clock_override = None


def test_send_window_open_weekdays_only_blocks_weekend_but_not_holiday(monkeypatch):
    # send_window_open enforces weekdays_only but has no holiday concept; holiday is policy-layer.
    settings = _window_settings(send_weekdays_only="1")
    try:
        clock.clock_override = datetime(2026, 12, 26, 15, 0, 0, tzinfo=UTC)  # Sat 09:00 CST
        assert send_window_open(settings) is False

        # 2026-12-25 is a Friday (Christmas) but not weekend - send_window_open allows it.
        clock.clock_override = datetime(2026, 12, 25, 15, 0, 0, tzinfo=UTC)  # Fri 09:00 CST
        assert send_window_open(settings) is True
    finally:
        clock.clock_override = None


# --- holiday + business-hours/policy combination ---


def test_holiday_combines_with_weekend_and_per_day_overrides():
    # Holiday on a weekday: default becomes weekend-policy (followup off, first_touch on).
    conn = _policy_conn(sched_holidays="2026-11-11,2026-12-25")
    vet = sending_policy(conn, when=datetime(2026, 11, 11, 10, 0, tzinfo=LA))  # Wed holiday
    assert vet["holiday"] is True and vet["weekend"] is False
    assert vet["followup"] is False and vet["first_touch"] is True

    # Explicit per-day override wins over holiday.
    conn2 = _policy_conn(sched_holidays="2026-11-11", sched_wed_followup="1", sched_wed_first_touch="0")
    vet2 = sending_policy(conn2, when=datetime(2026, 11, 11, 10, 0, tzinfo=LA))
    assert vet2["holiday"] is True
    assert vet2["followup"] is True and vet2["first_touch"] is False
    conn2.close()

    # Holiday on a weekend: weekend already true; holiday flag still true; followup remains off.
    conn3 = _policy_conn(sched_holidays="2026-07-04")
    july4 = sending_policy(conn3, when=datetime(2026, 7, 4, 10, 0, tzinfo=LA))  # Sat
    assert july4["weekend"] is True and july4["holiday"] is True
    assert july4["followup"] is False and july4["first_touch"] is True
    conn3.close()

    # Non-holiday weekday stays normal.
    normal = sending_policy(conn, when=datetime(2026, 11, 12, 10, 0, tzinfo=LA))
    assert normal["holiday"] is False and normal["followup"] is True
    conn.close()

# --- cross-config business timezone / hour configs ---


def test_business_tzinfo_respects_env_and_fallback(monkeypatch):
    monkeypatch.setenv("FMCSA_BUSINESS_TZ", "America/New_York")
    assert str(business_tzinfo()) == "America/New_York"

    monkeypatch.setenv("FMCSA_BUSINESS_TZ", "Not/AZone")
    assert str(business_tzinfo()) == "America/Chicago"

    monkeypatch.delenv("FMCSA_BUSINESS_TZ", raising=False)
    assert str(business_tzinfo()) == "America/Chicago"


def test_business_day_bounds_cross_timezone_config(monkeypatch):
    # Same UTC instant yields different local business-day bounds under different configured tz.
    instant = datetime(2026, 6, 15, 3, 30, 0, tzinfo=UTC)  # 2026-06-14 23:30 in New York (summer)
    try:
        clock.clock_override = instant
        monkeypatch.setenv("FMCSA_BUSINESS_TZ", "America/New_York")
        start_ny, end_ny = business_day_bounds_utc()
        # local day is 2026-06-14 in NY (EDT, UTC-4)
        assert start_ny == "2026-06-14T04:00:00Z"
        assert end_ny == "2026-06-15T04:00:00Z"

        monkeypatch.setenv("FMCSA_BUSINESS_TZ", "America/Chicago")
        start_chi, end_chi = business_day_bounds_utc()
        # same instant is 2026-06-14 22:30 in Chicago (CDT, UTC-5) => local day still 14th
        assert start_chi == "2026-06-14T05:00:00Z"
        assert end_chi == "2026-06-15T05:00:00Z"

        # A boundary where local calendar day differs across zones.
        clock.clock_override = datetime(2026, 6, 15, 4, 30, 0, tzinfo=UTC)  # 00:30 EDT (Jun 15) / 23:30 CDT (Jun 14)
        monkeypatch.setenv("FMCSA_BUSINESS_TZ", "America/New_York")
        start_ny2, end_ny2 = business_day_bounds_utc()
        monkeypatch.setenv("FMCSA_BUSINESS_TZ", "America/Chicago")
        start_chi2, end_chi2 = business_day_bounds_utc()
        assert start_ny2 == "2026-06-15T04:00:00Z"
        assert end_ny2 == "2026-06-16T04:00:00Z"
        assert start_chi2 == "2026-06-14T05:00:00Z"
        assert end_chi2 == "2026-06-15T05:00:00Z"
        assert start_ny2 != start_chi2
    finally:
        clock.clock_override = None


def test_task_scheduler_cross_timezone_and_custom_hours():
    # Same instant, different business timezones -> different local scheduling.
    instant = datetime(2026, 1, 6, 12, 0, 0, tzinfo=UTC)  # Tue 06:00 Chicago, 07:00 NY
    chi_slot = next_business_slot(instant, 60, "America/Chicago", start_hour=8, end_hour=18)
    ny_slot = next_business_slot(instant, 60, "America/New_York", start_hour=8, end_hour=18)
    assert chi_slot == datetime(2026, 1, 6, 8, 0, tzinfo=CHICAGO)
    assert ny_slot == datetime(2026, 1, 6, 8, 0, tzinfo=NY)
    # they represent different absolute instants
    assert chi_slot.astimezone(UTC) == datetime(2026, 1, 6, 14, 0, tzinfo=UTC)
    assert ny_slot.astimezone(UTC) == datetime(2026, 1, 6, 13, 0, tzinfo=UTC)

    # Custom hours + non-default weekdays (include Saturday) pinned.
    sat = datetime(2026, 1, 10, 6, 0, tzinfo=CHICAGO)  # Saturday
    assert sat.weekday() == 5
    # default weekdays exclude Saturday -> Monday
    assert next_business_slot(sat, 30, "America/Chicago") == datetime(2026, 1, 12, 8, 0, tzinfo=CHICAGO)
    # custom weekdays include Saturday and custom hours 10-14
    slot = next_business_slot(sat, 30, "America/Chicago", start_hour=10, end_hour=14, weekdays=(0, 1, 2, 3, 4, 5))
    assert slot == datetime(2026, 1, 10, 10, 0, tzinfo=CHICAGO)
    # duration must fit inside custom window
    late = datetime(2026, 1, 10, 13, 45, tzinfo=CHICAGO)
    assert next_business_slot(late, 30, "America/Chicago", start_hour=10, end_hour=14, weekdays=(0, 1, 2, 3, 4, 5)) == datetime(
        2026, 1, 12, 10, 0, tzinfo=CHICAGO
    )  # Sunday excluded by custom weekdays, so rolls to Monday


def test_task_scheduler_holiday_skip_with_custom_hours():
    # Friday late + Monday holiday skip + custom hours => Tuesday start.
    fri = datetime(2026, 1, 9, 15, 30, tzinfo=CHICAGO)
    slot = next_business_slot(
        fri,
        60,
        "America/Chicago",
        start_hour=9,
        end_hour=16,
        weekdays=(0, 1, 2, 3, 4),
        skip_days={datetime(2026, 1, 12).date()},
    )
    assert slot == datetime(2026, 1, 13, 9, 0, tzinfo=CHICAGO)

    # Schedule multiple tasks across the holiday boundary (no overlaps, all inside window).
    now = datetime(2026, 1, 9, 15, 0, tzinfo=CHICAGO)
    tasks = [
        {"id": "a", "duration_minutes": 60, "earliest": now, "priority": 2},
        {"id": "b", "duration_minutes": 60, "earliest": now, "priority": 1},
    ]
    sched = schedule_tasks(
        tasks,
        "America/Chicago",
        now,
        start_hour=9,
        end_hour=16,
        weekdays=(0, 1, 2, 3, 4),
        skip_days={datetime(2026, 1, 12).date()},
    )
    assert sched["a"] == datetime(2026, 1, 9, 15, 0, tzinfo=CHICAGO)  # fits Fri 15:00-16:00
    assert sched["b"] == datetime(2026, 1, 13, 9, 0, tzinfo=CHICAGO)  # Mon skipped (holiday) -> Tue
    # no overlap and inside hours
    assert sched["a"] + timedelta(minutes=60) <= datetime(2026, 1, 9, 16, 0, tzinfo=CHICAGO)
    assert sched["b"].hour >= 9
