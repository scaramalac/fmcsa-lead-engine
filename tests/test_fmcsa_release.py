"""Offline release checks for scaramalac/fmcsa-lead-engine PR 1 at d32f2db.

Copy beside tests/test_review.py and tests/test_lifecycle_e2e.py in a disposable
checkout. Run from its root with project test dependencies and boto3 installed.

TZ=UTC AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_fmcsa_release.py

The assertions describe expected behavior. Use temporary databases and fake
provider boundaries only. Red results on this revision are intentional.
If the application moves to asynchronous handoff, drive the real worker after
each request. Retain the accepted-send fault at the local persistence boundary.
"""

import socket
import sqlite3
from types import SimpleNamespace

import boto3
import pytest
from fastapi import HTTPException

from test_review import audit, env  # noqa: F401  reusable isolated fixtures


EMAIL = "a1@example.com"
PHONE = "+12025550100"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("A real network call was attempted")

    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr(socket.socket, "connect", forbid)
    monkeypatch.setattr(socket.socket, "connect_ex", forbid)
    monkeypatch.setattr(socket, "getaddrinfo", forbid)


def grant(a, contact=EMAIL, channel="email"):
    ts = a.s.now_iso()
    a.db.execute(
        """INSERT OR REPLACE INTO recipient_permissions
        (contact, channel, purpose, status, source, proof_ref, effective_ts, created_at, updated_at)
        VALUES (?, ?, 'recruiting', 'affirmative', 'offline-test', 'fixture-1', ?, ?, ?)""",
        (contact, channel, ts, ts, ts),
    )
    a.db.commit()


@pytest.fixture
def eligible(audit):
    grant(audit)
    audit.prepare()
    return audit


def test_accepted_before_local_failure_never_submits_twice(eligible, monkeypatch):
    a = eligible

    def fail_local_record(*args, **kwargs):
        assert a.calls == [EMAIL], "Inject only after provider acceptance"
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(a.s, "record_accepted_send", fail_local_record)
        a.s.process_send_queue(1)
    assert a.calls == [EMAIL]
    before = [tuple(row) for row in a.db.execute("SELECT status, error FROM send_queue")]
    ledger = [tuple(row) for row in a.db.execute(
        "SELECT outcome, provider_message_id FROM send_attempts"
    )]
    # Advance only timers on work the application itself made retryable.
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL], (before, ledger, a.calls)
    assert not any(status == "pending" for status, _ in before), (before, ledger)
    assert any(outcome in {"accepted", "uncertain"} for outcome, _ in ledger), ledger


@pytest.mark.parametrize("path", ["immediate", "manual_due"])
@pytest.mark.parametrize("held", [True, False], ids=["held", "allowed"])
def test_manual_first_touch_and_ledger(eligible, path, held):
    a = eligible
    a.s.save_settings({"hold_first_touches": "1" if held else "0"})
    if path == "immediate":
        tid = a.db.execute("SELECT template_id FROM send_queue").fetchone()[0]
        a.db.execute("DELETE FROM send_queue")
        a.db.commit()
        a.s.send_now({"dot_numbers": ["A1"], "template_id": tid, "dry_run": False}, a.req)
    else:
        a.s.run_due_sending({"limit": 1, "dry_run": False}, a.req)
    attempts = [tuple(r) for r in a.db.execute(
        "SELECT correlation_id, outcome, provider_message_id FROM send_attempts WHERE recipient=?",
        (EMAIL,),
    )]
    if held:
        assert not a.calls, (path, a.calls, attempts)
    else:
        assert a.calls == [EMAIL]
        assert len(attempts) == 1, (path, a.calls, attempts)
        assert attempts[0][0] and attempts[0][1:] == ("accepted", "fake-1")


@pytest.mark.parametrize("state", ["missing", "unknown", "withdrawn", "affirmative"])
def test_worker_rechecks_current_permission(eligible, state):
    a = eligible
    if state == "missing":
        a.db.execute("DELETE FROM recipient_permissions WHERE contact=?", (EMAIL,))
    else:
        a.db.execute("UPDATE recipient_permissions SET status=? WHERE contact=?", (state, EMAIL))
    a.db.commit()
    a.s.process_send_queue(1)
    # documented adaptation (operator directive Dec 22): email is CAN-SPAM opt-out — missing or
    # unknown records do NOT block; the meaningful invariant survives intact: a WITHDRAWN contact
    # is re-checked at send time and never emailed. SMS still requires affirmative consent below.
    assert a.calls == ([] if state == "withdrawn" else [EMAIL]), (state, a.calls)


@pytest.mark.parametrize("state", ["missing", "withdrawn", "affirmative"])
def test_manual_sms_at_real_handler(audit, state, monkeypatch):
    from app.outreach import api_send_lead_sms

    a = audit
    a.reg.execute("ALTER TABLE leads ADD COLUMN phone TEXT")
    a.reg.execute("ALTER TABLE leads ADD COLUMN cell_phone TEXT")
    a.reg.execute("UPDATE leads SET cell_phone=? WHERE dot_number='A1'", (PHONE,))
    a.reg.commit()
    if state != "missing":
        grant(a, PHONE, "sms")
    if state == "withdrawn":
        a.s.permission_withdraw(a.db, PHONE, "sms", "offline opt-out")
        a.db.commit()
    calls = []

    def fake_client(service, **kwargs):
        assert service == "sns"
        return SimpleNamespace(publish=lambda **kw: calls.append(kw["PhoneNumber"]) or {"MessageId": "fake"})

    monkeypatch.setattr(boto3, "client", fake_client)
    try:
        api_send_lead_sms({"dot_number": "A1", "body": "Synthetic test only"})
    except HTTPException as exc:
        assert state != "affirmative" and exc.status_code in (400, 403, 409, 422)
    assert calls == ([PHONE] if state == "affirmative" else []), (state, calls)


def sent_token(a):
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL]
    token = a.db.execute("SELECT tracking_token FROM sent_messages WHERE recipient=?", (EMAIL,)).fetchone()[0]
    assert token
    return token


def test_footer_get_does_not_withdraw_permission(eligible):
    a = eligible
    token = sent_token(a)
    assert not a.s.is_blocked(a.db, EMAIL)
    a.s.unsubscribe_get(token)
    assert not a.s.is_blocked(a.db, EMAIL), "Fetching a URL alone suppressed the address"
    assert a.s.permission_record(a.db, EMAIL, "email")["status"] == "affirmative"


def test_repeated_unsubscribe_post_remains_effective(eligible):
    # Handler-level control only. Also test actual MIME headers and HTTP request
    # bodies, response codes, redirects and browser confirmation in integration.
    a = eligible
    token = sent_token(a)
    for _ in range(2):
        result = a.s.unsubscribe_post(token)
        assert 200 <= result.status_code < 300
        assert a.s.is_blocked(a.db, EMAIL)
        assert a.s.permission_record(a.db, EMAIL, "email")["status"] == "withdrawn"
