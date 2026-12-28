import os
import sqlite3
from datetime import datetime, timedelta

from app import clock, ses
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
    # sender_capacity_used_today() joins against send_attempts; create minimal table
    # so the real capacity query executes (synthetic fixture, no product code change).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS send_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_account_id INTEGER,
            started_at TEXT,
            finished_at TEXT,
            outcome TEXT,
            provider_message_id TEXT
        )"""
    )
    conn.commit()
    conn.close()
    return str(odb), str(fdb)


def _db(odb):
    conn = sqlite3.connect(odb)
    conn.row_factory = sqlite3.Row
    ses.ensure_sender_accounts(conn, {})
    conn.execute(
        """CREATE TABLE IF NOT EXISTS send_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_account_id INTEGER,
            started_at TEXT,
            finished_at TEXT,
            outcome TEXT,
            provider_message_id TEXT
        )"""
    )
    return conn


def _add_sender(conn, *, sid, email, daily_limit=40, warmup=1, ramp_start="2026-01-01", provider="smtp", enabled=1, password="pw"):
    conn.execute(
        """INSERT INTO sender_accounts
           (id,label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,warmup_enabled,ramp_start,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"S{sid}", email, "S", email, password, "", daily_limit, enabled, warmup, ramp_start, provider, "2026-01-01T00:00:00Z"),
    )
    conn.commit()


def _sent(conn, *, sid, n, when_iso):
    for i in range(n):
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES(?,?,?,?,?,?,?)",
            (f"D{sid}-{i}", f"lead{i}@example.com", "s", "b", "sent", sid, when_iso),
        )
    conn.commit()


def test_ramp_boundaries_day0_day1_exactly_at_cap_one_over_cap(tmp_path, monkeypatch):
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        # Pinned clock: 2026-01-15 => day 0 when ramp_start is 2026-01-15, day 1 when 2026-01-14.
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        day0 = {"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-15", "created_at": "2026-01-15"}
        day1 = {"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-14", "created_at": "2026-01-14"}
        assert ses.effective_daily_cap(day0) == 8   # day 0 boundary
        assert ses.effective_daily_cap(day1) == 12  # day 1 boundary

        # Exactly-at-cap / one-over-cap ramp boundary against the hard limit (40).
        # formula: 8 + days*4 => day 7 = 36, day 8 = 40 (exactly at hard cap), day 9 formula 44 but capped to 40.
        day7 = {"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-08", "created_at": "2026-01-08"}
        day8 = {"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-07", "created_at": "2026-01-07"}
        day9 = {"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-06", "created_at": "2026-01-06"}
        assert ses.effective_daily_cap(day7) == 36
        assert ses.effective_daily_cap(day8) == 40  # exactly at cap
        assert ses.effective_daily_cap(day9) == 40  # one-over-cap formula, clamped to hard limit

        # Send-decision boundary: pick_sender allows when sent == cap-1, refuses when sent == cap (exactly at cap).
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=40, warmup=1, ramp_start="2026-01-15")  # cap 8 today
        today = "2026-01-15T12:00:00Z"  # inside pinned Chicago business day
        _sent(conn, sid=1, n=7, when_iso=today)
        picked = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked is not None and int(picked["id"]) == 1  # 7 < 8 => allowed

        _sent(conn, sid=1, n=1, when_iso=today)  # now exactly at cap (8)
        picked_at_cap = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked_at_cap is None  # exactly at cap => refused

        _sent(conn, sid=1, n=1, when_iso=today)  # one over cap (9)
        picked_over = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked_over is None
        conn.close()
    finally:
        clock.clock_override = old


def test_warmup_disabled_senders_never_capped_by_ramp(tmp_path, monkeypatch):
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        # Even on "day 0" by date, warmup-disabled uses the configured limit (no ramp cap).
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        acct = {"daily_limit": 40, "warmup_enabled": 0, "ramp_start": "2026-01-15", "created_at": "2026-01-15"}
        assert ses.effective_daily_cap(acct) == 40

        # Explicit higher limit also passes through untouched.
        acct2 = {"daily_limit": 200, "warmup_enabled": 0, "ramp_start": "2020-01-01", "created_at": "2020-01-01"}
        assert ses.effective_daily_cap(acct2) == 200

        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=200, warmup=0, ramp_start="2026-01-15")
        # daily budget reflects full limit (not ramped); global limit does not clamp below it here.
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 200
        # Decision path: sender with 50 sends today is still under 200 cap.
        _sent(conn, sid=1, n=50, when_iso="2026-01-15T12:00:00Z")
        picked = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked is not None and int(picked["id"]) == 1
        conn.close()
    finally:
        clock.clock_override = old


def test_multiple_senders_capacity_is_per_sender_isolated_but_budget_aggregated(tmp_path, monkeypatch):
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        conn = _db(odb)
        # Two warmup senders, same workspace DB, different ramp ages/caps.
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=100, warmup=1, ramp_start="2026-01-15")  # day 0 => 8
        _add_sender(conn, sid=2, email="b@example.com", daily_limit=100, warmup=1, ramp_start="2026-01-13")  # day 2 => 16
        conn.execute("UPDATE sender_accounts SET created_at='2026-01-01T00:00:00Z'")
        conn.commit()

        cap1 = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-15", "created_at": "2026-01-01"})
        cap2 = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-13", "created_at": "2026-01-01"})
        assert (cap1, cap2) == (8, 16)

        # Budget is AGGREGATED across senders (workspace total).
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 24
        # Global limit clamps the aggregated total.
        assert ses.daily_send_budget(conn, {"daily_limit": "10"}) == 10

        # Enforcement is PER-SENDER isolated: fill sender 1 to its cap; sender 2 remains selectable.
        _sent(conn, sid=1, n=8, when_iso="2026-01-15T12:00:00Z")  # sender 1 exactly at cap
        picked = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked is not None
        assert int(picked["id"]) == 2  # sender 1 isolated/full, sender 2 still has capacity

        # Fill sender 2 as well => no sender selectable, even though aggregate budget number was 24.
        _sent(conn, sid=2, n=16, when_iso="2026-01-15T12:00:00Z")
        picked_none = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked_none is None
        conn.close()
    finally:
        clock.clock_override = old


def test_capacity_decision_time_vs_display_time_consistency(tmp_path, monkeypatch):
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        # Pin clock so "today" and ramp math are deterministic (no wall-time dependence).
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)  # 2026-01-15 12:00:00 CST
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=100, warmup=1, ramp_start="2026-01-10")  # day 5 => 28
        _add_sender(conn, sid=2, email="b@example.com", daily_limit=100, warmup=0, ramp_start="2026-01-10")  # disabled warmup => 100
        conn.commit()

        # "Display/diagnostic" capacity number (daily_send_budget per ses.py contract) uses effective_daily_cap sum.
        expected_display_cap = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-10", "created_at": "2026-01-01"}) + \
            ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 0, "ramp_start": "2026-01-10", "created_at": "2026-01-01"})
        assert expected_display_cap == 28 + 100
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == expected_display_cap

        # Decision-time usage count uses the same clock/bounds as capacity accounting.
        # A send at 12:00:00Z on the pinned business day counts; one before the local-day bound does not.
        _sent(conn, sid=1, n=3, when_iso="2026-01-15T12:00:00Z")  # counts (today)
        _sent(conn, sid=1, n=2, when_iso="2026-01-14T12:00:00Z")  # previous day, must not count
        assert ses.account_sent_today(conn, 1) == 3
        assert ses.sender_capacity_used_today(conn, 1) == 3

        # pick_sender (decision) sees the same remaining capacity: cap 28, used 3 => still selectable.
        picked = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked is not None
        # sender 2 has 0 used and cap 100, so it is the least-loaded / chosen.
        assert int(picked["id"]) == 2

        # Move clock forward one day: ramp cap grows (day 6 => 32) and "today" window moves,
        # so yesterday's counted sends fall out of today's usage. Both display and decision agree.
        clock.clock_override = datetime(2026, 1, 16, 18, 0, 0)
        assert ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-10", "created_at": "2026-01-01"}) == 32
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 32 + 100
        # the 2026-01-15 sends are now "yesterday" relative to pinned clock -> not counted today
        assert ses.account_sent_today(conn, 1) == 0
        picked_next = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked_next is not None
        conn.close()
    finally:
        clock.clock_override = old
