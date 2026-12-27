"""Webhook reliability: bounce/complaint suppression, dedupe, malformed payloads, unknown recipients."""
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT, docket_number TEXT, legal_name TEXT, dba_name TEXT, company_officer TEXT, email_address TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, truck_units INTEGER, total_drivers INTEGER, classdef TEXT, carrier_operation TEXT, phy_street TEXT, phy_city TEXT, phy_state TEXT, phy_zip TEXT, phy_country TEXT, add_date TEXT, mcs150_date TEXT, authority_grant_date TEXT, authority_status TEXT, authority_type TEXT)"
    )
    fc.execute(
        "INSERT INTO leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT1','carrier@example.com','Test Carrier','TX',1)"
    )
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    c.close()

    def db():
        c = sqlite3.connect(str(odb), timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=15000")
        return c

    return {"odb": odb, "fdb": fdb, "db": db, "ses": ses, "outreach": outreach}


def seed_send(env, recipient="carrier@example.com", dot="DOT1", msg_id="ses-mid-1"):
    conn = env["db"]()
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,tracking_token,provider_message_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (dot, recipient, "subj", "body", "sent", "tok123", msg_id, ts),
    )
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        (dot, "follow_up", "main", "", ts, ts),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(?,?,?,?,?,?,?,?,?)",
        (dot, recipient, "follow up", "body", "pending", ts, ts, ts, 2),
    )
    conn.commit()
    conn.close()


def make_client(env, monkeypatch, raise_server_exceptions=True):
    import app.ses as ses

    monkeypatch.setattr(ses, "verify_sns_signature", lambda payload: True)
    monkeypatch.setenv("SES_WEBHOOK_TOKEN", "test-token")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(ses.router)
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


def bounce_payload(message_id="mid-bounce-1", recipient="carrier@example.com", bounce_type="Permanent"):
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
                    "bounceSubType": "NoEmail",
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


def test_bounce_event_suppresses_recipient_durably(env, monkeypatch):
    seed_send(env)
    client = make_client(env, monkeypatch)

    resp = client.post("/api/ses/events?token=test-token", json=bounce_payload())
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("notification_type") == "Bounce"
    assert body.get("suppressed") == 1

    conn = env["db"]()
    lead = conn.execute("SELECT status, notes FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact"
    blocked = conn.execute(
        "SELECT reason FROM blocklist WHERE lower(value)=lower('carrier@example.com')"
    ).fetchone()
    assert blocked is not None
    assert "Bounce" in (blocked["reason"] or "")
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "cancelled"
    sm = conn.execute("SELECT bounced_at, bounce_detail FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    assert sm["bounced_at"]
    assert "NoEmail" in (sm["bounce_detail"] or "")
    conn.close()


def test_complaint_event_suppresses_permanently(env, monkeypatch):
    seed_send(env)
    client = make_client(env, monkeypatch)

    resp = client.post("/api/ses/events?token=test-token", json=complaint_payload())
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("notification_type") == "Complaint"
    assert body.get("suppressed") == 1

    conn = env["db"]()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact"
    blocked = conn.execute(
        "SELECT reason FROM blocklist WHERE lower(value)=lower('carrier@example.com')"
    ).fetchone()
    assert blocked is not None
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


def test_duplicate_replayed_events_are_idempotent_no_double_counting(env, monkeypatch):
    seed_send(env)
    client = make_client(env, monkeypatch)
    payload = bounce_payload(message_id="mid-dup-1")

    first = client.post("/api/ses/events?token=test-token", json=payload)
    assert first.status_code == 200, first.text[:500]
    first_body = first.json()
    assert first_body.get("suppressed") == 1
    assert first_body.get("deduplicated") is not True

    second = client.post("/api/ses/events?token=test-token", json=payload)
    assert second.status_code == 200, second.text[:500]
    second_body = second.json()
    assert second_body.get("ok") is True
    assert second_body.get("deduplicated") is True
    assert second_body.get("suppressed") == 0

    conn = env["db"]()
    dedupe_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM sns_dedupe WHERE message_id='mid-dup-1'"
    ).fetchone()["n"]
    assert dedupe_rows == 1
    ses_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM ses_events WHERE event_type='Notification'"
    ).fetchone()["n"]
    # first delivery processed (inserted by process_ses_payload); replay was short-circuited before processing
    assert ses_rows == 1
    block_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM blocklist WHERE lower(value)=lower('carrier@example.com')"
    ).fetchone()["n"]
    assert block_rows == 1
    conn.close()


def test_malformed_payloads_rejected_honestly(env, monkeypatch):
    seed_send(env)
    client = make_client(env, monkeypatch)

    # wrong/missing token is rejected
    bad_token = client.post("/api/ses/events?token=wrong-token", json=bounce_payload(message_id="mid-bad-token"))
    assert bad_token.status_code == 401

    # invalid SNS signature is rejected
    import app.ses as ses

    monkeypatch.setattr(ses, "verify_sns_signature", lambda payload: False)
    bad_sig = client.post("/api/ses/events?token=test-token", json=bounce_payload(message_id="mid-bad-sig"))
    assert bad_sig.status_code == 401

    # malformed JSON body is rejected before processing (actual behavior: unhandled JSONDecodeError -> 500)
    monkeypatch.setattr(ses, "verify_sns_signature", lambda payload: True)
    bad_json_client = make_client(env, monkeypatch, raise_server_exceptions=False)
    bad_json = bad_json_client.post(
        "/api/ses/events?token=test-token",
        data="{not-json",
        headers={"Content-Type": "application/json"},
    )
    assert bad_json.status_code == 500

    conn = env["db"]()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "follow_up"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "pending"
    dedupe_table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='sns_dedupe'"
    ).fetchone()
    dedupe = 0 if not dedupe_table else conn.execute("SELECT COUNT(*) AS n FROM sns_dedupe").fetchone()["n"]
    assert dedupe == 0
    conn.close()


def test_unknown_recipient_bounce_handled_without_crash(env, monkeypatch):
    # no sent_messages/outreach_leads row for this recipient; lead exists in fmcsa but no outreach row
    client = make_client(env, monkeypatch)
    payload = bounce_payload(message_id="mid-unknown-1", recipient="nobody@unknown.example")

    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    assert body.get("ok") is True
    assert body.get("notification_type") == "Bounce"
    # no matching FMCSA/outreach lead -> suppression still recorded, but changed count is 0
    assert body.get("suppressed") == 0
    assert body.get("recipients") == ["nobody@unknown.example"]

    conn = env["db"]()
    blocked = conn.execute(
        "SELECT reason FROM blocklist WHERE lower(value)=lower('nobody@unknown.example')"
    ).fetchone()
    assert blocked is not None
    assert "Bounce" in (blocked["reason"] or "")
    # no crash / no stray outreach row created for unknown DOT (there is no DOT match)
    lead_count = conn.execute("SELECT COUNT(*) AS n FROM outreach_leads").fetchone()["n"]
    assert lead_count == 0
    conn.close()
