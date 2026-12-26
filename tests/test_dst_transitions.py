"""QWEN-044: DST-transition scheduling correctness (pinned-clock only).

Covers 2026 US DST boundaries in America/Los_Angeles (policy) and America/Chicago
(send window / business-day bounds): spring-forward 2026-03-08, fall-back 2026-11-01.
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import app.clock as clock
from app.ses import business_day_bounds_utc, send_window_open, sending_policy, weekday_only


LA = ZoneInfo("America/Los_Angeles")
CHICAGO = ZoneInfo("America/Chicago")
UTC = timezone.utc


def _policy_conn(**settings):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for k, v in settings.items():
        conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?, ?, '')", (k, str(v)))
    return conn


def _window_settings(**overrides):
    # send_window_open defaults to allowing weekends unless send_weekdays_only=1.
    s = {"send_window_start": "08:00", "send_window_end": "18:00", "send_weekdays_only": "0"}
    s.update(overrides)
    return s


# --- Spring forward: 2026-03-08 (2:00 AM jumps to 3:00 AM local) ---


def test_spring_forward_chicago_window_boundaries(monkeypatch):
    # 2026-03-08 is DST spring-forward in Chicago (CST UTC-6 -> CDT UTC-5).
    # 08:00 CDT == 13:00 UTC, 18:00 CDT == 23:00 UTC.
    settings = _window_settings()
    try:
        clock.clock_override = datetime(2026, 3, 8, 12, 59, 59, tzinfo=UTC)  # 06:59:59 CST (before jump)
        assert send_window_open(settings) is False

        # Nonexistent local gap 02:30 local never occurs; the UTC instant that would map
        # to 01:30 CST is before the window, and 03:30 CDT is also before 08:00.
        clock.clock_override = datetime(2026, 3, 8, 7, 30, 0, tzinfo=UTC)  # 01:30 CST
        assert send_window_open(settings) is False
        clock.clock_override = datetime(2026, 3, 8, 8, 30, 0, tzinfo=UTC)  # 03:30 CDT (gap jumped)
        assert send_window_open(settings) is False

        clock.clock_override = datetime(2026, 3, 8, 13, 0, 0, tzinfo=UTC)  # 08:00 CDT open
        assert send_window_open(settings) is True
        clock.clock_override = datetime(2026, 3, 8, 18, 0, 0, tzinfo=UTC)  # 13:00 CDT mid-window
        assert send_window_open(settings) is True
        clock.clock_override = datetime(2026, 3, 8, 23, 0, 0, tzinfo=UTC)  # 18:00 CDT close boundary (minute precision)
        assert send_window_open(settings) is True
        clock.clock_override = datetime(2026, 3, 8, 23, 1, 0, tzinfo=UTC)  # 18:01 CDT (past close)
        assert send_window_open(settings) is False
    finally:
        clock.clock_override = None


def test_spring_forward_nonexistent_gap_not_treated_as_business_hours(monkeypatch):
    # The nonexistent 2:00-2:59 AM local times on 2026-03-08 cannot be observed; assert the
    # surrounding real instants are correctly outside an 02:00-03:00 window.
    settings = _window_settings(send_window_start="02:00", send_window_end="03:00")
    try:
        clock.clock_override = datetime(2026, 3, 8, 7, 59, 59, tzinfo=UTC)  # 01:59:59 CST
        assert send_window_open(settings) is False
        clock.clock_override = datetime(2026, 3, 8, 8, 0, 0, tzinfo=UTC)  # 03:00:00 CDT (first instant after jump)
        assert send_window_open(settings) is True
        clock.clock_override = datetime(2026, 3, 8, 8, 30, 0, tzinfo=UTC)  # 03:30 CDT
        assert send_window_open(settings) is False
    finally:
        clock.clock_override = None


def test_spring_forward_business_day_bounds(monkeypatch):
    # Local midnight-to-midnight on spring-forward day is 23 hours; UTC bounds must reflect that.
    try:
        clock.clock_override = datetime(2026, 3, 8, 18, 0, 0, tzinfo=UTC)  # midday CDT
        start, end = business_day_bounds_utc()
        assert start == "2026-03-08T06:00:00Z"  # 00:00 CST = UTC-6
        assert end == "2026-03-09T05:00:00Z"    # next 00:00 CDT = UTC-5
        # duration is 23 hours on spring-forward
        sdt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        edt = datetime.fromisoformat(end.replace("Z", "+00:00"))
        assert edt - sdt == timedelta(hours=23)
    finally:
        clock.clock_override = None


def test_spring_forward_la_policy_boundary():
    # LA also springs forward 2026-03-08. Policy uses LA weekday/holiday; pinned at exact instants.
    conn = _policy_conn()
    # 01:30 PST (before jump) is still Sunday.
    before = datetime(2026, 3, 8, 9, 30, 0, tzinfo=UTC).astimezone(LA)
    assert before.utcoffset() == timedelta(hours=-8)
    pol_before = sending_policy(conn, when=before)
    assert pol_before["day"] == "sun"
    assert pol_before["weekend"] is True
    assert pol_before["followup"] is False

    # 03:30 PDT (after jump) is still Sunday.
    after = datetime(2026, 3, 8, 10, 30, 0, tzinfo=UTC).astimezone(LA)
    assert after.utcoffset() == timedelta(hours=-7)
    pol_after = sending_policy(conn, when=after)
    assert pol_after["day"] == "sun"
    assert pol_after["weekend"] is True
    assert pol_after["followup"] is False

    # Monday 08:00 PDT after spring-forward: weekday policy applies.
    mon = datetime(2026, 3, 9, 15, 0, 0, tzinfo=UTC).astimezone(LA)  # 08:00 PDT
    assert mon.utcoffset() == timedelta(hours=-7)
    pol_mon = sending_policy(conn, when=mon)
    assert pol_mon["day"] == "mon"
    assert pol_mon["weekend"] is False
    assert pol_mon["followup"] is True
    conn.close()


# --- Fall back: 2026-11-01 (2:00 AM falls back to 1:00 AM local) ---


def test_fall_back_chicago_window_boundaries(monkeypatch):
    # 2026-11-01 is DST fall-back in Chicago (CDT UTC-5 -> CST UTC-6).
    # 08:00 CST == 14:00 UTC, 18:00 CST == 00:00 UTC next day.
    settings = _window_settings()
    try:
        clock.clock_override = datetime(2026, 11, 1, 12, 59, 59, tzinfo=UTC)  # 07:59:59 CDT
        assert send_window_open(settings) is False

        # Ambiguous 01:30 local occurs twice; neither is in the 08:00-18:00 business window.
        clock.clock_override = datetime(2026, 11, 1, 6, 30, 0, tzinfo=UTC)  # 01:30 CDT (first)
        assert send_window_open(settings) is False
        clock.clock_override = datetime(2026, 11, 1, 7, 30, 0, tzinfo=UTC)  # 01:30 CST (second)
        assert send_window_open(settings) is False

        clock.clock_override = datetime(2026, 11, 1, 14, 0, 0, tzinfo=UTC)  # 08:00 CST open
        assert send_window_open(settings) is True
        clock.clock_override = datetime(2026, 11, 2, 0, 0, 0, tzinfo=UTC)   # 18:00 CST close boundary (minute precision)
        assert send_window_open(settings) is True
        clock.clock_override = datetime(2026, 11, 2, 0, 1, 0, tzinfo=UTC)   # 18:01 CST (past close)
        assert send_window_open(settings) is False
    finally:
        clock.clock_override = None


def test_fall_back_business_day_bounds(monkeypatch):
    # Local midnight-to-midnight on fall-back day is 25 hours; UTC bounds must reflect that.
    try:
        clock.clock_override = datetime(2026, 11, 1, 18, 0, 0, tzinfo=UTC)  # midday CST
        start, end = business_day_bounds_utc()
        assert start == "2026-11-01T05:00:00Z"  # 00:00 CDT = UTC-5
        assert end == "2026-11-02T06:00:00Z"    # next 00:00 CST = UTC-6
        sdt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        edt = datetime.fromisoformat(end.replace("Z", "+00:00"))
        assert edt - sdt == timedelta(hours=25)
    finally:
        clock.clock_override = None


def test_fall_back_la_policy_boundary():
    conn = _policy_conn()
    # 01:30 PDT (before fall-back) Sunday.
    before = datetime(2026, 11, 1, 8, 30, 0, tzinfo=UTC).astimezone(LA)  # 01:30 PDT
    assert before.utcoffset() == timedelta(hours=-7)
    pol_before = sending_policy(conn, when=before)
    assert pol_before["day"] == "sun"
    assert pol_before["weekend"] is True

    # 01:30 PST (after fall-back) still Sunday.
    after = datetime(2026, 11, 1, 9, 30, 0, tzinfo=UTC).astimezone(LA)  # 01:30 PST
    assert after.utcoffset() == timedelta(hours=-8)
    pol_after = sending_policy(conn, when=after)
    assert pol_after["day"] == "sun"
    assert pol_after["weekend"] is True
    assert pol_after["followup"] is False

    # Monday after fall-back: weekday policy applies.
    mon = datetime(2026, 11, 2, 16, 0, 0, tzinfo=UTC).astimezone(LA)  # 08:00 PST
    assert mon.utcoffset() == timedelta(hours=-8)
    pol_mon = sending_policy(conn, when=mon)
    assert pol_mon["day"] == "mon"
    assert pol_mon["weekend"] is False
    assert pol_mon["followup"] is True
    conn.close()


# --- Boundary-adjacent weekday/weekend/holiday evaluation ---


def test_boundary_adjacent_weekday_weekend_and_holiday():
    # Spring-forward weekend (Sat/Sun Mar 7-8 2026) remains weekend under LA policy.
    conn = _policy_conn(sched_holidays="2026-11-11")
    sat = sending_policy(conn, when=datetime(2026, 3, 7, 18, 0, 0, tzinfo=LA))
    sun = sending_policy(conn, when=datetime(2026, 3, 8, 12, 0, 0, tzinfo=LA))
    assert sat["day"] == "sat" and sat["weekend"] is True and sat["followup"] is False
    assert sun["day"] == "sun" and sun["weekend"] is True and sun["followup"] is False

    # Fall-back weekend (Sun Nov 1 2026) remains weekend.
    sun_fb = sending_policy(conn, when=datetime(2026, 11, 1, 12, 0, 0, tzinfo=LA))
    assert sun_fb["day"] == "sun" and sun_fb["weekend"] is True and sun_fb["followup"] is False

    # Boundary-adjacent weekday holiday (Veterans Day 2026-11-11, Wed) blocks followups.
    vet = sending_policy(conn, when=datetime(2026, 11, 11, 9, 0, 0, tzinfo=LA))
    assert vet["day"] == "wed" and vet["weekend"] is False
    assert vet["holiday"] is True and vet["followup"] is False and vet["first_touch"] is True
    conn.close()


# --- Enqueue delay / weekday_only: no skip/double across DST boundaries ---


def test_weekday_only_and_calendar_delays_across_dst_boundaries():
    # weekday_only operates on calendar dates (no time component) so DST hour shifts can't skip/double.
    assert weekday_only(datetime(2026, 3, 7, 12, 0, tzinfo=LA).date()).isoformat() == "2026-03-09"  # Sat -> Mon
    assert weekday_only(datetime(2026, 3, 8, 12, 0, tzinfo=LA).date()).isoformat() == "2026-03-09"  # Sun -> Mon
    assert weekday_only(datetime(2026, 3, 9, 12, 0, tzinfo=LA).date()).isoformat() == "2026-03-09"  # Mon stays

    # Fall-back boundary: Friday stays, Saturday/Sunday roll to Monday.
    assert weekday_only(datetime(2026, 10, 30, 12, 0, tzinfo=LA).date()).isoformat() == "2026-10-30"
    assert weekday_only(datetime(2026, 10, 31, 12, 0, tzinfo=LA).date()).isoformat() == "2026-11-02"
    assert weekday_only(datetime(2026, 11, 1, 12, 0, tzinfo=LA).date()).isoformat() == "2026-11-02"

    # A 1-day delay across spring-forward is a calendar-day increment (no 23h skip/double).
    pre = datetime(2026, 3, 7, 16, 0, 0, tzinfo=UTC)   # day before spring-forward
    post = pre + timedelta(days=1)
    assert (post.date() - pre.date()).days == 1
    assert post.isoformat() == "2026-03-08T16:00:00+00:00"

    # A 1-day delay across fall-back is a calendar-day increment (no 25h double-fire).
    pre_fb = datetime(2026, 10, 31, 16, 0, 0, tzinfo=UTC)
    post_fb = pre_fb + timedelta(days=1)
    assert (post_fb.date() - pre_fb.date()).days == 1
    assert post_fb.isoformat() == "2026-11-01T16:00:00+00:00"
