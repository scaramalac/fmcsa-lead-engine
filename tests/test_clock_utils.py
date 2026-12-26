from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.ses import business_day_bounds_utc, ct_midnight_utc


CHICAGO = ZoneInfo("America/Chicago")


def _parse_utc(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _is_chicago_midnight(ts):
    dt = _parse_utc(ts)
    local = dt.astimezone(CHICAGO)
    return local.hour == 0 and local.minute == 0 and local.second == 0 and local.microsecond == 0


def test_ct_midnight_utc_is_chicago_midnight():
    ts = ct_midnight_utc()
    dt = _parse_utc(ts)
    assert dt.tzinfo is not None
    assert dt.utcoffset() == timedelta(0)
    assert _is_chicago_midnight(ts)


def test_ct_midnight_utc_non_decreasing():
    first = _parse_utc(ct_midnight_utc())
    second = _parse_utc(ct_midnight_utc())
    assert second >= first


def test_business_day_bounds_midday_reference_same_chicago_date():
    ref = datetime(2026, 6, 15, 15, 30, 45, tzinfo=CHICAGO)
    start_s, end_s = business_day_bounds_utc(ref)
    start = _parse_utc(start_s)
    end = _parse_utc(end_s)
    start_local = start.astimezone(CHICAGO)
    end_local = end.astimezone(CHICAGO)
    ref_date = ref.date()
    assert start_local.date() == ref_date
    assert end_local.date() == ref_date + timedelta(days=1)
    assert start_local.hour == 0 and start_local.minute == 0 and start_local.second == 0
    assert end_local.hour == 0 and end_local.minute == 0 and end_local.second == 0
    assert end - start == timedelta(hours=24)
    assert start < end


def test_business_day_bounds_inclusive_start_exclusive_end():
    ref = datetime(2026, 8, 20, 10, 0, 0, tzinfo=CHICAGO)
    start_s, end_s = business_day_bounds_utc(ref)
    next_ref = _parse_utc(end_s)  # start of next day
    next_start_s, _next_end_s = business_day_bounds_utc(next_ref)
    assert end_s == next_start_s
    # end is exclusive: a moment just before end belongs to same day as start
    just_before_end = _parse_utc(end_s) - timedelta(seconds=1)
    s2, e2 = business_day_bounds_utc(just_before_end)
    assert s2 == start_s
    assert e2 == end_s


def test_business_day_bounds_dst_spring_forward_2026():
    # 2026-03-08 is US spring-forward day in America/Chicago (2am -> 3am)
    ref = datetime(2026, 3, 8, 12, 0, 0, tzinfo=CHICAGO)
    start_s, end_s = business_day_bounds_utc(ref)
    start = _parse_utc(start_s)
    end = _parse_utc(end_s)
    start_local = start.astimezone(CHICAGO)
    end_local = end.astimezone(CHICAGO)
    assert start_local.date() == ref.date()
    assert start_local.hour == 0 and start_local.minute == 0 and start_local.second == 0
    assert end_local.date() == ref.date() + timedelta(days=1)
    assert end_local.hour == 0 and end_local.minute == 0 and end_local.second == 0
    assert start < end
    # spring forward day is 23 hours long
    assert end - start == timedelta(hours=23)


def test_business_day_bounds_dst_fall_back_2026():
    # 2026-11-01 is US fall-back day in America/Chicago (2am -> 1am)
    ref = datetime(2026, 11, 1, 12, 0, 0, tzinfo=CHICAGO)
    start_s, end_s = business_day_bounds_utc(ref)
    start = _parse_utc(start_s)
    end = _parse_utc(end_s)
    start_local = start.astimezone(CHICAGO)
    end_local = end.astimezone(CHICAGO)
    assert start_local.date() == ref.date()
    assert start_local.hour == 0 and start_local.minute == 0 and start_local.second == 0
    assert end_local.date() == ref.date() + timedelta(days=1)
    assert end_local.hour == 0 and end_local.minute == 0 and end_local.second == 0
    assert start < end
    # fall back day is 25 hours long
    assert end - start == timedelta(hours=25)
