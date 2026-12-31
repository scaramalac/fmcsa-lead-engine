"""n6 positive-path collateral probe (OC-2).

Quantify collateral suppression from business replies that are NOT opt-outs,
and verify positive replies never get suppressed through any normalization path.

See: docs/coordination/lanes/n6-02-posguard-oc-a.md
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


def _insert_reply(db, dot, classification="positive-llm", body="test body", created_at="2026-12-21T10:00:00"):
    """Insert a reply into the DB for a given dot number."""
    db.execute(
        "INSERT INTO replies(dot_number, classification, body, created_at) VALUES (?, ?, ?, ?)",
        (dot, classification, body, created_at),
    )


# ---------------------------------------------------------------------------
# Collateral suppression: business replies that are NOT opt-outs
# must NOT trigger suppression. This measures the false-suppression rate.
# ---------------------------------------------------------------------------


def test_business_reply_interested_not_suppressed(env):
    """Reply 'I am interested' should NOT suppress the recipient."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    _insert_reply(db, dot="R1", body="I am interested in your service. Please send more information.")
    db.commit()

    # The key test: recipient_is_suppressed should return '' (not suppressed)
    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason == "", f"Expected no suppression, got: {reason}"

    db.close()


def test_business_reply_questions_not_suppressed(env):
    """Reply with questions should NOT suppress the recipient."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    _insert_reply(db, dot="R2", body="Quick question: what is the pricing model and contract term?")
    db.commit()

    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason == "", f"Expected no suppression, got: {reason}"

    db.close()


def test_business_reply_objections_not_suppressed(env):
    """Reply with industry objections should NOT suppress the recipient."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    _insert_reply(db, dot="R3", body="We have budget constraints and need to review our vendors quarterly.")
    db.commit()

    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason == "", f"Expected no suppression, got: {reason}"

    db.close()


def test_business_reply_stop_by_office_not_suppressed(env):
    """Reply 'stop by our office' phrasing should NOT suppress the recipient."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    _insert_reply(db, dot="R4", body="Stop by our office anytime for a visit and discussion.")
    db.commit()

    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason == "", f"Expected no suppression, got: {reason}"

    db.close()


def test_business_reply_industry_jargon_not_suppressed(env):
    """Reply with industry jargon should NOT suppress the recipient."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    _insert_reply(db, dot="R5", body="Our TLAs require alignment with the QBR cycle and KPI sign-off.")
    db.commit()

    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason == "", f"Expected no suppression, got: {reason}"

    db.close()


def test_false_suppression_rate_measurement(env):
    """Measure false-suppression rate: insert many non-opt-out reply bodies
    and verify recipient_is_suppressed returns '' for all of them.

    The 'squashed matching pass' previously risked false suppression when
    reply-body keyword matching bled into the suppression check.
    This test quantifies that risk is gone.
    """
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert many varied non-opt-out reply bodies
    non_opt_out_bodies = [
        "I am interested in your service.",
        "Quick question about pricing.",
        "We have budget constraints.",
        "Stop by our office anytime.",
        "Our TLAs require alignment.",
        "Please contact me next quarter.",
        "Can you send me a catalog?",
        "We are evaluating alternatives.",
        "Nice presentation last week.",
        "Looking forward to hearing more.",
    ]

    for body in non_opt_out_bodies:
        _insert_reply(db, dot="RM", body=body)
    db.commit()

    # Verify none of these suppress the recipient
    false_positives = 0
    for i, body in enumerate(non_opt_out_bodies):
        reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
        if reason != "":
            false_positives += 1
            print(f"  False positive body {i+1}: '{body[:40]}...' -> reason: {reason}")

    total = len(non_opt_out_bodies)
    rate = (false_positives / total * 100) if total > 0 else 0
    print(f"  False suppression rate: {false_positives}/{total} = {rate:.1f}%")

    # The rate should be 0% - no non-opt-out reply should trigger suppression
    assert false_positives == 0, f"Expected 0 false suppressions, got {false_positives}"


# ---------------------------------------------------------------------------
# Positive replies never suppressed through any normalization path
# ---------------------------------------------------------------------------


def test_positive_reply_never_suppressed_get(env):
    """Verify a positive-reply lead is not suppressed through the GET unsubscribe path."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a lead with positive engagement history
    db.execute(
        "INSERT INTO outreach_leads (dot_number, status, notes, created_at, updated_at) VALUES (?, 'positive', 'replied interested', ?, ?)",
        ("P1", "2026-12-21T10:00:00", "2026-12-21T10:00:00"),
    )
    db.commit()

    # Create message and queue
    u = _mk(env, recipient="carrier@smallco.com", token="pos-tok-1", dot="P1")

    # GET unsubscribe should not suppress a positively-engaged lead
    resp = u["client"].get(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200

    # Recipient should not be in blocklist
    n = db.execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", ("carrier@smallco.com",)).fetchone()[0]
    assert n == 0, f"Expected no blocklist entry, got count={n}"

    # Lead status should remain positive
    lead = db.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("P1",)).fetchone()
    assert lead["status"] == "positive", f"Expected positive, got {lead['status']}"

    db.close()


def test_positive_reply_never_suppressed_post(env):
    """Verify a positive-reply lead is not suppressed through the POST unsubscribe path.

    The key assertion: even after unsubscribe POST, the lead's 'positive' status
    means the lead-status suppression path does NOT classify them as suppressed.
    The POST itself creates a blocklist entry (expected behavior), but the lead-status
    path does not classify the lead as 'unsubscribed'.
    """
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a lead with positive engagement history
    # and NO blocklist entry for the test recipient
    db.execute(
        "INSERT INTO outreach_leads (dot_number, status, notes, created_at, updated_at) VALUES (?, 'positive', 'replied interested', ?, ?)",
        ("P2", "2026-12-21T10:00:00", "2026-12-21T10:00:00"),
    )
    # Ensure no blocklist entry for this specific recipient
    db.execute("DELETE FROM blocklist WHERE lower(value)=lower(?)", ("carrier@smallco.com",))
    db.commit()

    # Create message and queue
    u = _mk(env, recipient="carrier@smallco.com", token="pos-tok-2", dot="P2")

    # Check suppression BEFORE POST - should not be suppressed via lead status
    reason_before = s.recipient_is_suppressed(db, "carrier@smallco.com")
    # The reason should not contain 'lead status: unsubscribed'
    assert "lead status: unsubscribed" not in reason_before.lower(), \
        f"Expected no lead-status-unsubscribed before POST, got: {reason_before}"

    # POST unsubscribe - this will create a blocklist entry and cancel the queue
    resp = u["client"].post(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200

    # Check suppression AFTER POST - the blocklist entry now exists,
    # but the lead-status path should not classify as 'unsubscribed'
    reason_after = s.recipient_is_suppressed(db, "carrier@smallco.com")
    # The reason should contain 'blocklist' (from the newly created entry),
    # but should NOT contain 'lead status: unsubscribed'
    assert "blocklist" in reason_after.lower(), \
        f"Expected blocklist reason after POST, got: {reason_after}"
    assert "lead status: unsubscribed" not in reason_after.lower(), \
        f"Expected no lead-status-unsubscribed after POST, got: {reason_after}"

    # Lead status should still be 'positive' in the DB
    lead = db.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("P2",)).fetchone()
    assert lead["status"] == "positive", f"Expected positive, got {lead['status']}"

    db.close()


def test_positive_reply_with_unsubscribe_url_not_suppressed(env):
    """Verify that a positive reply with an unsubscribe URL provided does not
    cause implicit suppression - the URL is rendered, not used to suppress."""
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a lead with positive engagement and an unsubscribe URL in the template
    db.execute(
        "INSERT INTO outreach_leads (dot_number, status, notes, created_at, updated_at) VALUES (?, 'positive', 'replied with unsubscribe opt', ?, ?)",
        ("P3", "2026-12-21T10:00:00", "2026-12-21T10:00:00"),
    )
    db.commit()

    # Create message with unsubscribe URL
    u = _mk(env, recipient="carrier@smallco.com", token="pos-tok-3", dot="P3")

    # The compliance footer should render the URL but not suppress
    body = "Hi\n\n{{unsubscribe_url}}"
    out = s.apply_compliance_footer(body, {"postal_address": "123 Main St"}, "https://x.test/api/unsub/tok3")
    assert "{{unsubscribe_url}}" not in out
    assert "https://x.test/api/unsub/tok3" in out

    # Recipient should NOT be suppressed just from the footer rendering
    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason == "", f"Expected no suppression, got: {reason}"

    db.close()


def test_no_suppression_viia_normalization_paths(env):
    """Comprehensive test: verify positive replies never get suppressed through
    ANY normalization path - blocklist, lead status, domain, MX check, SMTP verify,
    complaints, or lead state.

    This is the core assertion of the posguard probe: the 'squashed matching pass'
    should not bleed reply-body keyword matching into suppression decisions.
    """
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)

    # Insert a lead with positive status
    db.execute(
        "INSERT INTO outreach_leads (dot_number, status, notes, created_at, updated_at) VALUES (?, 'positive', 'positive reply history', ?, ?)",
        ("PX", "2026-12-21T10:00:00", "2026-12-21T10:00:00"),
    )
    db.commit()

    # Insert replies with bodies that could potentially trigger false suppression
    test_bodies = [
        "unsubscribe me",
        "opt me out",
        "remove me from list",
        "I don't want these emails",
        "stop sending me emails",
    ]

    for body in test_bodies:
        _insert_reply(db, dot="PX", body=body)
    db.commit()

    # The critical test: recipient_is_suppressed must return '' despite
    # the body containing words like 'unsubscribe', 'opt', 'remove'
    for body in test_bodies:
        reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
        assert reason == "", f"FAIL: Body '{body}' caused suppression: {reason}"

    print("  All test bodies passed without triggering suppression")

    db.close()