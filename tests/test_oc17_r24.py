import sqlite3
from datetime import datetime, timezone

import pytest

import app.clock as clock
import app.ses as ses
from app.outreach import init_outreach_db


def _env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    init_outreach_db()
    conn = sqlite3.connect(str(odb))
    conn.row_factory = sqlite3.Row
    ses.ensure_sender_accounts(conn, {})
    # match existing warmup fixtures: capacity query joins send_attempts
    conn.execute(
        """CREATE TABLE IF NOT EXISTS send_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER NOT NULL DEFAULT 0,
            correlation_id TEXT NOT NULL DEFAULT '',
            attempt_n INTEGER NOT NULL DEFAULT 1,
            recipient TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            finished_at TEXT,
            outcome TEXT NOT NULL DEFAULT '',
            provider_message_id TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            logical_id TEXT,
            sender_account_id INTEGER
        )"""
    )
    conn.commit()
    conn.close()
    return str(odb)


def _db(odb):
    conn = sqlite3.connect(odb)
    conn.row_factory = sqlite3.Row
    return conn


def _add_sender(conn, *, sid, email, daily_limit=40, warmup=1, ramp_start="2026-01-01", provider="smtp", enabled=1, password="pw"):
    conn.execute(
        """INSERT INTO sender_accounts
           (id,label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,warmup_enabled,ramp_start,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"S{sid}", email, "S", email, password, "", daily_limit, enabled, warmup, ramp_start, provider, "2026-01-01T00:00:00Z"),
    )
    conn.commit()


def test_effective_daily_cap_ramp_precedence_and_edges(monkeypatch):
    """ramp_start takes precedence over created_at; malformed start falls back to day-0; future clamps to day-0;
    explicit zero daily_limit stays zero even when warmup is enabled and ramp is mature."""
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)  # UTC date = 2026-01-11
        # ramp_start wins over created_at (created_at would imply day 10 => 48, ramp_start implies day 0 => 8)
        assert ses.effective_daily_cap(
            {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-11", "created_at": "2026-01-01"}
        ) == 8
        # created_at used only when ramp_start empty
        assert ses.effective_daily_cap(
            {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "", "created_at": "2026-01-09"}
        ) == 16  # day 2
        # malformed ramp_start => exception path => days 0 => 8 (not crash)
        assert ses.effective_daily_cap(
            {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "bad-date", "created_at": "2026-01-01"}
        ) == 8
        # future ramp_start => negative days clamped to 0 => 8
        assert ses.effective_daily_cap(
            {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2099-01-01", "created_at": "2026-01-01"}
        ) == 8
        # explicit zero limit remains zero even with warmup enabled/mature (operator-disabled volume)
        assert ses.effective_daily_cap(
            {"daily_limit": 0, "warmup_enabled": 1, "ramp_start": "2020-01-01", "created_at": "2020-01-01"}
        ) == 0
        # missing daily_limit defaults to 40 then ramp applies (day 10 => 48 but capped by 40)
        assert ses.effective_daily_cap(
            {"daily_limit": None, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}
        ) == 40
    finally:
        clock.clock_override = old


def test_effective_daily_cap_small_limit_and_plateau(monkeypatch):
    """When daily_limit is below the ramp floor, cap is the limit (never inflated). Ramp plateaus at limit."""
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
        # limit smaller than day-0 ramp floor (8) => clamped to limit
        assert ses.effective_daily_cap(
            {"daily_limit": 5, "warmup_enabled": 1, "ramp_start": "2026-01-11", "created_at": "2026-01-11"}
        ) == 5
        # plateau: once formula exceeds limit, stays at limit
        day7 = {"daily_limit": 30, "warmup_enabled": 1, "ramp_start": "2026-01-04", "created_at": "2026-01-04"}  # 7 days => 36
        day6 = {"daily_limit": 30, "warmup_enabled": 1, "ramp_start": "2026-01-05", "created_at": "2026-01-05"}  # 6 days => 32
        day5 = {"daily_limit": 30, "warmup_enabled": 1, "ramp_start": "2026-01-06", "created_at": "2026-01-06"}  # 5 days => 28
        assert ses.effective_daily_cap(day5) == 28
        assert ses.effective_daily_cap(day6) == 30  # would be 32, capped at 30
        assert ses.effective_daily_cap(day7) == 30  # plateau
        # missing warmup_enabled key is a hard error (actual behavior pinned)
        with pytest.raises(KeyError):
            ses.effective_daily_cap({"daily_limit": 40})
    finally:
        clock.clock_override = old


def test_account_sent_today_business_day_window_boundaries(tmp_path, monkeypatch):
    """account_sent_today counts sent_messages in [business_day_start, business_day_end) (Chicago bounds),
    so start is included and end is excluded; out-of-window rows do not count."""
    odb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        # Pin to 2026-01-15 12:00:00 CST (18:00:00 UTC). Chicago business day start is 2026-01-15 06:00:00Z.
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=100, warmup=0, ramp_start="2026-01-01")
        # exactly at start boundary -> counted
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D1','r1@e.com','s','b','sent',1,'2026-01-15T06:00:00Z')")
        # inside window -> counted
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D2','r2@e.com','s','b','sent',1,'2026-01-15T12:00:00Z')")
        # exactly at end boundary (next day start) -> NOT counted (< end)
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D3','r3@e.com','s','b','sent',1,'2026-01-16T06:00:00Z')")
        # before start -> NOT counted
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D4','r4@e.com','s','b','sent',1,'2026-01-15T05:59:59Z')")
        # non-sent status is not counted by the legacy query
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D5','r5@e.com','s','b','failed',1,'2026-01-15T12:00:00Z')")
        conn.commit()

        assert ses.account_sent_today(conn, 1) == 2
        assert ses.sender_capacity_used_today(conn, 1) == 2
        conn.close()
    finally:
        clock.clock_override = old


def test_account_sent_today_null_sender_attribution_only_for_account1(tmp_path, monkeypatch):
    """Legacy sent_messages rows with NULL sender_account_id are attributed to account 1 only (never to account 2)."""
    odb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=100, warmup=0, ramp_start="2026-01-01")
        _add_sender(conn, sid=2, email="b@example.com", daily_limit=100, warmup=0, ramp_start="2026-01-01")
        # legacy rows with no sender attribution
        for i in range(3):
            conn.execute(
                "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (f"N{i}", f"n{i}@e.com", "s", "b", "sent", None, "2026-01-15T12:00:00Z"),
            )
        # explicit row for account 2
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D2','d2@e.com','s','b','sent',2,'2026-01-15T12:00:00Z')"
        )
        conn.commit()

        assert ses.account_sent_today(conn, 1) == 3  # inherits NULL-attributed legacy rows
        assert ses.account_sent_today(conn, 2) == 1  # only its own explicit row
        conn.close()
    finally:
        clock.clock_override = old


def test_sender_capacity_counts_inflight_attempt_not_finished_failed(tmp_path, monkeypatch):
    """Capacity reservation semantics: an unfinished (in-flight) attempt counts; a finished non-accepted
    (e.g. pre_submission_error) does not. Accepted counts. Dedup: legacy sent_message matching an accepted
    attempt's provider_message_id is not double-counted, but legacy rows with NULL provider_message_id are."""
    odb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=100, warmup=0, ramp_start="2026-01-01")

        # in-flight attempt (finished_at NULL, outcome empty) -> reserves capacity
        conn.execute(
            "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,provider_message_id,sender_account_id) VALUES(1,'c1',1,'r@e.com','2026-01-15T12:00:00Z',NULL,'','',1)"
        )
        # finished failed attempt -> does NOT count
        conn.execute(
            "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,provider_message_id,sender_account_id) VALUES(2,'c2',1,'r@e.com','2026-01-15T12:05:00Z','2026-01-15T12:05:01Z','pre_submission_error','',1)"
        )
        # accepted attempt -> counts
        conn.execute(
            "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,provider_message_id,sender_account_id) VALUES(3,'c3',1,'r@e.com','2026-01-15T12:10:00Z','2026-01-15T12:10:01Z','accepted','pm-acc',1)"
        )
        # legacy sent_message whose provider_message_id matches the accepted attempt -> NOT double-counted
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at,provider_message_id) VALUES('D1','r@e.com','s','b','sent',1,'2026-01-15T12:10:00Z','pm-acc')"
        )
        # legacy sent_message with no provider_message_id (default '') -> counted as legacy (no dedup key)
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES('D2','r2@e.com','s','b','sent',1,'2026-01-15T12:20:00Z')"
        )
        conn.commit()

        # expected: 1 (in-flight) + 1 (accepted attempt) + 1 (legacy empty pmid) = 3
        assert ses.sender_capacity_used_today(conn, 1) == 3
        assert ses.account_sent_today(conn, 1) == 3
        conn.close()
    finally:
        clock.clock_override = old

