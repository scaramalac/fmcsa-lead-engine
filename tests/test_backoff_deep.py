"""Deep proofs for send-queue retry/backoff correctness.

Pins:
- retry delays follow the actual backoff schedule (class base * 2**(attempt-1), capped 4h, +jitter)
- exhausted retries land in the correct terminal state
- retry never duplicates sends (no second provider handoff / no duplicate accepted evidence)

Test-only. Uses the repo's isolated offline fixtures; no real network, no real DB.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from test_review import audit, env  # noqa: F401


FIXED_NOW = datetime(2026, 6, 1, 12, 0, 0)  # naive UTC, matches datetime.utcnow() usage


class _FixedDateTime(datetime):
    @classmethod
    def utcnow(cls):
        return cls._now

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls._now
        return tz.fromutc(cls._now.replace(tzinfo=tz))


_FixedDateTime._now = FIXED_NOW


def _pin_time(ses_mod, monkeypatch, now: datetime = FIXED_NOW):
    _FixedDateTime._now = now
    monkeypatch.setattr(ses_mod, "datetime", _FixedDateTime)
    # deterministic jitter so the schedule is exact
    monkeypatch.setattr(ses_mod.random, "randint", lambda a, b: a)
    # process_send_queue uses now_iso() (app.clock-backed) for due selection; pin it too
    monkeypatch.setattr(ses_mod, "now_iso", lambda: _FixedDateTime._now.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _qrow(db):
    return db.execute(
        "SELECT status, attempts, scheduled_at, error, sent_message_id FROM send_queue ORDER BY id DESC LIMIT 1"
    ).fetchone()


def _force_due(db):
    db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    db.commit()


def _sent_rows(db, dot="A1"):
    return db.execute(
        "SELECT status, provider_message_id, error FROM sent_messages WHERE dot_number=? ORDER BY id",
        (dot,),
    ).fetchall()


def _events(db, dot="A1"):
    return [r[0] for r in db.execute(
        "SELECT event_type FROM outreach_events WHERE dot_number=? ORDER BY id", (dot,)
    ).fetchall()]


def _attempts(db):
    return db.execute(
        "SELECT outcome, provider_message_id, error FROM send_attempts ORDER BY id"
    ).fetchall()


def _make_provider(calls, *, fail_with: Exception | None = None, fail_times: int = 10**9):
    class Provider:
        def send_email(self, **kw):
            idx = len(calls)
            if idx < fail_times and fail_with is not None:
                calls.append(("fail", kw["Destination"]["ToAddresses"][0]))
                raise fail_with
            calls.append(("ok", kw["Destination"]["ToAddresses"][0]))
            return {"MessageId": f"fake-{len(calls)}"}
    return Provider()


def test_temp_failure_retries_follow_exact_backoff_schedule_then_exhaust(audit, monkeypatch):
    a = audit
    a.prepare()
    _pin_time(a.s, monkeypatch, FIXED_NOW)
    # provably pre-submission temporary failure (nothing reached wire) -> retryable, base 15, max 3
    err = RuntimeError("Connection refused")
    a.s.mail_client = lambda *args, **kw: _make_provider(a.calls, fail_with=err)

    # attempt 1 (claim increments to 1): retry scheduled at now + 15min + 0 jitter
    out1 = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert a.calls == [("fail", "a1@example.com")]
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["scheduled_at"] == "2026-06-01T12:15:00Z"
    assert row["error"].startswith("[temporary] ")
    assert out1["items"][0]["status"] == "retry_scheduled"
    assert out1["items"][0]["error_class"] == "temporary"

    # not due yet -> no processing
    out_early = a.s.process_send_queue(1)
    assert out_early["processed"] == 0
    assert len(a.calls) == 1

    # advance to exact retry time; attempt 2 -> backoff 30min
    _FixedDateTime._now = FIXED_NOW + timedelta(minutes=15)
    out2 = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert len(a.calls) == 2
    assert row["status"] == "pending"
    assert row["attempts"] == 2
    assert row["scheduled_at"] == "2026-06-01T12:45:00Z"
    assert out2["items"][0]["status"] == "retry_scheduled"

    # advance; attempt 3 hits max_attempts (3) -> terminal failure
    _FixedDateTime._now = FIXED_NOW + timedelta(minutes=45)
    out3 = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert len(a.calls) == 3
    assert row["status"] == "failed"
    assert row["attempts"] == 3
    assert "Connection refused" in (row["error"] or "")
    assert out3["items"][0]["status"] == "failed"
    assert out3["items"][0]["error_class"] == "temporary"

    # terminal state artifacts
    sent = _sent_rows(a.db)
    assert len(sent) == 1
    assert sent[0]["status"] == "failed"
    assert sent[0]["provider_message_id"] == ""
    assert "Connection refused" in (sent[0]["error"] or "")
    ev = _events(a.db)
    assert ev.count("direct_email_failed") == 1
    assert "direct_email_retry" in ev
    # no accepted send evidence, no duplicate provider success
    attempts = _attempts(a.db)
    assert all(r["outcome"] == "pre_submission_error" for r in attempts)
    assert a.db.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] == 0

def test_throttle_backoff_schedule_caps_at_4h_and_exhausts_to_failed(audit, monkeypatch):
    a = audit
    a.prepare()
    _pin_time(a.s, monkeypatch, FIXED_NOW)
    # isolate queue retry schedule from account-throttle side effects (record_throttle
    # also backs off the sender account, which would defer via capacity path).
    monkeypatch.setattr(a.s, "record_throttle", lambda *a, **k: None)
    monkeypatch.setattr(a.s, "account_throttled", lambda *a, **k: False)
    # 421 is provider_throttle: retryable, base 60, max_attempts 5
    err = RuntimeError("421 4.7.0 Try again later")
    a.s.mail_client = lambda *args, **kw: _make_provider(a.calls, fail_with=err)

    # backoff = min(240, 60 * 2**(attempt-1)) minutes, jitter pinned to 0
    expected = [
        (1, "2026-06-01T13:00:00Z"),  # +60
        (2, "2026-06-01T15:00:00Z"),  # +120
        (3, "2026-06-01T19:00:00Z"),  # +240 (cap)
        (4, "2026-06-01T23:00:00Z"),  # +240 (capped)
    ]
    for attempt_n, sched in expected:
        now = FIXED_NOW if attempt_n == 1 else datetime.strptime(sched_prev, "%Y-%m-%dT%H:%M:%SZ")
        _pin_time(a.s, monkeypatch, now)  # keep now_iso in lockstep with utcnow
        out = a.s.process_send_queue(1)
        row = _qrow(a.db)
        assert out["items"][0]["status"] == "retry_scheduled"
        assert out["items"][0]["error_class"] == "provider_throttle"
        assert row["status"] == "pending"
        assert row["attempts"] == attempt_n
        assert row["scheduled_at"] == sched
        sched_prev = sched

    # 5th attempt (max for throttle) -> terminal failed, no further retry
    _pin_time(a.s, monkeypatch, datetime.strptime(expected[-1][1], "%Y-%m-%dT%H:%M:%SZ"))
    out = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert row["status"] == "failed"
    assert row["attempts"] == 5
    assert out["items"][0]["status"] == "failed"
    assert out["items"][0]["error_class"] == "provider_throttle"
    assert len(a.calls) == 5
    # never produced a sent message / provider acceptance
    assert a.db.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] == 0
    assert all("fail" == c[0] for c in a.calls)


def test_retry_eventually_succeeds_sends_once_no_duplicate(audit, monkeypatch):
    a = audit
    a.prepare()
    _pin_time(a.s, monkeypatch, FIXED_NOW)
    # fail twice with provably pre-submission temp error, then succeed
    calls = []
    err = RuntimeError("Connection refused")
    a.s.mail_client = lambda *args, **kw: _make_provider(calls, fail_with=err, fail_times=2)

    out1 = a.s.process_send_queue(1)
    assert out1["items"][0]["status"] == "retry_scheduled"
    assert calls == [("fail", "a1@example.com")]
    assert _qrow(a.db)["status"] == "pending"

    _FixedDateTime._now = FIXED_NOW + timedelta(minutes=15)
    out2 = a.s.process_send_queue(1)
    assert out2["items"][0]["status"] == "retry_scheduled"
    assert len([c for c in calls if c[0] == "fail"]) == 2

    _FixedDateTime._now = FIXED_NOW + timedelta(minutes=45)
    out3 = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert out3["items"][0]["status"] == "sent"
    assert row["status"] == "sent"
    assert row["attempts"] == 3  # two failures + one success attempt

    # exactly one actual provider acceptance / one sent message
    ok_calls = [c for c in calls if c[0] == "ok"]
    assert ok_calls == [("ok", "a1@example.com")]
    sent = a.db.execute("SELECT status, provider_message_id FROM sent_messages WHERE dot_number='A1' ORDER BY id").fetchall()
    assert len(sent) == 1
    assert sent[0]["status"] == "sent"
    assert sent[0]["provider_message_id"]
    attempts = _attempts(a.db)
    outcomes = [r["outcome"] for r in attempts]
    assert outcomes.count("accepted") == 1
    assert outcomes.count("pre_submission_error") == 2

    # queue drained - no further sends
    _force_due(a.db)
    out4 = a.s.process_send_queue(1)
    assert out4["processed"] == 0
    assert len(calls) == 3
    assert a.db.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND dot_number='A1'").fetchone()[0] == 1

def test_permanent_failure_never_retries_and_lands_terminal(audit, monkeypatch):
    a = audit
    a.prepare()
    _pin_time(a.s, monkeypatch, FIXED_NOW)
    # permanent recipient error -> classify permanent_recipient, retryable False
    err = RuntimeError("550 5.1.1 User unknown")
    a.s.mail_client = lambda *args, **kw: _make_provider(a.calls, fail_with=err)

    out = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert a.calls == [("fail", "a1@example.com")]
    assert row["status"] == "failed"
    assert row["attempts"] == 1
    assert "User unknown" in (row["error"] or "")
    assert out["items"][0]["status"] == "failed"
    assert out["items"][0]["error_class"] == "permanent_recipient"

    sent = _sent_rows(a.db)
    assert len(sent) == 1 and sent[0]["status"] == "failed"
    # permanent failure should also suppress the recipient (same as code path)
    assert a.s.is_blocked(a.db, "a1@example.com") is True

    _force_due(a.db)
    out2 = a.s.process_send_queue(1)
    assert out2["processed"] == 0
    assert len(a.calls) == 1  # never retried


def test_uncertain_handoff_quarantined_never_retried_no_duplicate(audit, monkeypatch):
    a = audit
    a.prepare()
    _pin_time(a.s, monkeypatch, FIXED_NOW)
    # timeout/connection reset after possible provider acceptance -> uncertain_handoff
    err = RuntimeError("Connection reset by peer")
    a.s.mail_client = lambda *args, **kw: _make_provider(a.calls, fail_with=err)

    out = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert len(a.calls) == 1
    assert row["status"] == "uncertain"
    assert "[uncertain_handoff]" in (row["error"] or "")
    assert out["items"][0]["status"] == "uncertain"

    # the open attempt is left as durable evidence (not closed as pre_submission_error)
    attempts = _attempts(a.db)
    assert len(attempts) == 1
    # outcome is left open (NULL/None or empty string depending on schema default)
    assert attempts[0]["outcome"] in (None, "")
    qid = a.db.execute("SELECT id FROM send_queue").fetchone()[0]
    assert a.db.execute(
        "SELECT count(*) FROM send_attempts WHERE queue_id=? AND finished_at IS NULL",
        (qid,),
    ).fetchone()[0] == 1

    ev = _events(a.db)
    assert "uncertain_handoff" in ev
    assert a.db.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] == 0

    # force due/retryable state manually would be wrong; worker must not pick it up
    _force_due(a.db)  # no-op since status is not pending
    out2 = a.s.process_send_queue(1)
    assert out2["processed"] == 0
    assert len(a.calls) == 1


def test_capacity_deferral_uses_exact_schedule_and_no_provider_handoff(audit, monkeypatch):
    a = audit
    a.prepare()
    _pin_time(a.s, monkeypatch, FIXED_NOW)
    # provider raises the capacity message -> special branch: pending, attempts reset to 0, 40-60 min (jitter pinned)
    err = RuntimeError("No enabled sender account with remaining daily capacity")
    a.s.mail_client = lambda *args, **kw: _make_provider(a.calls, fail_with=err)

    out = a.s.process_send_queue(1)
    row = _qrow(a.db)
    assert len(a.calls) == 1  # provider handoff attempted but no acceptance
    assert row["status"] == "pending"
    assert row["attempts"] == 0  # reset by code
    assert row["scheduled_at"] == "2026-06-01T12:40:00Z"  # randint(40,60) pinned to 40
    assert row["error"] == "sender accounts at capacity"
    assert out["items"][0]["status"] == "deferred"
    assert out["items"][0]["reason"] == "sender accounts at capacity"
    # no sent/accepted evidence
    assert a.db.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] == 0
    attempts = _attempts(a.db)
    assert all(r["outcome"] == "pre_submission_error" for r in attempts)


def test_classify_send_error_maps_to_expected_backoff_contract():
    # direct unit proof of the schedule inputs (no DB needed)
    from app import ses as s

    assert s.classify_send_error("Connection refused") == ("temporary", True, 15)
    assert s.classify_send_error("421 4.7.0 Try again later")[0:2] == ("provider_throttle", True)
    assert s.classify_send_error("421 4.7.0 Try again later")[2] == 60
    assert s.classify_send_error("550 5.1.1 User unknown") == ("permanent_recipient", False, 0)
    assert s.classify_send_error("Authentication failed") == ("auth_config", False, 0)
    assert s.classify_send_error("Connection reset by peer") == ("uncertain_handoff", False, 0)
    assert s.classify_send_error("timed out waiting for response") == ("uncertain_handoff", False, 0)
    assert s.classify_send_error("remaining daily capacity") == ("capacity", True, 45)
    assert s.classify_send_error("unknown weirdness") == ("unknown", True, 15)
