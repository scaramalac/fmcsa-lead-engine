"""Round-26 OC-10 adversarial proofs: daily budget and pacing.

Surface: daily_send_budget, hourly pacing, pace_cap math.
Proves hour-by-hour spreading matches configured window, boundary hours
inclusive/exclusive correctness, zero-budget means zero sends, budget
changes mid-day apply without double-counting.

Synthetic fixtures only. No network / no real sends.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

import app.clock as clock
import app.ses as ses


UTC = timezone.utc


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # minimal schema used by daily_send_budget / sends_this_hour
    conn.executescript(
        """
        CREATE TABLE sender_accounts(
            id INTEGER PRIMARY KEY,
            sender_email TEXT,
            enabled INTEGER DEFAULT 1,
            daily_limit INTEGER DEFAULT 40,
            warmup_enabled INTEGER DEFAULT 0,
            ramp_start TEXT,
            created_at TEXT,
            provider TEXT DEFAULT 'smtp',
            app_password TEXT DEFAULT 'pw'
        );
        CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            status TEXT,
            sender_account_id INTEGER,
            created_at TEXT
        );
        CREATE TABLE send_attempts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_account_id INTEGER,
            started_at TEXT,
            finished_at TEXT,
            outcome TEXT,
            provider_message_id TEXT
        );
        """
    )
    return conn


def _add_sender(conn, *, sid, email, daily_limit=40, warmup=0, ramp_start="2026-01-01", enabled=1):
    conn.execute(
        """INSERT INTO sender_accounts(id,sender_email,enabled,daily_limit,warmup_enabled,ramp_start,created_at,provider,app_password)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (sid, email, enabled, daily_limit, warmup, ramp_start, "2026-01-01T00:00:00Z", "smtp", "pw"),
    )
    conn.commit()


def _add_sent(conn, *, sid=1, n=1, when_iso="2026-06-15T12:00:00Z", status="sent"):
    for i in range(n):
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,sender_account_id,created_at) VALUES(?,?,?,?,?,?,?)",
            (f"D{i}", f"l{i}@example.com", "s", "b", status, sid, when_iso),
        )
    conn.commit()


# ---------------- daily_send_budget ----------------

def test_daily_send_budget_zero_when_no_enabled_accounts():
    conn = _db()
    # no rows at all
    assert ses.daily_send_budget(conn, {"daily_limit": "200"}) == 0
    # disabled account does not count
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=100, enabled=0)
    assert ses.daily_send_budget(conn, {"daily_limit": "200"}) == 0


def test_daily_send_budget_explicit_global_zero_means_zero():
    conn = _db()
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=100, enabled=1)
    # explicit zero global limit => zero authorized sends (parse_daily_limit semantics)
    assert ses.daily_send_budget(conn, {"daily_limit": "0"}) == 0
    assert ses.daily_send_budget(conn, {"daily_limit": 0}) == 0


def test_daily_send_budget_missing_global_uses_default_and_caps_by_sender_sum():
    conn = _db()
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=10, enabled=1)
    _add_sender(conn, sid=2, email="b@x.com", daily_limit=5, enabled=1)
    # missing daily_limit -> default 20; sender sum 15 < 20 => 15
    assert ses.daily_send_budget(conn, {}) == 15
    # global smaller than sum caps
    assert ses.daily_send_budget(conn, {"daily_limit": "12"}) == 12
    # global larger than sum returns sum
    assert ses.daily_send_budget(conn, {"daily_limit": "100"}) == 15


def test_daily_send_budget_warmup_effective_cap_used(monkeypatch):
    conn = _db()
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=200, warmup=1, ramp_start="2026-01-10", enabled=1)
    old = clock.clock_override
    try:
        # day 5 from 2026-01-10 => 8 + 5*4 = 28
        clock.clock_override = datetime(2026, 1, 15, 12, 0, 0)
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 28
        # audit-corrected contract: the ramp advances at the CHICAGO day boundary, not UTC.
        # 2026-01-16 07:00Z = 01:00 CST Jan 16 — business day 6 => cap 32.
        clock.clock_override = datetime(2026, 1, 16, 7, 0, 0)
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 32
    finally:
        clock.clock_override = old


def test_daily_send_budget_explicit_zero_sender_limit_counts_as_zero():
    conn = _db()
    # effective_daily_cap: explicit 0 => 0 (disabled sender volume)
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=0, warmup=0, enabled=1)
    _add_sender(conn, sid=2, email="b@x.com", daily_limit=30, warmup=0, enabled=1)
    assert ses.daily_send_budget(conn, {"daily_limit": "100"}) == 30


# ---------------- hourly_send_budget / spreading ----------------

def _settings(start="08:00", end="18:00"):
    return {"send_window_start": start, "send_window_end": end}


def test_hourly_budget_spreads_full_day_and_sums_to_total_when_no_sends():
    # Proves hour-by-hour spreading across configured window (08:00-18:00 inclusive = 11 hours).
    # Implementation: base = total*weight/total_weight; catchup = remaining/hours_left;
    # result = max(1, int(max(base, min(catchup, base*3)))). We pin actual math.
    total = 92
    settings = _settings("08:00", "18:00")
    hours = list(range(8, 19))  # inclusive per implementation (range sh..eh+1)
    budgets = []
    for h in hours:
        b = ses.hourly_send_budget(settings, total, sent_today_count=0, now=datetime(2026, 6, 15, h, 0, 0, tzinfo=UTC))
        budgets.append(b)
    assert len(budgets) == 11
    assert all(b >= 1 for b in budgets)
    assert all(b <= total for b in budgets)
    by_hour = dict(zip(hours, budgets))
    # peak engagement hours (9,10) have higher base weight than early edge (8)
    assert by_hour[9] >= by_hour[8]
    assert by_hour[10] >= by_hour[8]
    # late-day hours may rise due to catch-up (remaining/hours_left), which prevents starvation;
    # pin actual values for a representative case to prove spreading math is deterministic.
    total_weight = sum(ses.HOUR_WEIGHTS.get(h, 0.6) for h in hours)
    for h, b in by_hour.items():
        base = total * ses.HOUR_WEIGHTS.get(h, 0.6) / total_weight
        hours_left = len([x for x in hours if x >= h])
        catchup = total / hours_left  # sent_today_count==0
        expected = max(1, int(max(base, min(catchup, base * 3))))
        assert b == expected, (h, b, expected)
    # sum is sufficient to cover total (no starvation from under-allocation)
    assert sum(budgets) >= total
    # but capped by base*3 per-hour rule so not unbounded
    assert sum(budgets) <= total * 3


def test_hourly_budget_boundary_hours_inclusive():
    # Implementation uses range(sh, eh+1) => both start and end hours are in-window (app/ses.py:3413-3424).
    settings = _settings("08:00", "18:00")
    total = 100
    at_start = ses.hourly_send_budget(settings, total, 0, now=datetime(2026, 6, 15, 8, 0, 0, tzinfo=UTC))
    at_end = ses.hourly_send_budget(settings, total, 0, now=datetime(2026, 6, 15, 18, 0, 0, tzinfo=UTC))
    before_start = ses.hourly_send_budget(settings, total, 0, now=datetime(2026, 6, 15, 7, 0, 0, tzinfo=UTC))
    after_end = ses.hourly_send_budget(settings, total, 0, now=datetime(2026, 6, 15, 19, 0, 0, tzinfo=UTC))
    assert at_start >= 1
    assert at_end >= 1
    # outside window: hour not in weight table => uses default weight 0.6; function still returns >=1.
    # (Actual send-window enforcement is separate from hourly_send_budget.)
    assert before_start >= 1
    assert after_end >= 1
    # end hour is included and is the last hour (hours_left=1) => catchup = remaining.
    # base for hour 18 (default weight 0.6) is small, but catchup drives the result.
    at_end_remaining_50 = ses.hourly_send_budget(settings, 100, sent_today_count=50, now=datetime(2026, 6, 15, 18, 30, 0, tzinfo=UTC))
    base_18 = 100 * 0.6 / sum(ses.HOUR_WEIGHTS.get(h, 0.6) for h in range(8, 19))
    assert at_end_remaining_50 == max(1, int(max(base_18, min(50 / 1, base_18 * 3))))  # == int(base_18*3) cap applies
    assert at_end_remaining_50 >= 18  # proves meaningful catchup (not starved to 1)


def test_hourly_budget_catchup_prevents_late_day_starvation():
    settings = _settings("08:00", "18:00")
    total = 100
    # no sends until 16:00: remaining 100 over hours_left (16,17,18)=3 => catchup ~33.3
    b16 = ses.hourly_send_budget(settings, total, sent_today_count=0, now=datetime(2026, 6, 15, 16, 0, 0, tzinfo=UTC))
    b17 = ses.hourly_send_budget(settings, total, sent_today_count=0, now=datetime(2026, 6, 15, 17, 0, 0, tzinfo=UTC))
    b18 = ses.hourly_send_budget(settings, total, sent_today_count=0, now=datetime(2026, 6, 15, 18, 0, 0, tzinfo=UTC))
    hours = list(range(8, 19))
    total_weight = sum(ses.HOUR_WEIGHTS.get(h, 0.6) for h in hours)
    # pin actual deterministic math (base/catchup/base*3 cap) per app/ses.py:3407-3437
    for h, got in ((16, b16), (17, b17), (18, b18)):
        base = total * ses.HOUR_WEIGHTS.get(h, 0.6) / total_weight
        hours_left = len([x for x in hours if x >= h])
        catchup = total / hours_left
        expected = max(1, int(max(base, min(catchup, base * 3))))
        assert got == expected
    # catchup dominates over small base weights late day (16:0.7,17:0.5,18:default 0.6)
    assert b16 >= 20
    assert b17 >= 15  # base*3 cap binds (5.03*3 => 15) even though catchup allows 50
    assert b18 == 18  # catchup would allow 100, but min(catchup, base*3) caps to 18


def test_hourly_budget_respects_already_sent_midday_no_double_count():
    settings = _settings("08:00", "18:00")
    total = 100
    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    # no sends yet
    b0 = ses.hourly_send_budget(settings, total, sent_today_count=0, now=now)
    # half already sent => remaining 50, hours_left includes 12..18 = 7 hours
    b50 = ses.hourly_send_budget(settings, total, sent_today_count=50, now=now)
    # all sent => remaining 0, catchup 0, base still computed but result is max(base, min(0, base*3)) == max(base,0)==base
    b100 = ses.hourly_send_budget(settings, total, sent_today_count=100, now=now)
    assert b50 <= b0
    # when fully spent, budget should not inflate above base (no catchup); proves no double-count resurrection
    base_12 = total * ses.HOUR_WEIGHTS[12] / sum(ses.HOUR_WEIGHTS.get(h, 0.6) for h in range(8, 19))
    assert b100 == max(1, int(base_12))  # catchup is 0, min(0, base*3)=0 => max(base,0)=base
    # partial spend reduces catchup component
    assert b50 == max(1, int(max(base_12, min(50 / 7, base_12 * 3))))


def test_hourly_budget_changes_when_total_budget_changes_midday():
    # Proves budget changes mid-day apply (function is pure over inputs) without double-counting.
    settings = _settings("08:00", "18:00")
    now = datetime(2026, 6, 15, 13, 0, 0, tzinfo=UTC)
    sent_today = 20
    b_small = ses.hourly_send_budget(settings, total_budget=40, sent_today_count=sent_today, now=now)
    b_large = ses.hourly_send_budget(settings, total_budget=200, sent_today_count=sent_today, now=now)
    assert b_large > b_small
    # reducing budget below already sent clamps remaining to 0 (no negative catchup)
    b_shrunk = ses.hourly_send_budget(settings, total_budget=10, sent_today_count=sent_today, now=now)
    assert b_shrunk >= 1
    # shrunk budget should not grant catchup for "remaining" that doesn't exist
    base_shrunk = 10 * ses.HOUR_WEIGHTS[13] / sum(ses.HOUR_WEIGHTS.get(h, 0.6) for h in range(8, 19))
    assert b_shrunk == max(1, int(base_shrunk))


# ---------------- hour_pace_allowance (pace_cap) ----------------

def test_pace_cap_math_exact_quarters_and_bounds():
    budget = 120
    assert ses.hour_pace_allowance(budget, now=datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)) == 1  # floor clamp
    assert ses.hour_pace_allowance(budget, now=datetime(2026, 6, 15, 12, 15, 0, tzinfo=UTC)) == 30
    assert ses.hour_pace_allowance(budget, now=datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)) == 60
    assert ses.hour_pace_allowance(budget, now=datetime(2026, 6, 15, 12, 45, 0, tzinfo=UTC)) == 90
    assert ses.hour_pace_allowance(budget, now=datetime(2026, 6, 15, 12, 59, 59, tzinfo=UTC)) == 119


def test_pace_cap_zero_budget_clamps_to_one():
    # pace_cap clamps minimum to 1 even for zero budget; worker's total_budget gate
    # is the actual zero-send enforcement. This pins the math behavior.
    assert ses.hour_pace_allowance(0, now=datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)) == 1
    assert ses.hour_pace_allowance(0, now=datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)) == 1


# ---------------- sends_this_hour ----------------

def test_sends_this_hour_counts_only_current_hour_sent(monkeypatch):
    conn = _db()
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
        # in current hour
        _add_sent(conn, sid=1, n=2, when_iso="2026-06-15T12:00:00Z", status="sent")
        _add_sent(conn, sid=1, n=1, when_iso="2026-06-15T12:59:59Z", status="sent")
        # previous hour - should not count
        _add_sent(conn, sid=1, n=5, when_iso="2026-06-15T11:59:59Z", status="sent")
        # non-sent status - should not count
        _add_sent(conn, sid=1, n=4, when_iso="2026-06-15T12:10:00Z", status="bounced")
        assert ses.sends_this_hour(conn) == 3
    finally:
        clock.clock_override = old


def test_sends_this_hour_boundary_at_hour_start(monkeypatch):
    conn = _db()
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 6, 15, 12, 0, 5, tzinfo=UTC)
        _add_sent(conn, sid=1, n=1, when_iso="2026-06-15T12:00:00Z", status="sent")  # exactly at boundary counts
        _add_sent(conn, sid=1, n=1, when_iso="2026-06-15T11:59:59Z", status="sent")  # previous hour excluded
        assert ses.sends_this_hour(conn) == 1
    finally:
        clock.clock_override = old


# ---------------- zero-budget means zero sends (integration of budget surfaces) ----------------

def test_zero_budget_means_zero_sends_enforced_by_daily_budget():
    conn = _db()
    # no accounts => daily budget 0
    settings = {"daily_limit": "100", "send_window_start": "08:00", "send_window_end": "18:00"}
    total = ses.daily_send_budget(conn, settings)
    assert total == 0
    # worker gate: `sent + in_flight >= total_budget` breaks immediately when total_budget==0
    # we prove the arithmetic precondition that makes the worker send zero.
    already_today = 0
    in_flight = 0
    assert already_today + in_flight >= total  # True => worker breaks before sending

    # explicit global zero with accounts also yields zero
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=50, enabled=1)
    total2 = ses.daily_send_budget(conn, {"daily_limit": "0"})
    assert total2 == 0
    assert 0 >= total2


@pytest.mark.xfail(strict=True, reason="hourly_send_budget returns >=1 even when total_budget==0 (app/ses.py:3407-3437); zero-send is only enforced by daily_send_budget/worker gate, not by hourly budget math")
def test_hourly_budget_zero_total_should_not_authorize_hour_slot():
    # Defect evidence: hourly_send_budget computes base=0 but returns max(1, int(max(base, min(catchup, base*3)))) => 1.
    # A caller relying on hourly_send_budget alone would think 1 send is allowed this hour.
    settings = _settings("08:00", "18:00")
    b = ses.hourly_send_budget(settings, total_budget=0, sent_today_count=0, now=datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC))
    assert b == 0


# ---------------- budget changes mid-day apply without double-counting ----------------

def test_budget_change_midday_applies_without_double_counting(monkeypatch):
    conn = _db()
    _add_sender(conn, sid=1, email="a@x.com", daily_limit=50, warmup=0, enabled=1)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
        settings = {"daily_limit": "100", "send_window_start": "08:00", "send_window_end": "18:00"}
        total1 = ses.daily_send_budget(conn, settings)
        assert total1 == 50

        # simulate 20 already sent today (counted by sent_messages rows / attempts in real path)
        _add_sent(conn, sid=1, n=20, when_iso="2026-06-15T11:00:00Z", status="sent")
        already_today = 20
        h1 = ses.hourly_send_budget(settings, total1, sent_today_count=already_today, now=clock.now_utc())
        assert h1 >= 1

        # mid-day operator lowers global limit below already-sent
        settings2 = {"daily_limit": "10", "send_window_start": "08:00", "send_window_end": "18:00"}
        total2 = ses.daily_send_budget(conn, settings2)
        assert total2 == 10
        # remaining is clamped to 0 inside hourly_send_budget
        h2 = ses.hourly_send_budget(settings2, total2, sent_today_count=already_today, now=clock.now_utc())
        base2 = 10 * ses.HOUR_WEIGHTS[12] / sum(ses.HOUR_WEIGHTS.get(h, 0.6) for h in range(8, 19))
        assert h2 == max(1, int(base2))  # no catchup resurrection

        # mid-day raise global limit (sender cap still 50) applies immediately
        settings3 = {"daily_limit": "200", "send_window_start": "08:00", "send_window_end": "18:00"}
        total3 = ses.daily_send_budget(conn, settings3)
        assert total3 == 50  # capped by sender
        h3 = ses.hourly_send_budget(settings3, total3, sent_today_count=already_today, now=clock.now_utc())
        assert h3 >= h2

        # adding a sender mid-day increases daily budget (live DB read)
        _add_sender(conn, sid=2, email="b@x.com", daily_limit=25, warmup=0, enabled=1)
        total4 = ses.daily_send_budget(conn, settings3)
        assert total4 == 75
        h4 = ses.hourly_send_budget(settings3, total4, sent_today_count=already_today, now=clock.now_utc())
        assert h4 >= h3
    finally:
        clock.clock_override = old
