"""QWEN-072: sender warmup schedule vs policy conformance proofs.

Pins ACTUAL behavior from app/ses.py (effective_daily_cap, daily_send_budget,
sending_policy, dispatch_decision).

Warmup ramp schedule (derived from effective_daily_cap):
- warmup disabled: cap = limit
- warmup enabled: base = 8, +4 per day since ramp_start (or created_at fallback)
  day 0 => 8, day 1 => 12, day 2 => 16, ...
- missing/empty daily_limit => default 40
- explicit daily_limit 0 => 0 (operator-disabled)
- final cap = min(limit, 8 + max(0, days) * 4)  (never exceeds hard daily ceiling)

Policy/warmup composition (dispatch_decision):
- step 4b holds and step 5 (day policy) run before handoff
- day policy (sending_policy) applies ON TOP of warmup/capacity: dispatch refuses
  first_touch/followup when policy disallows, regardless of warmup cap
- weekly limit / frequency guard checked after policy (tighter/other guard can also refuse)
"""
from datetime import datetime, timedelta

import app.clock as clock
import app.outreach as outreach
import app.ses as ses


def _env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "ses_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network SES")))
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    return odb, fdb


def _db(odb):
    c = ses.connect()
    c.row_factory = __import__("sqlite3").Row
    return c


def _add_sender(conn, *, sid, email, enabled=1, provider="ses", daily_limit=200, warmup=1, ramp_start="2026-01-01", created_at="2026-01-01 00:00:00"):
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"s{sid}", email, "S", email, "pw", "reply@example.com", daily_limit, enabled, warmup,
         ramp_start, "", 0, "", 0, provider, created_at),
    )


def test_daily_caps_follow_actual_ramp_schedule_exactly(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)  # day 10 relative to 2026-01-01
        # Schedule from code: min(limit, 8 + max(0, days)*4)
        expected = {
            0: 8,
            1: 12,
            2: 16,
            3: 20,
            5: 28,
            10: 48,
            23: 100,
        }
        for days_ago, expected_cap in expected.items():
            start = (datetime(2026, 1, 11) - timedelta(days=days_ago)).date().isoformat()
            acct = {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": start, "created_at": "2026-01-01"}
            assert ses.effective_daily_cap(acct) == expected_cap

        # day-1 allowance (new sender, ramp_start == today) is documented minimum: 8 (never 0, never full)
        day1 = {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-11", "created_at": "2026-01-11"}
        assert ses.effective_daily_cap(day1) == 8
        assert ses.effective_daily_cap(day1) > 0
        assert ses.effective_daily_cap(day1) < 200
    finally:
        clock.clock_override = old


def test_warmup_cap_never_exceeds_hard_daily_ceiling_even_at_ramp_end(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 6, 1, 12, 0, 0)  # long after ramp would exceed
        acct = {"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}
        # raw ramp would be 8 + 151*4 = 612, but hard ceiling is daily_limit
        assert ses.effective_daily_cap(acct) == 40

        acct2 = {"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}
        assert ses.effective_daily_cap(acct2) == 200

        # explicit zero remains zero
        acct0 = {"daily_limit": 0, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}
        assert ses.effective_daily_cap(acct0) == 0
    finally:
        clock.clock_override = old


def test_warmup_and_frequency_guard_compose_tighter_wins(tmp_path, monkeypatch):
    odb, fdb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=500, warmup=1, ramp_start="2026-01-01")
        conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('max_weekly_per_lead','1','2026-01-01')")
        conn.commit()

        # warmup cap is 48 at day 10
        assert ses.effective_daily_cap({"daily_limit": 500, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}) == 48

        # daily budget constrained by warmup cap (tighter than global)
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 48
        # daily budget constrained by global limit when tighter than warmup cap
        assert ses.daily_send_budget(conn, {"daily_limit": "10"}) == 10

        # frequency/weekly guard refuses even when warmup/capacity would allow
        # dispatch_decision uses datetime.utcnow() for weekly window, so use real-now timestamp.
        import sqlite3
        fc = sqlite3.connect(str(fdb))
        fc.execute("CREATE TABLE leads(dot_number TEXT, authority_status TEXT)")
        fc.execute("INSERT INTO leads(dot_number,authority_status) VALUES('D1','ACTIVE')")
        fc.commit(); fc.close()
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fdb),))
        recent = (datetime.utcnow() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('D1','lead@example.com','s','b','sent',?)",
            (recent,),
        )
        conn.commit()

        monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
        monkeypatch.setattr(ses, "recipient_eligible", lambda *a, **k: (True, ""))
        monkeypatch.setattr(ses, "sending_policy", lambda *a, **k: {"first_touch": True, "followup": True, "weekend": False, "holiday": False})
        monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: True)

        verdict = ses.dispatch_decision(conn, recipient="lead@example.com", dot_number="D1", is_first_touch=True, campaign_id=None)
        assert verdict["allow"] is False
        assert verdict["rule"] == "weekly_limit"
        conn.close()
    finally:
        clock.clock_override = old


def test_weekend_holiday_policy_applies_on_top_of_warmup_caps(tmp_path, monkeypatch):
    odb, fdb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)  # Sunday
        conn = _db(odb)
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=200, warmup=1, ramp_start="2026-01-01")
        conn.commit()

        # warmup cap exists / would allow sends
        assert ses.effective_daily_cap({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}) == 48
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 48

        monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
        monkeypatch.setattr(ses, "recipient_eligible", lambda *a, **k: (True, ""))
        monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: True)

        # weekend defaults: followup disabled on weekend (sched_we_followup default "0")
        when_sun = datetime(2026, 1, 11, 12, 0, 0)  # Sunday
        pol = ses.sending_policy(conn, when=when_sun)
        assert pol["weekend"] is True
        assert pol["followup"] is False

        verdict = ses.dispatch_decision(conn, recipient="lead@example.com", dot_number=None,
                                        is_first_touch=False, campaign_id=None, when=when_sun)
        assert verdict["allow"] is False
        assert verdict["rule"] == "day_policy_followup"

        # holiday: mark 2026-01-12 as holiday; no per-day override -> holiday uses weekend policy
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('sched_holidays','2026-01-12','2026-01-01')")
        conn.commit()
        when_holiday = datetime(2026, 1, 12, 12, 0, 0)  # Monday holiday
        pol_h = ses.sending_policy(conn, when=when_holiday)
        assert pol_h["holiday"] is True
        assert pol_h["followup"] is False

        verdict_h = ses.dispatch_decision(conn, recipient="lead@example.com", dot_number=None,
                                          is_first_touch=False, campaign_id=None, when=when_holiday)
        assert verdict_h["allow"] is False
        assert verdict_h["rule"] == "day_policy_followup"

        # but a per-day override can explicitly allow followups on that day (policy layer, still on top)
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('sched_mon_followup','1','2026-01-01')")
        conn.commit()
        pol_override = ses.sending_policy(conn, when=when_holiday)
        assert pol_override["followup"] is True
        verdict_override = ses.dispatch_decision(conn, recipient="lead@example.com", dot_number=None,
                                                 is_first_touch=False, campaign_id=None, when=when_holiday)
        assert verdict_override["allow"] is True
        conn.close()
    finally:
        clock.clock_override = old
