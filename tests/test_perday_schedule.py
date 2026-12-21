"""Per-day-of-week schedule overrides + holiday calendar (spec phase 6 expansion)."""
import sqlite3
from datetime import datetime
from app.ses import sending_policy


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    return conn


def test_per_day_overrides_group_default():
    conn = _conn()
    # monday: weekday group allows followups, but explicit monday override blocks them
    conn.execute("INSERT INTO settings VALUES('sched_mon_followup','0')")
    monday = datetime(2026, 12, 21)  # a monday
    pol = sending_policy(conn, when=monday)
    assert pol["first_touch"] is True
    assert pol["followup"] is False
    # tuesday unaffected — group default applies
    tuesday = datetime(2026, 12, 22)
    pol2 = sending_policy(conn, when=tuesday)
    assert pol2["followup"] is True
    conn.close()


def test_holiday_uses_weekend_policy():
    conn = _conn()
    # dec 25 2026 is a friday — followups normally on. holiday forces weekend policy (off).
    conn.execute("INSERT INTO settings VALUES('sched_holidays','2026-12-25')")
    christmas = datetime(2026, 12, 25)
    pol = sending_policy(conn, when=christmas)
    assert pol["weekend"] is False  # structurally friday
    assert pol["first_touch"] is True
    assert pol["followup"] is False  # weekend policy
    conn.close()


def test_holiday_per_day_override_wins():
    conn = _conn()
    conn.execute("INSERT INTO settings VALUES('sched_holidays','2026-12-25')")
    conn.execute("INSERT INTO settings VALUES('sched_fri_followup','1')")
    pol = sending_policy(conn, when=datetime(2026, 12, 25))
    assert pol["followup"] is True  # explicit operator override beats holiday default
    conn.close()


def test_empty_override_falls_back():
    conn = _conn()
    conn.execute("INSERT INTO settings VALUES('sched_sat_followup','')")
    sat = datetime(2026, 12, 26)
    pol = sending_policy(conn, when=sat)
    assert pol["followup"] is False  # weekend default, not overridden by empty
    conn.close()
