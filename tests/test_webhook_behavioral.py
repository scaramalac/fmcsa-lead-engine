"""Webhook-path behavioral test: /api/ses/events must process bounces identically to
process_ses_payload — the inline copy diverged once and NameError-ed live bounces."""
import os, sys, json
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_suppression_behavioral import env, seed_send  # noqa: F401


def test_webhook_bounce_processes_through_shared_path(env, monkeypatch):
    seed_send(env)
    import app.ses as ses
    monkeypatch.setattr(ses, "verify_sns_signature", lambda payload: True)
    monkeypatch.setenv("SES_WEBHOOK_TOKEN", "test-token")
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(ses.router)
    client = TestClient(app)
    payload = {
        "Type": "Notification",
        "MessageId": "mid-1",
        "Message": json.dumps({
            "notificationType": "Bounce",
            "bounce": {"bounceType": "Permanent", "bounceSubType": "NoEmail",
                       "bouncedRecipients": [{"emailAddress": "carrier@example.com", "diagnosticCode": "550 5.1.1 user unknown"}]},
        }),
    }
    resp = client.post("/api/ses/events?token=test-token", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body.get("notification_type") == "Bounce", body
    conn = env["db"]()
    sm = conn.execute("SELECT bounced_at, bounce_detail FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    conn.close()
    assert sm["bounced_at"], "webhook path must stamp bounced_at"
    assert sm["bounce_detail"].startswith("NoEmail|"), f"webhook path must capture subtype: {sm['bounce_detail']}"
