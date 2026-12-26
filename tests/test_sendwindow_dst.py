"""QWEN-021: regression tests for send-window timezone correctness across DST.

Covers sending_policy (America/Los_Angeles, holiday calendar) and send_window_open
(America/Chicago business-hours window) — the two send-window/time gates.
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.ses import send_window_open, sending_policy


LA = ZoneInfo("America/Los_Angeles")
CHICAGO = ZoneInfo("America/Chicago")
UTC = timezone.utc


def _conn(holidays=""):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    if holidays:
        conn.execute("INSERT INTO settings(key, value) VALUES ('sched_holidays', ?)", (holidays,))
    return conn


# --- sending_policy DST / timezone correctness ---

def test_sending_policy_signature_accepts_injectable_when():
    # sending_policy(conn, when=None) accepts an injectable aware datetime; no monkeypatch needed.
    conn = _conn()
    when = datetime(2026, 3, 6, 12, 0, 0, tzinfo=LA)
    pol = sending_policy(conn, when=when)
    assert pol["day"] == "fri"
    conn.close()


def test_sending_policy_aware_utc_uses_utc_weekday_current_behavior():
    """No naive/aware mixing at the type level: aware UTC datetimes never raise.
    CURRENT behavior (characterized): when `when` is provided, sending_policy reads
    when.weekday() directly (no normalization to America/Los_Angeles). So an aware UTC
    instant is evaluated by its UTC weekday/calendar date, not the LA-local one.
    See test_utc_la_divergence_documented for the cross-boundary proof."""
    conn = _conn()
    # Spring-forward neighborhood: 2026-03-09 09:00:00 PDT == 16:00:00 UTC (same instant, same weekday)
    la_wall = datetime(2026, 3, 9, 9, 0, 0, tzinfo=LA)  # Monday in both LA and UTC
    utc_equiv = la_wall.astimezone(UTC)
    assert utc_equiv.tzinfo is not None
    assert la_wall.weekday() == utc_equiv.weekday() == 0
    pol_la = sending_policy(conn, when=la_wall)
    pol_utc = sending_policy(conn, when=utc_equiv)
    assert pol_la["day"] == "mon"
    assert pol_utc["day"] == "mon"
    # Same instant, same weekday -> same policy (no divergence on this instant)
    assert pol_utc == pol_la

    # Fall-back neighborhood: 2026-11-02 09:00:00 PST == 17:00:00 UTC (same instant, same weekday)
    la_wall_fb = datetime(2026, 11, 2, 9, 0, 0, tzinfo=LA)  # Monday
    utc_equiv_fb = la_wall_fb.astimezone(UTC)
    assert la_wall_fb.weekday() == utc_equiv_fb.weekday() == 0
    pol_la_fb = sending_policy(conn, when=la_wall_fb)
    pol_utc_fb = sending_policy(conn, when=utc_equiv_fb)
    assert pol_utc_fb == pol_la_fb
    conn.close()


def test_utc_la_divergence_fixed():
    # FIXED (approval batch item 2): when= is normalized to America/Los_Angeles before
    # weekday/holiday evaluation — the same instant in any timezone yields the SAME policy.
    # This test originally documented the defective divergent behavior; the fix inverts it.
    conn = _conn()
    # Same instant: Friday 18:00 PT = Saturday 02:00 UTC (crosses the LA/UTC day boundary)
    la_fri = datetime(2026, 3, 6, 18, 0, 0, tzinfo=LA)  # Friday in LA
    utc_same_instant = la_fri.astimezone(UTC)             # Saturday in UTC
    assert la_fri.weekday() == 4  # Friday
    assert utc_same_instant.weekday() == 5  # Saturday
    assert la_fri == utc_same_instant  # same instant

    pol_la = sending_policy(conn, when=la_fri)
    pol_utc = sending_policy(conn, when=utc_same_instant)

    # CORRECT behavior: business policy is LA policy — both evaluate as LA-Friday.
    assert pol_la["day"] == "fri"
    assert pol_la["weekend"] is False
    assert pol_la["followup"] is True
    assert pol_utc == pol_la, f"same instant must yield same policy: {pol_utc} vs {pol_la}"
    conn.close()


def test_naive_when_means_business_local():
    # naive datetimes are business-local wall clock (the test corpus's established semantic):
    # a naive monday is LA-monday regardless of host timezone
    conn = _conn()
    naive_monday = datetime(2026, 12, 21, 10, 0, 0)  # a monday
    pol = sending_policy(conn, when=naive_monday)
    assert pol["day"] == "mon", pol
    assert pol["weekend"] is False
    conn.close()


def test_sending_policy_dst_spring_forward_boundary_pt():
    """Around 2026 spring-forward (Mar 8, 2am PT jumps to 3am PDT).
    Pin behavior at exact instants in LA. Policy resolves using the passed datetime's
    weekday (LA-local when LA datetime is passed)."""
    conn = _conn()
    # 2026-03-07 18:00 PT is Saturday in LA (and 2026-03-08 02:00 UTC, Sunday in UTC).
    sat_pt = datetime(2026, 3, 7, 18, 0, 0, tzinfo=LA)
    assert sat_pt.weekday() == 5
    pol = sending_policy(conn, when=sat_pt)
    assert pol["day"] == "sat"
    assert pol["weekend"] is True
    assert pol["followup"] is False

    # Just after spring-forward jump on Mar 8: 03:30 PDT (Sun) — still Sunday in LA
    after_jump = datetime(2026, 3, 8, 3, 30, 0, tzinfo=LA)
    assert after_jump.utcoffset() == timedelta(hours=-7)  # PDT
    pol_after = sending_policy(conn, when=after_jump)
    assert pol_after["day"] == "sun"
    assert pol_after["weekend"] is True

    # Just before jump: 01:30 PST on Mar 8 is still Sunday in LA
    before_jump = datetime(2026, 3, 8, 9, 30, 0, tzinfo=UTC).astimezone(LA)  # 01:30 PST
    assert before_jump.utcoffset() == timedelta(hours=-8)  # PST
    pol_before = sending_policy(conn, when=before_jump)
    assert pol_before["day"] == "sun"
    assert pol_before["weekend"] is True
    conn.close()


def test_sending_policy_dst_fall_back_boundary_pt():
    """Around 2026 fall-back (Nov 1, 2am PT falls back to 1am PST).
    Pin behavior at exact instants across the transition."""
    conn = _conn()
    # Before fall-back: 2026-11-01 00:30 PDT (still PDT, UTC-7) — Sunday
    before_fallback = datetime(2026, 11, 1, 0, 30, 0, tzinfo=LA)
    # LA ambiguous time; force PDT offset for "before fallback" by constructing from UTC
    before_fallback_pdt = datetime(2026, 11, 1, 7, 30, 0, tzinfo=UTC).astimezone(LA)  # 00:30 PDT
    assert before_fallback_pdt.utcoffset() == timedelta(hours=-7)  # PDT
    pol_before = sending_policy(conn, when=before_fallback_pdt)
    assert pol_before["day"] == "sun"
    assert pol_before["weekend"] is True

    # After fall-back: 2026-11-01 01:30 PST (PST, UTC-8) — still Sunday
    after_fallback = datetime(2026, 11, 1, 9, 30, 0, tzinfo=UTC)  # 01:30 PST
    after_fallback_la = after_fallback.astimezone(LA)
    assert after_fallback_la.utcoffset() == timedelta(hours=-8)  # PST
    pol_after = sending_policy(conn, when=after_fallback)
    assert pol_after["day"] == "sun"
    assert pol_after["weekend"] is True
    # Same instant passed as LA-aware gives same result (same weekday)
    assert sending_policy(conn, when=after_fallback_la) == pol_after

    # Friday before fall-back weekend: 2026-10-30 18:00 PT (Fri) — LA datetime
    fri_pt = datetime(2026, 10, 30, 18, 0, 0, tzinfo=LA)
    assert fri_pt.weekday() == 4
    pol_fri = sending_policy(conn, when=fri_pt)
    assert pol_fri["day"] == "fri"
    assert pol_fri["weekend"] is False
    assert pol_fri["followup"] is True
    conn.close()


# --- Weekend/holiday truth table ---

def test_weekend_followup_false_weekday_non_holiday_true():
    conn = _conn()
    # Saturday
    sat = datetime(2026, 6, 13, 12, 0, 0, tzinfo=LA)  # Saturday
    assert sat.weekday() == 5
    pol_sat = sending_policy(conn, when=sat)
    assert pol_sat["weekend"] is True
    assert pol_sat["followup"] is False
    assert pol_sat["first_touch"] is True  # default weekend first_touch=1

    # Sunday
    sun = datetime(2026, 6, 14, 12, 0, 0, tzinfo=LA)
    assert sun.weekday() == 6
    pol_sun = sending_policy(conn, when=sun)
    assert pol_sun["weekend"] is True
    assert pol_sun["followup"] is False

    # Weekday non-holiday (Wednesday)
    wed = datetime(2026, 6, 17, 12, 0, 0, tzinfo=LA)
    assert wed.weekday() == 2
    pol_wed = sending_policy(conn, when=wed)
    assert pol_wed["weekend"] is False
    assert pol_wed["holiday"] is False
    assert pol_wed["followup"] is True
    assert pol_wed["first_touch"] is True
    conn.close()


def test_holiday_christmas_2026_followup_false():
    conn = _conn(holidays="2026-12-25")
    xmas = datetime(2026, 12, 25, 12, 0, 0, tzinfo=LA)  # Friday
    assert xmas.weekday() == 4
    pol = sending_policy(conn, when=xmas)
    assert pol["holiday"] is True
    # Holiday with no per-day override applies weekend policy: followup False
    assert pol["followup"] is False
    assert pol["first_touch"] is True
    conn.close()


def test_dec_26_2026_is_saturday_weekend_rule_applies():
    """Dec 26 2026 is a Saturday. Not in holiday list -> weekend rule applies (followup False).
    This documents actual behavior: Saturday means weekend policy regardless of holiday proximity."""
    conn = _conn(holidays="2026-12-25")  # only Christmas, not the 26th
    dec26 = datetime(2026, 12, 26, 12, 0, 0, tzinfo=LA)
    assert dec26.weekday() == 5  # Saturday
    pol = sending_policy(conn, when=dec26)
    assert pol["day"] == "sat"
    assert pol["weekend"] is True
    assert pol["holiday"] is False  # not listed as holiday
    assert pol["followup"] is False   # weekend rule
    assert pol["first_touch"] is True
    conn.close()


# --- send_window_open (Chicago business-hours window) DST boundary correctness ---
# send_window_open() takes no injectable time; it reads app.clock.now_utc().
# Per card: "If sending_policy signature does not accept injectable time, document that and
# test through monkeypatched now — never weaken assertions." send_window_open has no injectable
# time, so we monkeypatch app.clock.now_utc.

def test_send_window_open_uses_chicago_local_time(monkeypatch):
    """Window 08:00-18:00 is evaluated in America/Chicago (per code)."""
    import app.clock as clock

    settings = {"send_window_start": "08:00", "send_window_end": "18:00"}
    # 14:00 UTC on a winter weekday = 08:00 CST (Chicago) -> window open (start boundary)
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 1, 7, 14, 0, 0, tzinfo=UTC))  # Wed
    assert send_window_open(settings) is True
    # 13:59:59 UTC = 07:59:59 CST -> just before window
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 1, 7, 13, 59, 59, tzinfo=UTC))
    assert send_window_open(settings) is False


def test_send_window_boundaries_shift_one_hour_across_spring_forward(monkeypatch):
    """2026 spring-forward: Mar 8 2am CT. Chicago DST starts Mar 8 2026.
    The 08:00 Chicago window boundary corresponds to 14:00 UTC before DST (CST, UTC-6)
    and 13:00 UTC after DST (CDT, UTC-5) — a shift of exactly 1 hour in UTC, not 2, not 0."""
    import app.clock as clock

    settings = {"send_window_start": "08:00", "send_window_end": "18:00"}

    # Day before spring-forward (2026-03-06, Fri, CST UTC-6): 08:00 Chicago == 14:00 UTC
    before_open_utc = datetime(2026, 3, 6, 14, 0, 0, tzinfo=UTC)
    before_closed_utc = datetime(2026, 3, 6, 13, 59, 59, tzinfo=UTC)
    assert before_open_utc.astimezone(CHICAGO).hour == 8
    assert before_open_utc.astimezone(CHICAGO).minute == 0
    assert before_open_utc.astimezone(CHICAGO).utcoffset() == timedelta(hours=-6)
    monkeypatch.setattr(clock, "now_utc", lambda: before_open_utc)
    assert send_window_open(settings) is True
    monkeypatch.setattr(clock, "now_utc", lambda: before_closed_utc)
    assert send_window_open(settings) is False

    # Day after spring-forward (2026-03-09, Mon, CDT UTC-5): 08:00 Chicago == 13:00 UTC
    after_open_utc = datetime(2026, 3, 9, 13, 0, 0, tzinfo=UTC)
    after_closed_utc = datetime(2026, 3, 9, 12, 59, 59, tzinfo=UTC)
    assert after_open_utc.astimezone(CHICAGO).hour == 8
    assert after_open_utc.astimezone(CHICAGO).minute == 0
    assert after_open_utc.astimezone(CHICAGO).utcoffset() == timedelta(hours=-5)
    monkeypatch.setattr(clock, "now_utc", lambda: after_open_utc)
    assert send_window_open(settings) is True
    monkeypatch.setattr(clock, "now_utc", lambda: after_closed_utc)
    assert send_window_open(settings) is False

    # Same Chicago wall-clock boundary maps to UTC times exactly 1 hour apart (not 0, not 2).
    utc_shift_hours = (before_open_utc.hour + before_open_utc.minute / 60) - (after_open_utc.hour + after_open_utc.minute / 60)
    assert utc_shift_hours == 1.0


def test_send_window_boundaries_shift_one_hour_across_fall_back(monkeypatch):
    """2026 fall-back: Nov 1 2am CT falls back to 1am CST.
    The 08:00 Chicago window boundary corresponds to 13:00 UTC before (CDT, UTC-5)
    and 14:00 UTC after (CST, UTC-6) — a shift of exactly 1 hour in UTC, not 2, not 0."""
    import app.clock as clock

    settings = {"send_window_start": "08:00", "send_window_end": "18:00"}

    # Day before fall-back (2026-10-30, Fri, CDT UTC-5): 08:00 Chicago == 13:00 UTC
    before_open_utc = datetime(2026, 10, 30, 13, 0, 0, tzinfo=UTC)
    before_closed_utc = datetime(2026, 10, 30, 12, 59, 59, tzinfo=UTC)
    assert before_open_utc.astimezone(CHICAGO).hour == 8
    assert before_open_utc.astimezone(CHICAGO).minute == 0
    assert before_open_utc.astimezone(CHICAGO).utcoffset() == timedelta(hours=-5)
    monkeypatch.setattr(clock, "now_utc", lambda: before_open_utc)
    assert send_window_open(settings) is True
    monkeypatch.setattr(clock, "now_utc", lambda: before_closed_utc)
    assert send_window_open(settings) is False

    # Day after fall-back (2026-11-02, Mon, CST UTC-6): 08:00 Chicago == 14:00 UTC
    after_open_utc = datetime(2026, 11, 2, 14, 0, 0, tzinfo=UTC)
    after_closed_utc = datetime(2026, 11, 2, 13, 59, 59, tzinfo=UTC)
    assert after_open_utc.astimezone(CHICAGO).hour == 8
    assert after_open_utc.astimezone(CHICAGO).minute == 0
    assert after_open_utc.astimezone(CHICAGO).utcoffset() == timedelta(hours=-6)
    monkeypatch.setattr(clock, "now_utc", lambda: after_open_utc)
    assert send_window_open(settings) is True
    monkeypatch.setattr(clock, "now_utc", lambda: after_closed_utc)
    assert send_window_open(settings) is False

    # Same Chicago wall-clock boundary maps to UTC times exactly 1 hour apart (not 0, not 2).
    utc_shift_hours = (after_open_utc.hour + after_open_utc.minute / 60) - (before_open_utc.hour + before_open_utc.minute / 60)
    assert utc_shift_hours == 1.0
