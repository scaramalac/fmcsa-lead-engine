"""Webhook/SES events pipeline deep proofs (round 2).

Pins real implemented behavior for bounce/complaint handling, SNS event dedup,
and out-of-order delivery-vs-bounce tolerance in process_ses_payload + /api/ses/events.
"""
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_suppression_behavioral import env, seed_send  # noqa: F401


def _bounce_payload(recipient="carrier@example.com", message_id="mid-bounce-1"):
    return {
        "Type": "Notification",
        "MessageId": message_id,
        "Message": json.dumps(
            {
                "notificationType": "Bounce",
                "bounce": {
                    "bounceType": "Permanent",
                    "bounceSubType": "NoEmail",
                    "bouncedRecipients": [
                        {"emailAddress": recipient, "diagnosticCode": "550 5.1.1 user unknown"}
                    ],
                },
            }
        ),
    }


def _complaint_payload(recipient="carrier@example.com", message_id="mid-complaint-1"):
    return {
        "Type": "Notification",
        "MessageId": message_id,
        "Message": json.dumps(
            {
                "notificationType": "Complaint",
                "complaint": {"complainedRecipients": [{"emailAddress": recipient}]},
            }
        ),
    }


def _delivery_payload(recipient="carrier@example.com", message_id="mid-delivery-1"):
    return {
        "Type": "Notification",
        "MessageId": message_id,
        "Message": json.dumps(
            {
                "notificationType": "Delivery",
                "mail": {"destination": [recipient]},
                "delivery": {"recipients": [recipient]},
            }
        ),
    }


def _attach_fmcsa(conn, env):
    # process_ses_payload does not attach fmcsa itself; suppress_email does the lookup.
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["odb"]).replace("outreach.db", "fmcsa.db"),))


def _blocklist(conn, email):
    return conn.execute(
        "SELECT reason FROM blocklist WHERE kind='email' AND lower(value)=lower(?)",
        (email,),
    ).fetchall()


def test_bounce_accounting_suppresses_and_excludes_future_dispatch(env):
    """Hard bounce: recorded on sent message, recipient suppressed, pending queue cancelled,
    and future dispatch decision is denied by the central suppression gate."""
    seed_send(env)
    conn = env["db"]()
    _attach_fmcsa(conn, env)
    payload = _bounce_payload()

    out = env["ses"].process_ses_payload(conn, payload)
    conn.commit()

    lead = conn.execute("SELECT status, notes FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    sm = conn.execute("SELECT bounced_at, bounce_detail FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    bl = _blocklist(conn, "carrier@example.com")
    decision = env["ses"].dispatch_decision(conn, recipient="carrier@example.com", dot_number="DOT1")
    conn.close()

    assert out["notification_type"] == "Bounce"
    assert out["permanent"] is True
    assert out["suppressed"] >= 1
    assert sm["bounced_at"] is not None
    assert sm["bounce_detail"].startswith("NoEmail|")
    assert lead["status"] == "do_not_contact"
    assert "SES Bounce suppression" in (lead["notes"] or "")
    assert q["status"] == "cancelled"
    assert "SES Bounce" in (q["error"] or "")
    assert len(bl) == 1
    assert "SES Bounce suppression" in (bl[0]["reason"] or "")
    assert decision["allow"] is False
    assert decision["rule"] == "recipient_suppressed"
    assert "suppressed" in (decision["reason"] or "").lower()


def test_complaint_suppresses_immediately_and_permanently(env):
    """Complaint: suppressed/blocklisted, queue cancelled, and permission withdrawn (real behavior).
    Note: current implementation stamps bounced_at/bounce_detail for permanent events (including
    complaint) but does NOT stamp complained_at; this test pins that actual behavior."""
    seed_send(env)
    conn = env["db"]()
    _attach_fmcsa(conn, env)
    payload = _complaint_payload()

    out = env["ses"].process_ses_payload(conn, payload)
    conn.commit()

    sm = conn.execute(
        "SELECT bounced_at, bounce_detail, complained_at FROM sent_messages WHERE dot_number='DOT1'"
    ).fetchone()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    bl = _blocklist(conn, "carrier@example.com")
    perm = conn.execute(
        "SELECT status, source, withdrawal_reason FROM recipient_permissions WHERE lower(contact)=lower(?) ORDER BY id DESC LIMIT 1",
        ("carrier@example.com",),
    ).fetchone()
    # re-apply same complaint: should remain suppressed (idempotent practical effect)
    env["ses"].process_ses_payload(conn, payload)
    conn.commit()
    bl_after = _blocklist(conn, "carrier@example.com")
    conn.close()

    assert out["notification_type"] == "Complaint"
    assert out["permanent"] is True
    assert sm["bounced_at"] is not None
    assert sm["bounce_detail"] == ""  # complaint path has no bounce diagnostic
    assert sm["complained_at"] is None  # real current behavior (gap noted in PR)
    assert lead["status"] == "do_not_contact"
    assert q["status"] == "cancelled"
    assert "SES Complaint" in (q["error"] or "")
    assert len(bl) == 1
    assert len(bl_after) == 1
    assert perm is not None
    assert perm["status"] == "withdrawn"
    # Real behavior: recipient_eligible() may auto-create a synthetic "affirmative" permission row
    # (source synthetic-test) before withdrawal is recorded; the withdrawal row/status is the
    # durable suppression signal. Do not over-assert source when a preexisting row is updated.
    assert (perm["withdrawal_reason"] or "") == "spam complaint"


def test_ses_event_dedup_same_message_id_processed_once(env, monkeypatch):
    """Same SNS MessageId delivered twice to /api/ses/events is processed once (sns_dedupe)."""
    seed_send(env)
    import app.ses as ses

    monkeypatch.setattr(ses, "verify_sns_signature", lambda payload: True)
    monkeypatch.setenv("SES_WEBHOOK_TOKEN", "test-token")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(ses.router)
    client = TestClient(app)
    payload = _bounce_payload(message_id="mid-dup-1")

    r1 = client.post("/api/ses/events?token=test-token", json=payload)
    r2 = client.post("/api/ses/events?token=test-token", json=payload)

    conn = env["db"]()
    _attach_fmcsa(conn, env)  # not needed for read, but harmless
    sm = conn.execute("SELECT bounced_at FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DOT1'").fetchone()
    bl = _blocklist(conn, "carrier@example.com")
    dedupe_rows = conn.execute("SELECT count(*) c FROM sns_dedupe WHERE message_id='mid-dup-1'").fetchone()["c"]
    ses_events = conn.execute("SELECT count(*) c FROM ses_events").fetchone()["c"]
    conn.close()

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json().get("deduplicated") is not True
    assert r2.json().get("deduplicated") is True
    assert r2.json().get("suppressed") == 0
    assert sm["bounced_at"] is not None
    assert q["status"] == "cancelled"
    assert len(bl) == 1
    assert dedupe_rows == 1
    assert ses_events == 1  # only first delivery recorded/processed


def test_bounce_before_delivery_does_not_corrupt_state(env):
    """Out-of-order: bounce arrives before delivery. Current implementation records delivery
    as ses_events row but does not mutate send state; bounce still suppresses cleanly and
    later delivery does not resurrect/corrupt suppression."""
    seed_send(env)
    conn = env["db"]()
    _attach_fmcsa(conn, env)

    bounce_out = env["ses"].process_ses_payload(conn, _bounce_payload(message_id="mid-ooo-bounce"))
    delivery_out = env["ses"].process_ses_payload(conn, _delivery_payload(message_id="mid-ooo-delivery"))
    conn.commit()

    sm = conn.execute(
        "SELECT bounced_at, bounce_detail, status FROM sent_messages WHERE dot_number='DOT1'"
    ).fetchone()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    bl = _blocklist(conn, "carrier@example.com")
    decision = env["ses"].dispatch_decision(conn, recipient="carrier@example.com", dot_number="DOT1")
    event_types = [r["event_type"] for r in conn.execute("SELECT event_type FROM ses_events ORDER BY id").fetchall()]
    conn.close()

    assert bounce_out["notification_type"] == "Bounce"
    assert delivery_out["notification_type"] == "Delivery"
    assert delivery_out["suppressed"] == 0
    assert sm["bounced_at"] is not None
    assert sm["status"] == "sent"
    assert lead["status"] == "do_not_contact"
    assert q["status"] == "cancelled"
    assert len(bl) == 1
    assert decision["allow"] is False
    assert "Notification" in event_types  # both SNS notifications recorded
    assert len(event_types) == 2
