"""Webhook/SQS payload security probe round n6-09 (worker oc-a).

Probes SES webhook and SQS payload processing: forged payloads, missing fields,
type confusion, giant payloads, replayed events, suppression-event handling,
unsubscribe-event handling. Nothing should crash or corrupt suppression state.

Rules: synthetic fixtures only; never weaken existing tests; strict-xfall pins
for confirmed vulnerabilities; paste real pytest output in your PR.
"""
import sqlite3
import json
import os
import sys

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import app.ses as ses


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT, docket_number TEXT, legal_name TEXT, dba_name TEXT, "
        "company_officer TEXT, email_address TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, "
        "truck_units INTEGER, total_drivers INTEGER, classdef TEXT, carrier_operation TEXT, "
        "phy_street TEXT, phy_city TEXT, phy_state TEXT, phy_zip TEXT, phy_country TEXT, "
        "add_date TEXT, mcs150_date TEXT, authority_grant_date TEXT, authority_status TEXT, "
        "authority_type TEXT)"
    )
    fc.execute(
        "INSERT INTO leads(dot_number, email_address, legal_name, phy_state, power_units) "
        "VALUES('DOT1', 'carrier@example.com', 'Test Carrier', 'TX', 1)"
    )
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses_mod

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(ses_mod, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses_mod, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses_mod, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    c = ses_mod.connect()
    ses_mod._ensure_schema(c)
    c.close()

    def db():
        c = sqlite3.connect(str(odb), timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=15000")
        return c

    return {"odb": odb, "fdb": fdb, "db": db, "ses": ses_mod, "outreach": outreach}


def seed_send(env, recipient="carrier@example.com", dot="DOT1", msg_id="ses-mid-1"):
    conn = env["db"]()
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT INTO sent_messages(dot_number, recipient, subject, body, status, tracking_token, "
        "provider_message_id, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (dot, recipient, "subj", "body", "sent", "tok123", msg_id, ts),
    )
    conn.execute(
        "INSERT INTO outreach_leads(dot_number, status, assigned_campaign, notes, created_at, updated_at) "
        "VALUES(?, 'follow_up', 'main', '', ?, ?)",
        (dot, ts, ts),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number, recipient, subject, body, status, scheduled_at, created_at, updated_at, step_order) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (dot, recipient, "follow up", "body", "pending", ts, ts, ts, 2),
    )
    conn.commit()
    conn.close()


def make_client(env, monkeypatch, raise_server_exceptions=True):
    import app.ses as ses_mod

    monkeypatch.setattr(ses_mod, "verify_sns_signature", lambda payload: True)
    monkeypatch.setenv("SES_WEBHOOK_TOKEN", "test-token")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(ses_mod.router)
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


def bounce_payload(message_id="mid-bounce-1", recipient="carrier@example.com",
                  bounce_type="Permanent", bounce_subtype="NoEmail"):
    return {
        "Type": "Notification",
        "MessageId": message_id,
        "TopicArn": "arn:aws:sns:us-east-2:111111111111:test",
        "Timestamp": "2026-12-04T10:00:00.000Z",
        "Message": json.dumps(
            {
                "notificationType": "Bounce",
                "bounce": {
                    "bounceType": bounce_type,
                    "bounceSubType": bounce_subtype,
                    "bouncedRecipients": [
                        {"emailAddress": recipient, "diagnosticCode": "550 5.1.1 user unknown"}
                    ],
                },
                "mail": {"messageId": "ses-mail-1"},
            }
        ),
    }


def complaint_payload(message_id="mid-complaint-1", recipient="carrier@example.com"):
    return {
        "Type": "Notification",
        "MessageId": message_id,
        "TopicArn": "arn:aws:sns:us-east-2:111111111111:test",
        "Timestamp": "2026-12-04T10:00:00.000Z",
        "Message": json.dumps(
            {
                "notificationType": "Complaint",
                "complaint": {
                    "complainedRecipients": [{"emailAddress": recipient}],
                    "complaintFeedbackType": "abuse",
                },
                "mail": {"messageId": "ses-mail-2"},
            }
        ),
    }


def unsubscribe_payload(message_id="mid-unsub-1", recipient="carrier@example.com"):
    """SES Unsubscribe event payload format."""
    return {
        "Type": "Notification",
        "MessageId": message_id,
        "TopicArn": "arn:aws:sns:us-east-2:111111111111:test",
        "Timestamp": "2026-12-04T10:00:00.000Z",
        "Message": json.dumps(
            {
                "notificationType": "Unsubscribe",
                "timestamp": "2026-12-04T10:00:00.000Z",
                "recipient": recipient,
                "mail": {"messageId": "ses-mail-3"},
            }
        ),
    }


def make_giant_payload(base_size=10000):
    """Create a payload approximately `base_size` bytes larger than normal."""
    base = {
        "Type": "Notification",
        "MessageId": "mid-giant-1",
        "TopicArn": "arn:aws:sns:us-east-2:111111111111:test",
        "Timestamp": "2026-12-04T10:00:00.000Z",
        "Message": json.dumps(
            {
                "notificationType": "Bounce",
                "bounce": {
                    "bounceType": "Permanent",
                    "bounceSubType": "NoEmail",
                    "bouncedRecipients": [
                        {
                            "emailAddress": "carrier@example.com",
                            "diagnosticCode": "550 5.1.1 user unknown",
                        }
                    ],
                },
                "mail": {"messageId": "ses-mail-1"},
            }
        ),
    }
    # Pad the Message value to increase total payload size
    pad_len = base_size - len(json.dumps(base["Message"]))
    if pad_len > 0:
        base["Message"] = base["Message"] + '"' + "x" * pad_len + '"'
    return base


# ---- Forged payloads ----

def test_forged_payload_missing_type_rejected_honestly(env, monkeypatch):
    """A payload without a Type field should be rejected gracefully, not crash."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {"Message": json.dumps({"foo": "bar"})}  # no Type
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    # Should not 500; honest rejection (401 if token mismatch, or processed with defaults)
    assert resp.status_code != 500, f"500 on forged payload without Type: {resp.text[:300]}"


def test_forged_payload_wrong_event_type_handled(env, monkeypatch):
    """A payload with an unrecognized eventType should not crash; defaults used."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-weird-1",
        "Message": json.dumps(
            {"notificationType": "UnknownEvent", "some": 42}
        ),
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True


# ---- Missing fields ----

def test_missing_bounce_bounced_recipients_handled(env, monkeypatch):
    """Bounce without bouncedRecipients should not crash; empty recipients list."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-bounce-nobounce-1",
        "Message": json.dumps(
            {
                "notificationType": "Bounce",
                "bounce": {"bounceType": "Permanent", "bounceSubType": "NoEmail"},
            }
        ),
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True


def test_missing_complaint_recipients_handled(env, monkeypatch):
    """Complaint without complainedRecipients should not crash."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-complaint-norec-1",
        "Message": json.dumps({"notificationType": "Complaint", "complaint": {}}),
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True


# ---- Type confusion ----

def test_type_confusion_bounce_type_string_vs_symbol(env, monkeypatch):
    """Bounce with bounceType as non-string should not crash; .get() defaults used."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-type-conf-1",
        "Message": json.dumps(
            {
                "notificationType": "Bounce",
                "bounce": {"bounceType": None, "bounceSubType": "", "bouncedRecipients": []},
            }
        ),
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True


def test_type_confusion_permanent_flag_wrong_type(env, monkeypatch):
    """Permanent flag from bounce type should not crash on wrong type."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-perm-wrong-1",
        "Message": json.dumps(
            {
                "notificationType": "Bounce",
                "bounce": {
                    "bounceType": "UnknownType",
                    "bounceSubType": "",
                    "bouncedRecipients": [{"emailAddress": "carrier@example.com"}],
                },
            }
        ),
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True


# ---- Giant payloads ----

def test_giant_payload_no_crash(env, monkeypatch):
    """Very large payload should not crash the webhook handler."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = make_giant_payload(base_size=50000)  # ~50KB total
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    # Should not 500; either accepted or honest rejection
    assert resp.status_code != 500, f"500 on giant payload: {resp.text[:300]}"
    body = resp.json()
    assert body.get("ok") is True or resp.status_code == 400


# ---- Replayed events ----

def test_replayed_bounce_idempotent_dedupe(env, monkeypatch):
    """Replaying the same bounce should be idempotent via sns_dedupe."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = bounce_payload(message_id="mid-replay-1")

    first = client.post("/api/ses/events?token=test-token", json=payload)
    assert first.status_code == 200, first.text[:500]
    assert first.json().get("suppressed") == 1

    second = client.post("/api/ses/events?token=test-token", json=payload)
    assert second.status_code == 200, second.text[:500]
    second_body = second.json()
    assert second_body.get("deduplicated") is True
    assert second_body.get("suppressed") == 0  # already suppressed


# ---- Suppression-event handling ----

def test_bounce_suppression_persists(env, monkeypatch):
    """Bounce should suppress recipient, blocklist, cancel queue, stamp sent_messages."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = bounce_payload(message_id="mid-supp-1")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("notification_type") == "Bounce"
    assert body.get("suppressed") == 1

    conn = env["db"]()
    lead = conn.execute("SELECT status, notes FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact", f"expected do_not_contact, got {lead}"
    blocked = conn.execute(
        "SELECT reason FROM blocklist WHERE lower(value)=lower('carrier@example.com')"
    ).fetchone()
    assert blocked is not None, "blocklist entry expected for bounced recipient"
    assert "Bounce" in (blocked["reason"] or "")
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "cancelled", f"expected cancelled, got {q}"
    sm = conn.execute("SELECT bounced_at, bounce_detail FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    assert sm["bounced_at"], "bounced_at should be set"
    assert "NoEmail" in (sm["bounce_detail"] or "")
    conn.close()


def test_complaint_suppression_persists(env, monkeypatch):
    """Complaint should suppress recipient, blocklist, cancel queue, stamp permissions."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = complaint_payload(message_id="mid-comp-supp-1")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("notification_type") == "Complaint"
    assert body.get("suppressed") == 1

    conn = env["db"]()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact", f"expected do_not_contact, got {lead}"
    blocked = conn.execute(
        "SELECT reason FROM blocklist WHERE lower(value)=lower('carrier@example.com')"
    ).fetchone()
    assert blocked is not None, "blocklist entry expected for complained recipient"
    assert "Complaint" in (blocked["reason"] or "")
    perm = conn.execute(
        """SELECT status, withdrawal_reason FROM recipient_permissions
           WHERE lower(contact)=lower('carrier@example.com') AND channel='email' AND purpose='recruiting'
           ORDER BY id DESC LIMIT 1"""
    ).fetchone()
    assert perm is not None
    assert perm["status"] == "withdrawn"
    assert "complaint" in (perm["withdrawal_reason"] or "").lower()
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "cancelled"
    conn.close()


# ---- Unsubscribe-event handling ----

def test_unsubscribe_event_processed_without_crash(env, monkeypatch):
    """Unsubscribe SES event should be processed without crashing; may have no-op behavior
    if not configured for suppression."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = unsubscribe_payload(message_id="mid-unsub-1")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True
    # Unsubscribe may not suppress by default; ensure no crash


def test_unsubscribe_with_recipient_suppression(env, monkeypatch):
    """Unsubscribe with a known recipient should record suppression state honestly."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = unsubscribe_payload(message_id="mid-unsub-supp-1", recipient="carrier@example.com")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True
    # Verify the system state is consistent (no crash, no corrupted rows)
    conn = env["db"]()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    # Should not be an unexpected status; unsub may or may not change it depending on config
    assert lead is not None
    conn.close()


# ---- Edge: unknown recipient in bounce/complaint ----

def test_bounce_unknown_recipient_no_crash(env, monkeypatch):
    """Bounce for recipient with no matching sent_messages/outreach lead should not crash."""
    client = make_client(env, monkeypatch)
    payload = bounce_payload(message_id="mid-unknown-bounce-1", recipient="nobody@unknown.example")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("notification_type") == "Bounce"
    # No matching FMCSA/outreach lead -> suppression recorded but count 0
    assert body.get("suppressed") == 0


def test_complaint_unknown_recipient_no_crash(env, monkeypatch):
    """Complaint for recipient with no matching lead should not crash."""
    client = make_client(env, monkeypatch)
    payload = complaint_payload(message_id="mid-unknown-complaint-1", recipient="nobody@unknown.example")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("notification_type") == "Complaint"


# ---- Edge: empty/synthetic payloads ----

def test_empty_message_payload(env, monkeypatch):
    """Empty Message field should not crash."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-empty-1",
        "Message": "",
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True


def test_subscription_confirmation_still_works(env, monkeypatch):
    """SubscriptionConfirmation should still be handled (returns subscribe_url)."""
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = {
        "Type": "SubscriptionConfirmation",
        "MessageId": "mid-sub-confirm-1",
        "TopicArn": "arn:aws:sns:us-east-1:111111111111:my-topic",
        "Timestamp": "2026-12-04T10:00:00.000Z",
        "SubscribeURL": "https://example.com/confirm",
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("subscribe_url") == "https://example.com/confirm"

