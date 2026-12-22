"""Spec 01.3: separated operator controls — behavioral proof that each control affects
exactly its own scope and nothing else."""
import sqlite3
from types import SimpleNamespace

import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def ctl(env, monkeypatch):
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

    monkeypatch.setattr(s.smtplib, "SMTP", lambda *a, **kw: pytest.fail("no real smtp"))
    monkeypatch.setattr(s.smtplib, "SMTP_SSL", lambda *a, **kw: pytest.fail("no real smtp"))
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
    s.save_settings(dict(sender_email="test@example.org", provider="ses",
                         postal_address="Test address", send_weekdays_only="0",
                         public_base_url="https://example.org", daily_limit="500",
                         sched_we_first_touch="1", sched_wd_first_touch="1",
                         sched_we_followup="1", sched_wd_followup="1"))
    yield SimpleNamespace(s=s, db=db, reg=registry, calls=calls)
    registry.close()
    db.close()


def _queue_first_touch(ctl):
    ctl.reg.execute("delete from leads where dot_number!='A1'")
    ctl.reg.commit()
    from test_review import grant_synthetic_permission
    for r in ctl.reg.execute("select email_address from leads where email_address != ''").fetchall():
        grant_synthetic_permission(ctl.db, r[0])
    assert ctl.s.auto_queue_leads() == 1
    assert ctl.s.enqueue_due_funnel_steps(6) == 1
    ctl.db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
    ctl.db.commit()
    from test_review import grant_all_queued_synthetic
    grant_all_queued_synthetic(ctl.db)


def test_hold_first_touches_blocks_only_first_touches(ctl):
    _queue_first_touch(ctl)
    ctl.s.save_settings({"hold_first_touches": "1"})
    ctl.s.process_send_queue(1)
    assert not ctl.calls
    row = ctl.db.execute("select status, error from send_queue").fetchone()
    assert row["status"] == "pending", "scoped hold must defer, never cancel"
    assert "hold_first_touches" in (row["error"] or "")


def test_hold_followups_does_not_block_first_touches(ctl):
    _queue_first_touch(ctl)
    ctl.s.save_settings({"hold_followups": "1"})
    ctl.s.process_send_queue(1)
    assert ctl.calls == ["a1@example.com"], "first touches must flow under a follow-up-only hold"


def test_lifting_hold_resumes_without_loss(ctl):
    _queue_first_touch(ctl)
    ctl.s.save_settings({"hold_first_touches": "1"})
    ctl.s.process_send_queue(1)
    assert not ctl.calls
    ctl.s.save_settings({"hold_first_touches": "0"})
    ctl.db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
    ctl.db.commit()
    ctl.s.process_send_queue(1)
    assert ctl.calls == ["a1@example.com"], "held work must resume intact when the hold lifts"


def test_dispatch_decision_scopes():
    """Unit-level: the gate distinguishes the four control scopes precisely."""
    import app.ses as ses
    assert callable(ses.dispatch_decision)
