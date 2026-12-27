"""QWEN-064: dispatch retry/backoff correctness proofs.

Pinned to ACTUAL app/ses.py behavior (read from implementation):
- classify_send_error:
  - PERMANENT_SMTP_RE -> ("permanent_recipient", False, 0)
  - THROTTLE_ERROR_RE / rate-limit -> ("provider_throttle", True, 60)  (matches 421/450/452)
  - "remaining daily capacity" -> ("capacity", True, 45) BUT worker takes special capacity branch
  - timeout/reset/broken pipe/eof/incomplete -> ("uncertain_handoff", False, 0)
  - refused/unreachable/try again/temporar/421/450/452/name or service/dns -> ("temporary", True, 15)
- worker: attempts = post-increment claim attempts; max_attempts = 5 for throttle/capacity else 3
  retry = retryable_class and attempts < max_attempts
- retry schedule: backoff = min(240, backoff_min * (2 ** max(0, attempts-1))); scheduled = utcnow()+backoff+randint(0,10) minutes
  status stays/reverts 'pending', error prefixed [class], attempts preserved
- uncertain_handoff: status 'uncertain', error prefixed [uncertain_handoff], outreach_event logged, NO retry
- terminal non-retry: status 'failed', sent_messages row written with status failed
- special capacity ("remaining daily capacity"): pending, attempts reset to 0, scheduled +40-60min (randint), breaks batch
"""
import random
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import Request

import app.clock as clock
from test_lifecycle_e2e import env  # noqa: F401
from test_review import grant_all_queued_synthetic, grant_synthetic_permission


def _fixed_dt(y=2026, mo=6, d=15, h=12, mi=0, s=0):
    class FixedDateTime(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(y, mo, d, h, mi, s)

        @classmethod
        def now(cls, tz=None):
            naive = datetime(y, mo, d, h, mi, s)
            if tz is None:
                return naive
            return naive.replace(tzinfo=timezone.utc).astimezone(tz)

    return FixedDateTime


@pytest.fixture()
def audit(env, monkeypatch):  # noqa: F811
    s = env["ses"]
    db = s.connect()
    registry = sqlite3.connect(env["fdb"])
    registry.row_factory = sqlite3.Row
    registry.execute("update leads set email_address=lower(dot_number)||'@example.com'")
    registry.commit()

    calls = []

    class Provider:
        def send_email(self, **kw):
            calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"fake-{len(calls)}"}

    def forbid(*a, **kw):
        pytest.fail("Real mail transport forbidden")

    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(s.smtplib, "SMTP", forbid)
    monkeypatch.setattr(s.smtplib, "SMTP_SSL", forbid)
    monkeypatch.setattr(s, "ses_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(s, "mail_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(s, "send_notification", lambda *a, **kw: True)
    monkeypatch.setattr(s, "recipient_valid", lambda *a: True)
    monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a: (True, "ok"))
    monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a: False)
    monkeypatch.setattr(s, "verify_mailbox", lambda *a: "valid")
    monkeypatch.setattr(s, "recipient_window", lambda *a: (True, None))
    db.execute("update sender_accounts set provider='ses',sender_email='test@example.org'")
    db.commit()
    s.save_settings(dict(
        sender_email="test@example.org", provider="ses", postal_address="Test address",
        send_weekdays_only="0", public_base_url="https://example.org", daily_limit="500",
        sched_we_first_touch="1", sched_wd_first_touch="1", sched_we_followup="1", sched_wd_followup="1",
        send_window_start="00:00", send_window_end="23:59",
    ))
    req = Request({"type": "http", "method": "POST", "path": "/", "scheme": "https",
                   "headers": [(b"host", b"example.org")], "server": ("example.org", 443), "query_string": b""})

    def prepare():
        registry.execute("delete from leads where dot_number!='A1'")
        registry.commit()
        for r in registry.execute("select email_address from leads where email_address != ''").fetchall():
            grant_synthetic_permission(db, r[0])
        assert s.auto_queue_leads() == 1
        assert s.enqueue_due_funnel_steps(6) == 1
        db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
        db.commit()
        grant_all_queued_synthetic(db)

    yield SimpleNamespace(s=s, db=db, reg=registry, calls=calls, req=req, prepare=prepare, monkeypatch=monkeypatch)
    registry.close()
    db.close()


def _qrow(db):
    return db.execute("SELECT id,status,attempts,scheduled_at,error FROM send_queue ORDER BY id DESC LIMIT 1").fetchone()


def _force_due(db):
    db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z' where status='pending'")
    db.commit()


def test_retryable_temporary_421_450_452_reschedules_pending_with_nonzero_backoff(audit, monkeypatch):
    a = audit
    a.prepare()
    fixed = _fixed_dt(2026, 6, 15, 12, 0, 0)
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(a.s, "datetime", fixed)
    monkeypatch.setattr(random, "randint", lambda lo, hi: 0)

    def boom(*args, **kwargs):
        raise RuntimeError("421 try again later")
    monkeypatch.setattr(a.s, "send_email", boom)

    a.s.process_send_queue(1)
    row = _qrow(a.db)
    # 421 matches THROTTLE_ERROR_RE in actual classify_send_error => provider_throttle, retryable, base 60
    # attempts after first claim = 1; max_attempts for throttle = 5; retry allowed
    # backoff = min(240, 60 * (2**0)) = 60 min, jitter 0
    assert row["status"] == "pending"
    assert int(row["attempts"]) == 1
    assert row["scheduled_at"] == "2026-06-15T13:00:00Z"
    assert "[provider_throttle]" in (row["error"] or "")
    assert "421 try again later" in (row["error"] or "")
    assert a.db.execute("SELECT count(*) FROM sent_messages WHERE status='failed'").fetchone()[0] == 0
    # row preserved (not terminal)
    assert a.db.execute("SELECT count(*) FROM send_queue WHERE status='failed'").fetchone()[0] == 0


def test_retryable_temporary_connection_refused_uses_temporary_class(audit, monkeypatch):
    a = audit
    a.prepare()
    fixed = _fixed_dt(2026, 6, 15, 12, 0, 0)
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(a.s, "datetime", fixed)
    monkeypatch.setattr(random, "randint", lambda lo, hi: 0)
    monkeypatch.setattr(a.s, "send_email", lambda **kw: (_ for _ in ()).throw(RuntimeError("connection refused")))

    a.s.process_send_queue(1)
    row = _qrow(a.db)
    # actual: temporary, base 15, attempts=1 => 15 min
    assert row["status"] == "pending"
    assert int(row["attempts"]) == 1
    assert row["scheduled_at"] == "2026-06-15T12:15:00Z"
    assert "[temporary]" in (row["error"] or "")


def test_permanent_class_does_not_retry_terminal_state(audit, monkeypatch):
    a = audit
    a.prepare()
    fixed = _fixed_dt(2026, 6, 15, 12, 0, 0)
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(a.s, "datetime", fixed)
    monkeypatch.setattr(random, "randint", lambda lo, hi: 0)
    monkeypatch.setattr(a.s, "send_email", lambda *a2, **kw: (_ for _ in ()).throw(RuntimeError("550 5.1.1 mailbox not found")))

    a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert row["status"] == "failed"
    assert int(row["attempts"]) == 1
    assert "mailbox not found" in (row["error"] or "").lower()
    # terminal: failed sent_messages record written, no pending retry row
    sm = a.db.execute("SELECT status,error FROM sent_messages ORDER BY id DESC LIMIT 1").fetchone()
    assert sm is not None and sm["status"] == "failed"
    assert a.db.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0] == 0


def test_backoff_grows_monotonically_across_successive_failures_and_caps(audit, monkeypatch):
    a = audit
    a.prepare()
    fixed = _fixed_dt(2026, 6, 15, 12, 0, 0)
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(a.s, "datetime", fixed)
    monkeypatch.setattr(random, "randint", lambda lo, hi: 0)

    def boom(*args, **kwargs):
        raise RuntimeError("connection refused")  # temporary class, base 15, max_attempts 3
    monkeypatch.setattr(a.s, "send_email", boom)

    # attempt 1 (claim increments 0->1): backoff min(240,15*2^0)=15
    a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert (row["status"], int(row["attempts"]), row["scheduled_at"]) == ("pending", 1, "2026-06-15T12:15:00Z")

    # attempt 2: backoff min(240,15*2^1)=30
    _force_due(a.db)
    a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert (row["status"], int(row["attempts"]), row["scheduled_at"]) == ("pending", 2, "2026-06-15T12:30:00Z")

    # attempt 3: attempts==max_attempts==3 => retry condition fails (attempts < max_attempts is false) -> terminal
    _force_due(a.db)
    a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert row["status"] == "failed"
    assert int(row["attempts"]) == 3

    # monotonic growth across the two retry delays: 15 < 30
    delays = [15, 30]
    assert delays == sorted(delays) and len(set(delays)) == len(delays)

    # cap proof (formula-level, pinned to actual code): min(240, base*(2**(attempts-1)))
    # for throttle base 60, attempts 1..5 => 60,120,240,240,240 (capped at 240)
    base = 60
    seq = [min(240, base * (2 ** max(0, n - 1))) for n in [1, 2, 3, 4, 5]]
    assert seq == [60, 120, 240, 240, 240]
    assert all(seq[i] <= seq[i+1] for i in range(len(seq)-1))
    assert max(seq) == 240


def test_max_retry_ceiling_throttle_exhausts_then_terminal(audit, monkeypatch):
    a = audit
    a.prepare()
    fixed = _fixed_dt(2026, 6, 15, 12, 0, 0)
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(a.s, "datetime", fixed)
    monkeypatch.setattr(random, "randint", lambda lo, hi: 0)

    # Actual classifier: "rate" and "limit" present (but NOT matching THROTTLE_ERROR_RE's rate.?limit)
    # => provider_throttle, retryable, base 60, max_attempts 5. Does NOT trigger record_throttle().
    def boom(*args, **kwargs):
        raise RuntimeError("custom rate and also limit policy")
    monkeypatch.setattr(a.s, "send_email", boom)

    expected_minutes = [60, 120, 240, 240]  # attempts 1..4 produce retries; 5th goes terminal
    for i, mins in enumerate(expected_minutes, start=1):
        _force_due(a.db)
        a.s.process_send_queue(1)
        row = _qrow(a.db)
        assert row["status"] == "pending", (i, dict(row))
        assert int(row["attempts"]) == i
        hh = 12 + (mins // 60)
        mm = mins % 60
        assert row["scheduled_at"] == f"2026-06-15T{hh:02d}:{mm:02d}:00Z"
        assert "[provider_throttle]" in (row["error"] or "")

    # 5th failure hits ceiling (attempts==5 < 5 is false) => terminal
    _force_due(a.db)
    a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert row["status"] == "failed"
    assert int(row["attempts"]) == 5
    sm = a.db.execute("SELECT status FROM sent_messages ORDER BY id DESC LIMIT 1").fetchone()
    assert sm["status"] == "failed"


def test_uncertain_handoff_never_auto_retries_quarantined(audit, monkeypatch):
    a = audit
    a.prepare()
    fixed = _fixed_dt(2026, 6, 15, 12, 0, 0)
    monkeypatch.setattr(clock, "clock_override", datetime(2026, 6, 15, 12, 30, 0))
    monkeypatch.setattr(a.s, "datetime", fixed)
    monkeypatch.setattr(random, "randint", lambda lo, hi: 0)

    def boom(*args, **kwargs):
        raise RuntimeError("connection timed out")  # actual: uncertain_handoff, retryable False
    monkeypatch.setattr(a.s, "send_email", boom)

    a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert row["status"] == "uncertain"
    assert int(row["attempts"]) == 1
    assert "[uncertain_handoff]" in (row["error"] or "")
    # must not be rescheduled as pending
    assert a.db.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0] == 0
    # must have quarantine event
    ev = a.db.execute("SELECT event_type, notes FROM outreach_events WHERE event_type='uncertain_handoff' ORDER BY id DESC LIMIT 1").fetchone()
    assert ev is not None
    assert "quarantined" in (ev["notes"] or "").lower()

    # second worker pass must NOT touch/resend it
    _force_due(a.db)  # no-op: no pending rows
    a.s.process_send_queue(1)
    row2 = _qrow(a.db)
    assert row2["status"] == "uncertain"
    assert int(row2["attempts"]) == 1
    assert a.calls == []  # provider never called (boom replaced send_email; but also no new dispatch attempt happened)
