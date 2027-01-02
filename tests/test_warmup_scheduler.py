import sqlite3
from datetime import datetime, timezone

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


def test_warmup_cap_interacts_with_minute_pacing_budget(tmp_path, monkeypatch):
    """Warmup-limited daily budget feeds hourly/minute pacing; minute allowance prorates hour budget."""
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        # 2026-01-15 12:30:00 UTC (pinned) => day 5 from 2026-01-10, warmup cap 28.
        clock.clock_override = datetime(2026, 1, 15, 12, 30, 0)
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=200, warmup=1, ramp_start="2026-01-10")
        conn.commit()

        settings = {"daily_limit": "9999", "send_window_start": "08:00", "send_window_end": "18:00"}
        daily = ses.daily_send_budget(conn, settings)
        assert daily == 28  # warmup cap, not 200 / not 9999

        # hour 12 weight 1.1, total weight over 08..18 = 9.2; base=28*1.1/9.2=3.347...
        # sent_today 0 => catchup 28/7=4, cap base*3=10.04 so result max(base, min(catchup,cap))=4
        hour_budget = ses.hourly_send_budget(settings, daily, sent_today_count=0, now=clock.now_utc())
        assert hour_budget == 4

        # minute pacing: at 30 minutes into hour, allowance is hour_budget*30/60 = 2
        allowance_30 = ses.hour_pace_allowance(hour_budget, now=clock.now_utc())
        assert allowance_30 == 2

        # at minute 0, allowance floors to 1 (never zero)
        allowance_0 = ses.hour_pace_allowance(hour_budget, now=datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc))
        assert allowance_0 == 1

        # at minute 59:59, allowance approaches full hour budget
        allowance_59 = ses.hour_pace_allowance(hour_budget, now=datetime(2026, 1, 15, 12, 59, 59, tzinfo=timezone.utc))
        assert allowance_59 == 3

        # If warmup cap were larger, hour/minute budgets scale up from that same formula.
        conn2 = _db(odb)
        conn2.execute("UPDATE sender_accounts SET warmup_enabled=0, daily_limit=92 WHERE id=1")
        conn2.commit()
        daily2 = ses.daily_send_budget(conn2, settings)
        assert daily2 == 92
        hour_budget2 = ses.hourly_send_budget(settings, daily2, sent_today_count=0, now=clock.now_utc())
        assert hour_budget2 == 13  # 92*1.1/9.2=11 -> catchup 92/7=13 wins, capped by 33
        assert ses.hour_pace_allowance(hour_budget2, now=clock.now_utc()) == 6
        conn.close()
        conn2.close()
    finally:
        clock.clock_override = old


def test_ramp_progression_across_day_boundaries_updates_cap_and_usage_window(tmp_path, monkeypatch):
    """Audit-corrected contract: the ramp day-count follows the America/Chicago BUSINESS day —
    cap and usage windows advance together at the Chicago midnight boundary. (previously the
    ramp used UTC date, creating a 6-hour mismatch window where caps grew early.)"""
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=100, warmup=1, ramp_start="2026-01-10")

        # 2026-01-15 23:59:59Z: UTC day is still Jan 15 => day 5, cap 28.
        # This is also inside the Jan 15 Chicago business day.
        clock.clock_override = datetime(2026, 1, 15, 23, 59, 59)
        cap_day5 = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-10", "created_at": "2026-01-01"})
        assert cap_day5 == 28
        _sent(conn, sid=1, n=28, when_iso="2026-01-15T18:00:00Z")  # counts on Jan 15 local day
        assert ses.account_sent_today(conn, 1) == 28
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 28
        assert ses.pick_sender_account(conn, {"daily_limit": "9999"}) is None  # exactly at cap

        # 2026-01-16 05:59:59Z is 2026-01-15 23:59:59 CST — still the Jan 15 business day:
        # under the business-day ramp contract the cap has NOT advanced yet (still day 5, 28),
        # usage window unchanged — the sender remains exactly at cap and is not selectable.
        clock.clock_override = datetime(2026, 1, 16, 5, 59, 59)
        cap_still_day5 = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-10", "created_at": "2026-01-01"})
        assert cap_still_day5 == 28
        assert ses.account_sent_today(conn, 1) == 28
        assert ses.pick_sender_account(conn, {"daily_limit": "9999"}) is None

        # 2026-01-16 06:00:00Z is 2026-01-16 00:00:00 CST => new Chicago business day:
        # ramp advances to day 6 (cap 32) AND usage resets — the two windows move together.
        clock.clock_override = datetime(2026, 1, 16, 6, 0, 0)
        cap_day6 = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-10", "created_at": "2026-01-01"})
        assert cap_day6 == 32
        assert ses.account_sent_today(conn, 1) == 0  # prior local day's sends no longer count
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 32
        picked = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked is not None and int(picked["id"]) == 1
        conn.close()
    finally:
        clock.clock_override = old


def test_warmup_and_holiday_interaction_first_touch_vs_followup(tmp_path, monkeypatch):
    """Holiday/day policy applies on top of warmup cap: first-touch allowed by default, followup blocked; warmup cap still bounds budget."""
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 12, 18, 0, 0)  # Monday holiday (pinned)
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=200, warmup=1, ramp_start="2026-01-01")
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('sched_holidays','2026-01-12','2026-01-01')")
        conn.commit()

        # Warmup cap is available regardless of holiday.
        assert ses.effective_daily_cap({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}) == 52
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 52

        when_holiday = datetime(2026, 1, 12, 12, 0, 0)
        pol = ses.sending_policy(conn, when=when_holiday)
        assert pol["holiday"] is True
        assert pol["weekend"] is False  # Monday
        assert pol["first_touch"] is True   # weekend default applies on holiday
        assert pol["followup"] is False     # weekend default applies on holiday

        monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
        monkeypatch.setattr(ses, "recipient_eligible", lambda *a, **k: (True, ""))
        monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: True)

        first = ses.dispatch_decision(conn, recipient="lead@example.com", dot_number=None,
                                      is_first_touch=True, campaign_id=None, when=when_holiday)
        follow = ses.dispatch_decision(conn, recipient="lead@example.com", dot_number=None,
                                       is_first_touch=False, campaign_id=None, when=when_holiday)
        assert first["allow"] is True
        assert follow["allow"] is False
        assert follow["rule"] == "day_policy_followup"

        # Even when holiday allows first touch, a tighter global daily limit still clamps warmup budget.
        assert ses.daily_send_budget(conn, {"daily_limit": "10"}) == 10
        conn.close()
    finally:
        clock.clock_override = old


def test_sender_activation_threshold_edges_for_selectability(tmp_path, monkeypatch):
    """Sender becomes selectable only when activation/eligibility edges are satisfied; warmup cap is the final gate."""
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 15, 18, 0, 0)
        conn = _db(odb)

        # No enabled usable accounts => zero budget.
        _add_sender(conn, sid=1, email="disabled@example.com", enabled=0, warmup=1, ramp_start="2026-01-15")
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 0
        assert ses.pick_sender_account(conn, {"daily_limit": "9999"}) is None

        # Enabled but missing password for non-SES SMTP => not selectable.
        conn.execute("UPDATE sender_accounts SET enabled=1, app_password='' WHERE id=1")
        conn.commit()
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 8  # capacity exists...
        assert ses.pick_sender_account(conn, {"daily_limit": "9999"}) is None  # ...but sender not activatable for SMTP

        # SES provider does not require app_password; becomes selectable.
        conn.execute("UPDATE sender_accounts SET provider='ses', app_password='' WHERE id=1")
        conn.commit()
        picked = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked is not None and int(picked["id"]) == 1

        # Throttled sender is not selectable.
        conn.execute("CREATE TABLE IF NOT EXISTS account_throttle(account_id INTEGER PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0, until TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '')")
        conn.execute("INSERT OR REPLACE INTO account_throttle(account_id,failures,until,last_error) VALUES(1,1,'2099-01-01T00:00:00Z','x')")
        conn.commit()
        assert ses.pick_sender_account(conn, {"daily_limit": "9999"}) is None

        # Unthrottled but exactly at warmup cap => not selectable (activation threshold = cap-1 remaining).
        conn.execute("DELETE FROM account_throttle")
        conn.commit()
        _sent(conn, sid=1, n=8, when_iso="2026-01-15T12:00:00Z")  # day 0 cap = 8
        assert ses.pick_sender_account(conn, {"daily_limit": "9999"}) is None

        # One less than cap is selectable.
        conn.execute("DELETE FROM sent_messages")
        _sent(conn, sid=1, n=7, when_iso="2026-01-15T12:00:00Z")
        conn.commit()
        picked2 = ses.pick_sender_account(conn, {"daily_limit": "9999"})
        assert picked2 is not None and int(picked2["id"]) == 1
        conn.close()
    finally:
        clock.clock_override = old
