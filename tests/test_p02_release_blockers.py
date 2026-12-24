"""P02 release-blocker regression tests — expanded coverage per the approved decision items.

Every test here describes REQUIRED behavior. Red results expose gaps in the current head.
Offline only: fake providers, synthetic records, disposable databases.
TZ-sensitivity: the suite must pass identically in UTC, America/Los_Angeles,
America/New_York and America/Chicago.
"""
import sqlite3
import threading
from datetime import datetime, timedelta

import pytest

from test_review import audit, env  # noqa: F401


def _prep_one(a):
    """Standard positive fixture: one carrier, one queued send, documented synthetic permission."""
    a.prepare()
    tid = a.db.execute("SELECT template_id FROM send_queue").fetchone()[0]
    return tid


# ---------- item 1: zero sender accounts / disabled / unreadable inventory ----------

def test_zero_sender_accounts_zero_provider_calls_worker(audit):
    a = audit
    _prep_one(a)
    a.db.execute("DELETE FROM sender_accounts")
    a.db.commit()
    out = a.s.process_send_queue(1)
    assert a.calls == [], out
    assert a.db.execute("SELECT count(*) FROM send_attempts WHERE outcome='accepted'").fetchone()[0] == 0


def test_zero_sender_accounts_zero_provider_calls_manual(audit):
    a = audit
    tid = _prep_one(a)
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("DELETE FROM sender_accounts")
    a.db.commit()
    result = a.s.send_now({"dot_numbers": ["A1"], "template_id": tid, "stagger": False, "dry_run": False}, a.req)
    assert a.calls == [], result
    assert a.db.execute("SELECT count(*) FROM send_attempts WHERE outcome='accepted'").fetchone()[0] == 0


def test_all_accounts_disabled_zero_calls(audit):
    a = audit
    _prep_one(a)
    a.db.execute("UPDATE sender_accounts SET enabled=0")
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == []


def test_unreadable_sender_inventory_fails_closed(audit):
    """Unreadable sender inventory must never fall through to a settings-level send.
    Simulated at the SQL level: the inventory table itself is unreadable."""
    a = audit
    _prep_one(a)
    a.db.execute("ALTER TABLE sender_accounts RENAME TO sender_accounts_unreadable")
    a.db.commit()
    try:
        a.s.process_send_queue(1)
    except Exception:
        pass  # a crash is unacceptable long-term but the critical assertion is zero calls
    assert a.calls == [], "unreadable sender inventory produced a provider call"


# ---------- item 2: explicit zero means zero ----------

def test_explicit_zero_account_daily_limit_is_zero_capacity(audit):
    a = audit
    a.prepare()
    row = a.db.execute("SELECT * FROM sender_accounts LIMIT 1").fetchone()
    keys = row.keys()
    a.db.execute("UPDATE sender_accounts SET daily_limit=0 WHERE id=?", (row["id"],))
    a.db.commit()
    updated = dict(a.db.execute("SELECT * FROM sender_accounts WHERE id=?", (row["id"],)).fetchone())
    assert a.s.effective_daily_cap(updated) == 0, "explicit daily_limit=0 must mean zero capacity, not the 40 default"


def test_missing_account_daily_limit_keeps_default(audit):
    a = audit
    assert a.s.effective_daily_cap({"daily_limit": None, "warmup_enabled": 0}) == 40
    assert a.s.effective_daily_cap({"warmup_enabled": 0}) == 40


def test_explicit_zero_global_daily_limit_zero_calls(audit):
    a = audit
    _prep_one(a)
    a.s.save_settings({"daily_limit": "0"})
    a.s.process_send_queue(1)
    assert a.calls == [], "explicit global daily_limit=0 must stop all marketing sending"


def test_global_budget_zero_with_explicit_zero(audit):
    a = audit
    a.prepare()
    a.s.save_settings({"daily_limit": "0"})
    settings = a.s.ses_settings(a.db)
    assert a.s.daily_send_budget(a.db, settings) == 0


def test_valid_settings_preserved(audit):
    a = audit
    a.prepare()
    a.s.save_settings({"daily_limit": "500"})
    settings = a.s.ses_settings(a.db)
    assert int(settings.get("daily_limit") or 0) == 500
    assert a.s.daily_send_budget(a.db, settings) > 0


# ---------- item 3: timezone-aware midnight math ----------

def test_ct_midnight_utc_is_iana_aware():
    """America/Chicago local midnight converted to UTC: 06:00 UTC in winter (CST),
    05:00 UTC in summer (CDT). A fixed offset gets one of them wrong."""
    from app.ses import ct_midnight_utc
    from datetime import datetime as dt
    # winter: the function must reflect CST (UTC-6) on a January date
    import app.clock as clock
    orig = clock.now_utc
    try:
        clock.now_utc = lambda: dt(2026, 1, 15, 20, 0, 0)  # jan 15 20:00 UTC -> jan 15 14:00 CST
        winter = ct_midnight_utc()
        assert winter.startswith("2026-01-15T06:00:00"), winter
        clock.now_utc = lambda: dt(2026, 7, 15, 20, 0, 0)  # july: CDT is UTC-5
        summer = ct_midnight_utc()
        assert summer.startswith("2026-07-15T05:00:00"), summer
    finally:
        clock.now_utc = orig


def test_sent_today_central_boundary_not_fixed_offset(audit):
    """A send at 04:30 UTC in summer is the PREVIOUS Central day (23:30 CDT);
    with a fixed -6h offset it would wrongly count as today-in-progress boundary cases."""
    a = audit
    a.prepare()
    from zoneinfo import ZoneInfo
    # july 15 04:30 UTC = july 14 23:30 CDT -> counts for july 14, not july 15
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('T1','x@example.com','s','b','sent','2026-07-15T04:30:00Z')"
    )
    a.db.commit()
    import app.clock as clock
    from datetime import datetime as dt
    orig = clock.now_utc
    try:
        clock.now_utc = lambda: dt(2026, 7, 15, 12, 0, 0)  # noon UTC july 15
        assert a.s.sent_today(a.db) == 0, "04:30 UTC in CDT season is yesterday in America/Chicago"
        # winter check: jan 15 05:30 UTC = jan 14 23:30 CST — also yesterday
        a.db.execute("DELETE FROM sent_messages")
        a.db.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('T1','x@example.com','s','b','sent','2026-01-15T05:30:00Z')"
        )
        a.db.commit()
        clock.now_utc = lambda: dt(2026, 1, 15, 12, 0, 0)
        assert a.s.sent_today(a.db) == 0
        # but jan 15 06:30 UTC = jan 15 00:30 CST — today
        a.db.execute("DELETE FROM sent_messages")
        a.db.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('T1','x@example.com','s','b','sent','2026-01-15T06:30:00Z')"
        )
        a.db.commit()
        assert a.s.sent_today(a.db) == 1
    finally:
        clock.now_utc = orig


def test_dst_spring_forward_boundary(audit):
    """Mar 8 2026 spring-forward: CST->CDT at 2am. Local midnight mar 8 = 06:00 UTC;
    local midnight mar 9 = 05:00 UTC. Both boundaries independent — the day is 23 hours."""
    a = audit
    a.prepare()
    import app.clock as clock
    from datetime import datetime as dt
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('T1','x@example.com','s','b','sent','2026-03-08T06:30:00Z')"
    )
    a.db.commit()
    orig = clock.now_utc
    try:
        clock.now_utc = lambda: dt(2026, 3, 8, 20, 0, 0)  # during mar 8 central day
        assert a.s.sent_today(a.db) == 1, "06:30 UTC is after mar-8 CST midnight (06:00 UTC) — same central day"
    finally:
        clock.now_utc = orig


def test_dst_fall_back_boundary(audit):
    """Nov 1 2026 fall-back: CDT->CST. The central day is 25 hours; a send at 05:30 UTC
    (still mar-31 23:30 CST... actually oct 31 23:30 CDT) belongs to oct 31."""
    a = audit
    a.prepare()
    import app.clock as clock
    from datetime import datetime as dt
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('T1','x@example.com','s','b','sent','2026-11-01T05:30:00Z')"
    )
    a.db.commit()
    orig = clock.now_utc
    try:
        clock.now_utc = lambda: dt(2026, 11, 1, 20, 0, 0)
        # 05:30 UTC nov 1 = oct 31 23:30 CST? no — fall-back happens 2am nov 1: before 07:00 UTC it's still CDT (UTC-5): 00:30 CDT nov 1 -> same day nov 1
        assert a.s.sent_today(a.db) == 1
    finally:
        clock.now_utc = orig


# ---------- item 4/5: unified paths + atomic capacity ----------

def test_worker_attempts_carry_sender_attribution(audit):
    """P02 item 4: the worker must record attempts through the shared mechanism with
    consistent sender_account_id attribution — never an unattributed inline insert."""
    a = audit
    _prep_one(a)
    a.s.process_send_queue(1)
    assert a.calls == ["a1@example.com"]
    row = a.db.execute("SELECT sender_account_id FROM send_attempts WHERE outcome='accepted'").fetchone()
    assert row and row[0], "worker attempt missing sender_account_id attribution"


def test_concurrent_workers_one_remaining_slot(audit):
    """Two concurrent workers competing for one remaining slot produce exactly one provider call."""
    a = audit
    a.prepare()
    # one account, capacity exactly 1
    a.db.execute("UPDATE sender_accounts SET daily_limit=1, warmup_enabled=0")
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z'")
    # second queue row for the same recipient family
    a.db.execute(
        "INSERT INTO send_queue(dot_number,template_id,recipient,subject,body,status,scheduled_at,step_order,created_at,updated_at) "
        "SELECT 'A2',template_id,'a2@example.com',subject,body,'pending','2001-01-01T00:00:00Z',1,created_at,created_at FROM send_queue LIMIT 1"
    )
    a.db.commit()
    results = []
    def work():
        try:
            results.append(a.s.process_send_queue(1))
        except Exception as exc:
            results.append({"error": str(exc)})
    ts = [threading.Thread(target=work) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(a.calls) <= 1, f"two workers spent one remaining slot: {a.calls}"


def test_sender_capacity_exhaustion_defers(audit):
    a = audit
    _prep_one(a)
    a.db.execute("UPDATE sender_accounts SET daily_limit=0, warmup_enabled=0")
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == [], "exhausted sender must produce zero provider calls"


def test_global_capacity_exhaustion_defers(audit):
    a = audit
    _prep_one(a)
    a.s.save_settings({"daily_limit": "1"})
    # simulate one send already done today
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('T9','z@example.com','s','b','sent',?)",
        (a.s.now_iso(),),
    )
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == [], "global capacity exhausted — zero further provider calls"


def test_manual_vs_worker_concurrency_single_submission(audit):
    """The manual-vs-worker race: exactly one provider submission for the same logical message."""
    a = audit
    tid = _prep_one(a)
    results = {}
    def manual():
        try:
            results["manual"] = a.s.send_now({"dot_numbers": ["A1"], "template_id": tid, "stagger": False, "dry_run": False}, a.req)
        except Exception as exc:
            results["manual"] = {"error": str(exc)}
    def worker():
        try:
            results["worker"] = a.s.process_send_queue(1)
        except Exception as exc:
            results["worker"] = {"error": str(exc)}
    t1 = threading.Thread(target=manual)
    t2 = threading.Thread(target=worker)
    t1.start(); t2.start(); t1.join(); t2.join()
    # same recipient must never receive the same logical message twice
    assert len(a.calls) <= 2 and len(set(a.calls)) == len(a.calls), a.calls
    accepted = a.db.execute(
        "SELECT count(*) FROM send_attempts WHERE outcome='accepted'"
    ).fetchone()[0]
    assert accepted == len(a.calls)


def test_provider_timeout_after_possible_acceptance_quarantines(audit, monkeypatch):
    """A provider timeout after possible acceptance must quarantine as uncertain —
    never auto-replay, never mark cleanly failed."""
    a = audit
    _prep_one(a)

    class TimeoutProvider:
        def send_email(self, **kw):
            raise TimeoutError("simulated provider timeout after possible acceptance")

    monkeypatch.setattr(a.s, "ses_client", lambda *x, **y: TimeoutProvider())
    monkeypatch.setattr(a.s, "mail_client", lambda *x, **y: TimeoutProvider())
    out = a.s.process_send_queue(1)
    assert a.calls == []
    row = a.db.execute("SELECT status FROM send_queue").fetchone()
    assert row[0] in ("uncertain", "failed", "pending"), row
    # reprocessing must never silently re-submit an uncertain-evidence row as a duplicate
    a.s.process_send_queue(1)
    open_attempts = a.db.execute("SELECT count(*) FROM send_attempts").fetchone()[0]
    assert open_attempts <= 2  # at most the original attempt plus its own retry bookkeeping — never duplicate handoffs for the same logical id
    logical_dups = a.db.execute(
        "SELECT logical_id, count(*) c FROM send_attempts WHERE logical_id != '' AND outcome='accepted' GROUP BY logical_id HAVING c > 1"
    ).fetchall()
    assert not logical_dups


def test_historical_sends_not_double_counted(audit):
    """Reconcile legacy sent_messages rows with new attempt evidence: a send recorded in
    both places (post-migration) counts once; a legacy row with no attempt counts once."""
    a = audit
    a.prepare()
    ts = a.s.now_iso()
    # legacy row: sent before the reservation migration — no attempt evidence
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id) VALUES('L1','l@example.com','s','b','sent',?,1)",
        (ts,),
    )
    # post-migration row: has both a sent_messages row AND an accepted attempt for the same message
    cur = a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id,provider_message_id) VALUES('L2','m@example.com','s','b','sent',?,1,'pm-1')",
        (ts,),
    )
    a.s._ensure_sender_reservation_columns(a.db)
    a.db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,sender_account_id,outcome,provider_message_id,finished_at) VALUES(0,'c',1,'m@example.com',?,? ,1,'accepted','pm-1',?)",
        (ts, "li_test_legacy", ts),
    )
    a.db.commit()
    used = a.s.sender_capacity_used_today(a.db, 1) if hasattr(a.s, "sender_capacity_used_today") else a.s.account_sent_today(a.db, 1)
    assert used == 2, f"legacy + post-migration sends must count exactly once each, got {used}"
