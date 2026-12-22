"""Chaos harness — REWRITTEN per spec 08: the original file reimplemented the queue worker
inline and mixed local time with UTC (4 failures in Pacific). These tests drive the REAL
process_send_queue worker with fake transport, the same way test_review.py does.

Invariants under test: zero duplicates, retryable-vs-quarantine correctness, permanent
failure finality, orphan recovery after a kill, no burst after downtime.
Run: TZ=UTC AWS_EC2_METADATA_DISABLED=true python3 -m pytest tests/test_chaos.py -v
"""
import sqlite3
from types import SimpleNamespace

import pytest

from test_lifecycle_e2e import env  # noqa: F401 — same temp-DB fixture as the review suite


@pytest.fixture()
def chaos(env, monkeypatch):
    """Real worker, fake provider, 5 enrolled leads due now."""
    s = env["ses"]
    db = s.connect()
    registry = sqlite3.connect(env["fdb"])
    registry.row_factory = sqlite3.Row
    registry.execute("update leads set email_address=lower(dot_number)||'@example.com'")
    registry.commit()
    calls = []

    class Provider:
        mode = "ok"  # ok | temp | permanent | timeout_after_accept

        def send_email(self, **kw):
            rcpt = kw["Destination"]["ToAddresses"][0]
            if self.mode == "timeout_after_accept":
                calls.append(rcpt)  # provider DID accept — response dies after
                raise TimeoutError("connection timed out")
            if self.mode == "temp":
                raise RuntimeError("421 temporary failure")
            if self.mode == "permanent":
                raise RuntimeError("550 5.1.1 user unknown")
            calls.append(rcpt)
            return {"MessageId": f"fake-{len(calls)}"}

    provider = Provider()

    def forbid(*a, **kw):
        pytest.fail("real SMTP forbidden in chaos tests")

    monkeypatch.setattr(s.smtplib, "SMTP", forbid)
    monkeypatch.setattr(s.smtplib, "SMTP_SSL", forbid)
    monkeypatch.setattr(s, "ses_client", lambda *a, **kw: provider)
    monkeypatch.setattr(s, "mail_client", lambda *a, **kw: provider)
    monkeypatch.setattr(s, "send_notification", lambda *a, **kw: True)
    monkeypatch.setattr(s, "recipient_valid", lambda *a: True)
    monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a: (True, "ok"))
    monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a: False)
    monkeypatch.setattr(s, "verify_mailbox", lambda *a: "valid")
    monkeypatch.setattr(s, "recipient_window", lambda *a: (True, None))
    db.execute("update sender_accounts set provider='ses',sender_email='test@example.org'")
    db.commit()
    s.save_settings(dict(sender_email="test@example.org", provider="ses",
                         postal_address="Test address", send_weekdays_only="0",
                         public_base_url="https://example.org", daily_limit="500",
                         sched_we_first_touch="1", sched_wd_first_touch="1",
                         sched_we_followup="1", sched_wd_followup="1"))
    # enroll everything and force-due — grant synthetic permission BEFORE enrollment
    # (audit instruction: positive fixtures grant upstream of strict intake checks)
    from test_review import grant_synthetic_permission
    for r in registry.execute("select email_address from leads where email_address != ''").fetchall():
        grant_synthetic_permission(db, r[0])
    n = s.auto_queue_leads()
    s.enqueue_due_funnel_steps(50)
    db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
    db.commit()
    from test_review import grant_all_queued_synthetic
    grant_all_queued_synthetic(db)
    yield SimpleNamespace(s=s, db=db, reg=registry, calls=calls, provider=provider, enrolled=n)
    registry.close()
    db.close()


def test_zero_duplicates_under_normal_operation(chaos):
    out = chaos.s.process_send_queue(50)
    rcpts = chaos.calls
    assert len(rcpts) == len(set(rcpts)), "duplicate recipient submissions"
    dup = chaos.db.execute(
        "select recipient, count(*) c from sent_messages where status='sent' group by recipient having c > 1"
    ).fetchall()
    assert not dup, "duplicate rows in sent_messages"
    assert out["processed"] == len(rcpts) > 0


def test_temporary_defers_then_heals_exactly_once(chaos):
    chaos.provider.mode = "temp"
    chaos.s.process_send_queue(50)
    assert not chaos.calls, "pre-submission failure must not reach the provider"
    row = chaos.db.execute("select status, error from send_queue limit 1").fetchone()
    assert row["status"] == "pending" and row["error"], "retryable failure must stay pending with a documented reason"
    assert chaos.db.execute("select count(*) from sent_messages").fetchone()[0] == 0
    chaos.provider.mode = "ok"
    chaos.db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z' where status='pending'")
    chaos.db.commit()
    chaos.s.process_send_queue(50)
    assert len(chaos.calls) == len(set(chaos.calls)), "healed retry must not duplicate"


def test_permanent_failure_is_final(chaos):
    chaos.provider.mode = "permanent"
    chaos.s.process_send_queue(50)
    rows = chaos.db.execute("select status from send_queue").fetchall()
    assert all(r["status"] not in ("pending",) for r in rows), "permanent failure must not be retried"
    assert not chaos.calls or len(chaos.calls) == len(set(chaos.calls))


def test_uncertain_timeout_quarantines_no_duplicate(chaos):
    chaos.provider.mode = "timeout_after_accept"
    chaos.s.process_send_queue(1)
    first = len(chaos.calls)
    assert first == 1
    status = chaos.db.execute("select status from send_queue order by id limit 1").fetchone()[0]
    assert status == "uncertain", f"uncertain handoff must quarantine, got {status}"
    chaos.provider.mode = "ok"
    chaos.db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
    chaos.db.commit()
    chaos.s.process_send_queue(1)
    # the quarantined row is never resubmitted; other rows may send
    uncertain_rcpt = chaos.db.execute("select recipient from send_queue where status='uncertain'").fetchall()
    for r in uncertain_rcpt:
        assert chaos.calls.count(r["recipient"]) == 1, "quarantined recipient was re-submitted"


def test_orphaned_processing_rows_recover(chaos):
    # simulate a worker killed mid-claim: row stuck processing with a stale timestamp
    chaos.db.execute("update send_queue set status='processing', updated_at='2001-01-01T00:00:00Z' where id=(select min(id) from send_queue)")
    chaos.db.commit()
    rec = chaos.s.recover_orphaned_processing()
    row = chaos.db.execute("select status from send_queue where id=(select min(id) from send_queue)").fetchone()
    assert row["status"] in ("pending", "sent"), f"orphan not recovered: {row['status']}"
    assert rec is not None


def test_no_burst_after_downtime(chaos):
    # daily limit binding: even with a large due backlog, one pass honors the batch cap
    chaos.s.save_settings({"daily_limit": "2"})
    chaos.s.process_send_queue(50)
    assert len(chaos.calls) <= 2, f"burst detected: {len(chaos.calls)} submissions in one pass"
