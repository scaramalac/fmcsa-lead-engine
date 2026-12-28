"""QWEN-027: holiday-calendar + weekend-policy regression tests for sending_policy.

Pinned-clock determinism only (injectable `when` / monkeypatched clock). No wall-clock.
"""
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from app import ses


LA = ZoneInfo("America/Los_Angeles")
UTC = ZoneInfo("UTC")


def _conn(**settings):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for k, v in settings.items():
        conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?, ?, '')", (k, str(v)))
    return conn


def test_christmas_holiday_follows_weekend_policy_defaults():
    # 2026-12-25 is a Friday (weekday) but configured as holiday -> weekend policy applies.
    conn = _conn(sched_holidays="2026-12-25")
    when = datetime(2026, 12, 25, 10, 0, 0, tzinfo=LA)
    pol = ses.sending_policy(conn, when=when)
    assert pol["day"] == "fri"
    assert pol["holiday"] is True
    assert pol["weekend"] is False
    assert pol["first_touch"] is True
    assert pol["followup"] is False
    conn.close()


def test_thanksgiving_holiday_blocks_followups_allows_first_touch():
    # 2026-11-26 (Thanksgiving, 4th Thu of Nov 2026) is a weekday holiday.
    conn = _conn(sched_holidays="2026-11-26")
    when = datetime(2026, 11, 26, 9, 30, 0, tzinfo=LA)
    pol = ses.sending_policy(conn, when=when)
    assert pol["day"] == "thu"
    assert pol["holiday"] is True
    assert pol["first_touch"] is True
    assert pol["followup"] is False
    conn.close()


def test_july4_holiday_follows_weekend_policy_defaults():
    # 2026-07-04 is a Saturday; also marked as holiday. Weekend+holiday => blocked followups.
    conn = _conn(sched_holidays="2026-07-04")
    when = datetime(2026, 7, 4, 8, 0, 0, tzinfo=LA)
    pol = ses.sending_policy(conn, when=when)
    assert pol["day"] == "sat"
    assert pol["weekend"] is True
    assert pol["holiday"] is True
    assert pol["first_touch"] is True
    assert pol["followup"] is False
    conn.close()


def test_holiday_respects_configured_first_touch_allowed():
    # Operator can allow first touches on holiday/weekend (default) or disable explicitly.
    conn = _conn(sched_holidays="2026-12-25", sched_we_first_touch="1", sched_we_followup="0")
    pol = ses.sending_policy(conn, when=datetime(2026, 12, 25, 12, 0, 0, tzinfo=LA))
    assert pol["holiday"] is True
    assert pol["first_touch"] is True
    assert pol["followup"] is False
    conn.close()


def test_holiday_first_touch_can_be_disabled_by_config():
    conn = _conn(sched_holidays="2026-07-04", sched_we_first_touch="0", sched_we_followup="0")
    pol = ses.sending_policy(conn, when=datetime(2026, 7, 4, 12, 0, 0, tzinfo=LA))
    assert pol["holiday"] is True
    assert pol["first_touch"] is False
    assert pol["followup"] is False
    conn.close()


def test_per_day_override_wins_over_holiday():
    # Per-day override takes precedence over holiday/weekend fallback.
    conn = _conn(sched_holidays="2026-12-25", sched_fri_followup="1", sched_fri_first_touch="1")
    pol = ses.sending_policy(conn, when=datetime(2026, 12, 25, 12, 0, 0, tzinfo=LA))
    assert pol["holiday"] is True
    assert pol["day"] == "fri"
    assert pol["first_touch"] is True
    assert pol["followup"] is True
    conn.close()


def test_weekend_sat_sun_default_behavior():
    conn = _conn()
    sat = ses.sending_policy(conn, when=datetime(2026, 12, 19, 9, 0, 0, tzinfo=LA))  # Sat
    sun = ses.sending_policy(conn, when=datetime(2026, 12, 20, 9, 0, 0, tzinfo=LA))  # Sun
    assert sat["day"] == "sat" and sat["weekend"] is True
    assert sun["day"] == "sun" and sun["weekend"] is True
    assert sat["first_touch"] is True and sat["followup"] is False
    assert sun["first_touch"] is True and sun["followup"] is False
    assert sat["holiday"] is False and sun["holiday"] is False
    conn.close()


def test_weekday_non_holiday_default_behavior():
    conn = _conn(sched_holidays="2026-12-25")
    mon = ses.sending_policy(conn, when=datetime(2026, 12, 21, 9, 0, 0, tzinfo=LA))
    assert mon["day"] == "mon"
    assert mon["weekend"] is False
    assert mon["holiday"] is False
    assert mon["first_touch"] is True
    assert mon["followup"] is True
    conn.close()


def test_holiday_calendar_multi_date_list():
    conn = _conn(sched_holidays="2026-07-04,2026-11-26,2026-12-25")
    xmas = ses.sending_policy(conn, when=datetime(2026, 12, 25, 7, 0, 0, tzinfo=LA))
    tday = ses.sending_policy(conn, when=datetime(2026, 11, 26, 7, 0, 0, tzinfo=LA))
    jul4 = ses.sending_policy(conn, when=datetime(2026, 7, 4, 7, 0, 0, tzinfo=LA))
    assert xmas["holiday"] is True and xmas["followup"] is False
    assert tday["holiday"] is True and tday["followup"] is False
    assert jul4["holiday"] is True and jul4["followup"] is False
    conn.close()


def test_pinned_clock_determinism_when_none_uses_pt_now(monkeypatch):
    # when=None path must be deterministic under a pinned clock (no wall-clock).
    conn = _conn(sched_holidays="2026-12-25")

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            # 2026-12-25 10:00:00 PT (holiday)
            dt = datetime(2026, 12, 25, 10, 0, 0, tzinfo=LA)
            if tz is None:
                return dt.replace(tzinfo=None)
            return dt.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 25, 18, 0, 0)

    monkeypatch.setattr(ses, "datetime", FixedDateTime)
    pol = ses.sending_policy(conn, when=None)
    assert pol["day"] == "fri"
    assert pol["holiday"] is True
    assert pol["first_touch"] is True
    assert pol["followup"] is False
    conn.close()
