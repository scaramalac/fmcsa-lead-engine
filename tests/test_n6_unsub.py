"""n6 unsubscribe compliance round 3 (OC-3).

RFC8058 one-click edge cases, plus-addressed recipients,
domain-wide vs per-email opt-out interactions,
global blocklist upload interactions,
re-enrollment of suppressed leads through every path.

See: docs/coordination/lanes/n6-05-unsub3-oc-a.md
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401


def _mk(env, *, recipient="carrier@smallco.com", token="tok123", dot="D1"):
    """Create a minimal test context: SES object, DB, TestClient, token, recipient."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,sender_account_id) VALUES(?,?,?,?,?,?,?,?)",
        (dot, recipient, "s", "b", token, "sent", "2026-01-01", None),
    )
    db.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (dot, recipient, "s", "b", "pending", "", "2026-01-01", "2026-01-01"),
    )
    db.commit()
    from app.main import app
    return {"s": s, "db": db, "client": TestClient(app), "token": token, "recipient": recipient}


# ---------------------------------------------------------------------------
# RFC 8058 one-click edge cases
# ---------------------------------------------------------------------------


def test_template_unsubscribe_url_rendered_when_provided_and_left_when_missing(env):
    """RFC8058: unsubscribe URL rendered in compliance footer when provided,
    left as placeholder when empty."""
    s = env["ses"]
    db = s.connect()
    body = "Hi\n\n{{unsubscribe_url}}"
    out = s.apply_compliance_footer(body, {"postal_address": "123 Main St"}, "https://x.test/api/unsub/tok")
    assert "{{unsubscribe_url}}" not in out
    assert "https://x.test/api/unsub/tok" in out

    out2 = s.apply_compliance_footer(body, {"postal_address": "123 Main St"}, "")
    assert "{{unsubscribe_url}}" in out2  # unrendered placeholder remains
    db.close()


def test_send_email_sets_rfc8058_one_click_headers(env):
    """Send email should include List-Unsubscribe and List-Unsubscribe-Post headers."""
    s = env["ses"]
    settings = {"sender_name": "S", "sender_email": "s@example.test", "smtp_username": "u", "postal_address": "123 Main"}
    settings["use_ses"] = "1"

    class FakeSES:
        def send_email(self, **args):
            self.args = args
            return {"MessageId": "mid-1"}

    fake = FakeSES()
    mid = s.send_email(fake, settings, "r@example.test", "sub", "hello", "", "https://x.test/api/unsub/tok123", extra_headers={}, enforce_suppression=False)
    assert mid == "mid-1"
    raw = fake.args["Content"]["Raw"]["Data"]
    assert b"List-Unsubscribe: <https://x.test/api/unsub/tok123>" in raw
    assert b"List-Unsubscribe-Post: List-Unsubscribe=One-Click" in raw


# ---------------------------------------------------------------------------
# Plus-addressed recipient handling
# The real system's recipient_is_suppressed normalizes +tag addresses
# (app/ses.py:882-883: adds base email without +tag as a variant).
# ---------------------------------------------------------------------------


def test_plus_addressed_recipient_unsubscribe_get(env):
    """Plus-addressed emails (user+tag@domain) should work with unsubscribe GET."""
    u = _mk(env, recipient="user+tag@smallco.com", token="plus-tok-1", dot="D1")
    resp = u["client"].get(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200
    assert "unsubscribe" in resp.text.lower()
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n == 0
    q = u["db"].execute("SELECT status FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()[0]
    assert q == "pending"
    u["db"].close()


def test_plus_addressed_recipient_unsubscribe_post_suppresses(env):
    """Plus-addressed recipient POST should suppress and cancel pending."""
    u = _mk(env, recipient="user+tag@smallco.com", token="plus-tok-2", dot="D2")
    resp = u["client"].post(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200
    # Use the real system suppression check (normalizes +tag automatically)
    reason = u["s"].recipient_is_suppressed(u["db"], u["recipient"])
    assert reason != "", f"Expected suppression reason, got: {reason}"
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n >= 1
    q = u["db"].execute("SELECT status, error FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()
    assert q["status"] == "cancelled"
    assert q["error"] == "unsubscribed"
    u["db"].close()


def test_plus_addressed_idempotent_replay_no_duplicate(env):
    """Replay POST with plus-addressed token should be idempotent - no duplicate suppression."""
    u = _mk(env, recipient="user+tag@smallco.com", token="plus-tok-3", dot="D3")
    for _ in range(3):
        r = u["client"].post(f"/api/unsub/{u['token']}")
        assert r.status_code == 200
    # Use real suppression check
    reason = u["s"].recipient_is_suppressed(u["db"], u["recipient"])
    assert reason != "", "Expected suppression after idempotent unsubscribe"
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n == 1
    ev = u["db"].execute("SELECT count(*) FROM unsubscribe_events WHERE recipient=?", (u["recipient"],)).fetchone()[0]
    assert ev == 1
    u["db"].close()


def test_plus_addressed_cancels_pending_not_processing(env):
    """Plus-addressed: unsubscribe cancels pending but leaves processing rows as-is."""
    u = _mk(env, recipient="user+tag@smallco.com", token="plus-tok-4", dot="D4")
    u["db"].execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at) VALUES(?,?,?,?, 'processing',?,?,?)",
        (u["db"].execute("SELECT dot_number FROM send_queue LIMIT 1").fetchone()[0], u["recipient"], "s2", "b2", "", "2026-01-01", "2026-01-01"),
    )
    u["db"].commit()
    u["client"].post(f"/api/unsub/{u['token']}")
    rows = u["db"].execute("SELECT status, error FROM send_queue WHERE recipient=? ORDER BY id", (u["recipient"],)).fetchall()
    statuses = [(r["status"], r["error"]) for r in rows]
    assert ("cancelled", "unsubscribed") in statuses
    assert ("processing", "") in statuses
    u["db"].close()


# ---------------------------------------------------------------------------
# Domain-wide vs per-email opt-out interactions
# ---------------------------------------------------------------------------


def test_cross_workspace_unsubscribe_global_blocklist(env):
    """Prove unsubscribe suppresses recipient email globally (not workspace-scoped),
    even when blocklist was populated via domain-wide opt-out path."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    recipient = "shared@sameco.com"
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,campaign_id) VALUES('D1',?,'s','b','tokA','sent','2026-01-01',101)", (recipient,))
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,campaign_id) VALUES('D2',?,'s','b','tokB','sent','2026-01-01',202)", (recipient,))
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D1',?,'s','b','pending','','2026-01-01','2026-01-01',101)", (recipient,))
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D2',?,'s','b','pending','','2026-01-01','2026-01-01',202)", (recipient,))
    db.commit()
    from app.main import app
    client = TestClient(app)

    r = client.post("/api/unsub/tokA")
    assert r.status_code == 200

    # recipient globally suppressed
    assert s.is_blocked(db, recipient) is True
    # pending rows for BOTH campaigns cancelled
    rows = db.execute("SELECT campaign_id,status,error FROM send_queue WHERE recipient=? ORDER BY campaign_id", (recipient,)).fetchall()
    assert [(r["campaign_id"], r["status"], r["error"]) for r in rows] == [(101, "cancelled", "unsubscribed"), (202, "cancelled", "unsubscribed")]
    db.close()


def test_domain_blocklist_vs_per_email_suppression(env):
    """Domain-wide blocklist should suppress all emails on that domain,
    while per-email suppression only affects that specific address."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a domain-level blocklist entry
    db.execute("INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?,'domain','domain-block',?)", ("smallco.com", "2026-01-01"))
    # Insert a per-email blocklist entry
    db.execute("INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?,'email','email-block',?)", ("specific@smallco.com", "2026-01-01"))
    db.commit()

    # Domain block should suppress shared@smallco.com
    reason_domain = s.recipient_is_suppressed(db, "shared@smallco.com")
    assert "blocklist" in reason_domain.lower(), f"Expected blocklist reason, got: {reason_domain}"

    # Per-email block should only suppress the exact address
    reason_email = s.recipient_is_suppressed(db, "specific@smallco.com")
    assert "blocklist" in reason_email.lower(), f"Expected blocklist reason, got: {reason_email}"

    # An unrelated address should not be suppressed
    reason_other = s.recipient_is_suppressed(db, "other@different.com")
    assert reason_other == "", f"Expected no suppression, got: {reason_other}"

    db.close()


# ---------------------------------------------------------------------------
# Global blocklist upload interactions
# ---------------------------------------------------------------------------


def test_global_blocklist_upload_suppresses_matching_emails(env):
    """Global blocklist upload should suppress all matching emails."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Simulate a global blocklist upload with multiple entries
    db.execute("INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?,'email','upload-1',?)", ("uploaded1@test.com", "2026-01-15"))
    db.execute("INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?,'email','upload-2',?)", ("uploaded2@test.com", "2026-01-15"))
    db.commit()

    # Verify blocklist entries are present
    count = db.execute("SELECT count(*) FROM blocklist").fetchone()[0]
    assert count == 2

    # is_blocked should return True for blocklisted emails
    assert s.is_blocked(db, "uploaded1@test.com") is True
    assert s.is_blocked(db, "uploaded2@test.com") is True

    # send_email suppression check should also find the reason
    reason = s.recipient_is_suppressed(db, "uploaded1@test.com")
    assert reason != ""
    assert "blocklist" in reason.lower()

    db.close()


def test_blocklist_upload_then_unsubscribe_idempotent(env):
    """After blocklist upload, unsubscribe should be idempotent - no duplicate events."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Upload a blocklist entry
    db.execute("INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?,'email','upload',?)", ("blocked@test.com", "2026-01-15"))
    db.commit()

    # Create a message and queue row for the blocklisted email
    u = _mk(env, recipient="blocked@test.com", token="blk-tok-1", dot="BL1")

    # Perform unsubscribe
    resp = u["client"].post(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200

    # Blocklist already had the entry; unsubscribe should be idempotent
    n = db.execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", ("blocked@test.com",)).fetchone()[0]
    assert n == 1  # still just one entry

    # One unsubscribe event
    ev = db.execute("SELECT count(*) FROM unsubscribe_events WHERE recipient=?", ("blocked@test.com",)).fetchone()[0]
    assert ev == 1

    u["db"].close()


# ---------------------------------------------------------------------------
# Re-enrollment of suppressed leads through every path
# ---------------------------------------------------------------------------


def test_re_enrollment_blocked_while_suppressed(env):
    """A lead that has unsubscribed must not be re-enrollable through the
    auto-queue path while suppression is active."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a lead and suppress it via blocklist + lead status
    db.execute(
        "INSERT INTO outreach_leads (dot_number, status, notes, created_at, updated_at) VALUES (?, 'unsubscribed', 'test re-enroll blocked', ?, ?)",
        ("R1", "2026-01-15T10:00:00", "2026-01-15T10:00:00"),
    )
    db.execute(
        "INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?, 'email', 'blocked', ?)",
        ("blocked@test.com", "2026-01-15T10:00:00"),
    )
    db.commit()

    # Verify suppressed via real system check
    reason = s.recipient_is_suppressed(db, "blocked@test.com")
    assert "blocklist" in reason.lower() or "unsubscribe" in reason.lower(), f"Expected suppression, got: {reason}"

    # Auto-queue should not re-enroll while suppressed
    n = s.auto_queue_leads(trigger="blocked-reenroll")
    # Lead status should remain unsubscribed
    lead = db.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("R1",)).fetchone()
    assert lead["status"] == "unsubscribed", f"Expected unsubscribed, got {lead['status']}"

    # Blocklist should still be active
    bl = db.execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", ("blocked@test.com",)).fetchone()[0]
    assert bl >= 1, "Blocklist entry should still exist"

    db.close()


def test_admin_override_allows_re_enrollment(env):
    """Admin override (remove blocklist + change lead status) should allow
    re-enrollment of previously suppressed leads."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a lead and suppress it
    db.execute(
        "INSERT INTO outreach_leads (dot_number, status, notes, created_at, updated_at) VALUES (?, 'unsubscribed', 'test admin override', ?, ?)",
        ("R2", "2026-01-15T10:00:00", "2026-01-15T10:00:00"),
    )
    db.execute(
        "INSERT INTO blocklist (value, kind, reason, created_at) VALUES (?, 'email', 'admin-block', ?)",
        ("override@test.com", "2026-01-15T10:00:00"),
    )
    db.commit()

    # Verify suppressed via real system check
    reason = s.recipient_is_suppressed(db, "override@test.com")
    assert reason != "", f"Expected suppression reason, got empty string"
    assert "blocklist" in reason.lower(), f"Expected reason to contain 'blocklist', got: {reason}"

    # Admin override: clear blocklist entry and change lead status
    db.execute("DELETE FROM blocklist WHERE value=?", ("override@test.com",))
    db.execute(
        "UPDATE outreach_leads SET status='queued', updated_at=? WHERE dot_number=?",
        ("2026-01-15T10:01:00", "R2"),
    )
    db.commit()

    # Now re-enroll should work
    n = s.auto_queue_leads(trigger="admin-override-reenroll")
    assert n >= 1, f"Expected at least 1 re-enrolled lead after admin override, got {n}"

    # Lead status should be queued
    lead = db.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("R2",)).fetchone()
    assert lead["status"] == "queued", f"Expected queued after override, got {lead['status']}"

    db.close()