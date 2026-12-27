"""QWEN-055: enrollment step-timing regression tests (pinned clock).

Covers step delay maturity semantics:
- delay_days N => next_follow_up matures on calendar day +N (date gate), not early
- queue rows never fire early when worker tick lands seconds before scheduled_at
- naive scheduled times normalized consistently (iso_z / Z-suffixed UTC strings)
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import app.clock as clock
from app.ses import iso_z, next_claimable_id


UTC = timezone.utc


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    clock.register_clock(conn)
    conn.executescript(
        """
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE campaigns(id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE campaign_workspace_link(campaign_id INTEGER, workspace_id INTEGER);
        CREATE TABLE send_queue(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT, template_id INTEGER, sequence_id INTEGER, step_order INTEGER,
            recipient TEXT, subject TEXT, body TEXT, status TEXT, scheduled_at TEXT,
            attempts INTEGER DEFAULT 0, error TEXT, created_at TEXT, updated_at TEXT,
            logical_id TEXT, account_id INTEGER, campaign_id INTEGER
        );
        CREATE TABLE send_attempts(id INTEGER PRIMARY KEY AUTOINCREMENT, logical_id TEXT, outcome TEXT, finished_at TEXT);
        CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, recipient TEXT, status TEXT,
            created_at TEXT, opened_at TEXT, bot_open INTEGER DEFAULT 0, sequence_id INTEGER, step_order INTEGER
        );
        """
    )
    return conn


def test_queue_claim_never_fires_seconds_before_maturity():
    conn = _db()
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,step_order,created_at,updated_at)
           VALUES('D1','a@example.com','s','b','pending','2026-06-15T14:30:00Z',1,'2026-06-15T12:00:00Z','2026-06-15T12:00:00Z')"""
    )
    conn.commit()

    assert next_claimable_id(conn, "2026-06-15T14:29:59Z") is None  # 1s before
    assert next_claimable_id(conn, "2026-06-15T14:30:00Z") == 1     # exact
    assert next_claimable_id(conn, "2026-06-15T14:30:01Z") == 1     # after
    conn.close()


def test_naive_scheduled_times_normalized_as_utc_z_compare_consistently():
    # iso_z normalizes naive datetime to a Z-suffixed UTC string used by queue scheduling.
    naive = datetime(2026, 6, 15, 14, 30, 5, 123456)  # naive wall clock normalized to UTC/Z string
    scheduled = iso_z(naive)
    assert scheduled == "2026-06-15T14:30:05Z"
    # String comparison used by SQL/claim logic is consistent for same-format timestamps.
    assert "2026-06-15T14:30:04Z" < scheduled
    assert not ("2026-06-15T14:30:04Z" >= scheduled)
    assert "2026-06-15T14:30:05Z" >= scheduled

    conn = _db()
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,step_order,created_at,updated_at)
           VALUES('D1','a@example.com','s','b','pending',?,1,'2026-06-15T12:00:00Z','2026-06-15T12:00:00Z')""",
        (scheduled,),
    )
    conn.commit()
    assert next_claimable_id(conn, "2026-06-15T14:30:04Z") is None
    assert next_claimable_id(conn, "2026-06-15T14:30:05Z") == 1
    conn.close()


def test_multiday_delay_n_calendar_days_preserves_scheduled_hour():
    # delay_days=N means N calendar days later at the same scheduled wall-clock hour/min/sec.
    base = datetime(2026, 3, 6, 14, 30, 0)  # naive local/business-wall-clock timestamp
    for n in (1, 2, 3, 7):
        scheduled = iso_z(base + timedelta(days=n))
        due = datetime.fromisoformat(scheduled.replace("Z", "+00:00"))
        base_dt = base.replace(tzinfo=UTC)
        assert (due.date() - base_dt.date()).days == n
        assert (due.hour, due.minute, due.second) == (base.hour, base.minute, base.second)

        conn = _db()
        conn.execute(
            """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,step_order,created_at,updated_at)
               VALUES('D1','a@example.com','s','b','pending',?,1,'2026-03-06T12:00:00Z','2026-03-06T12:00:00Z')""",
            (scheduled,),
        )
        conn.commit()
        just_before = (due - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        at_due = due.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert next_claimable_id(conn, just_before) is None
        assert next_claimable_id(conn, at_due) == 1
        conn.close()


def test_delay_days_n_means_n_calendar_days_date_gate(monkeypatch):
    # Pin app clock so clockts() (SQL) is deterministic. delay_days is applied as calendar-day delta.
    fixed = datetime(2026, 3, 8, 9, 15, 30)  # US DST spring-forward day (naive UTC in clock)
    monkeypatch.setattr(clock, "clock_override", fixed)
    conn = _db()

    for n in (1, 2, 3, 7):
        next_follow_up = (fixed + timedelta(days=n)).date().isoformat()
        # calendar-day delta is exactly N (no DST-hour drift)
        assert (datetime.fromisoformat(next_follow_up).date() - fixed.date()).days == n

        conn.execute("DELETE FROM settings")
        conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('nf', ?, '')", (next_follow_up,))

        # Seconds before calendar maturity (previous day, late wall clock) -> not due.
        monkeypatch.setattr(clock, "clock_override", datetime(fixed.year, fixed.month, fixed.day, 23, 59, 59) + timedelta(days=n - 1))
        due_prev = conn.execute(
            "SELECT (SELECT value FROM settings WHERE key='nf') <= substr(clockts(),1,10)"
        ).fetchone()[0]
        assert due_prev == 0, (n, next_follow_up, clock.now_utc())

        # At calendar maturity (midnight instant by clock) -> due.
        monkeypatch.setattr(clock, "clock_override", datetime(fixed.year, fixed.month, fixed.day, 0, 0, 0) + timedelta(days=n))
        due_on = conn.execute(
            "SELECT (SELECT value FROM settings WHERE key='nf') <= substr(clockts(),1,10)"
        ).fetchone()[0]
        assert due_on == 1, (n, next_follow_up, clock.now_utc())

    conn.close()
    monkeypatch.setattr(clock, "clock_override", None)


def test_delay_across_dst_spring_forward_remains_calendar_day(monkeypatch):
    # 2026-03-08 is US spring-forward; a +1 day delay from 2026-03-07 must mature on 2026-03-08 (calendar day),
    # not be skipped or require 24 local hours of wall-clock arithmetic.
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 3, 7, 18, 0, 0))
    conn = _db()
    next_follow_up = (clock.now_utc() + timedelta(days=1)).date().isoformat()
    assert next_follow_up == "2026-03-08"

    monkeypatch.setattr(clock, "clock_override", datetime(2026, 3, 7, 23, 59, 59))
    assert conn.execute("SELECT ? <= substr(clockts(),1,10)", (next_follow_up,)).fetchone()[0] == 0
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 3, 8, 0, 0, 0))
    assert conn.execute("SELECT ? <= substr(clockts(),1,10)", (next_follow_up,)).fetchone()[0] == 1
    conn.close()
    monkeypatch.setattr(clock, "clock_override", None)
