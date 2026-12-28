"""Regression tests: cross-workspace frequency guard at dispatch (PR #55).

A contact emailed recently through ANY workspace must not be hit again inside the cooldown
window by a different workspace's campaign dispatch. Synthetic fixtures only; no network.
"""
import sqlite3
from datetime import datetime, timedelta

import pytest

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness
from test_review import grant_synthetic_permission


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat() + "Z"


@pytest.fixture()
def setup(env, monkeypatch):
    ses = env["ses"]
    from app import workspaces as ws

    # permissive sending policy (wall-clock independent) per card / authority_control pattern
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
    # keep dispatch deterministic / isolated
    monkeypatch.setattr(ses, "recipient_valid", lambda *a, **k: True)
    monkeypatch.setattr(ses, "validate_domain_for_sending", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(ses, "domain_dead_no_mx", lambda *a, **k: False)
    monkeypatch.setattr(ses, "verify_mailbox", lambda *a, **k: "valid")
    monkeypatch.setattr(ses, "recipient_window", lambda *a, **k: (True, None))
    monkeypatch.setattr(ses, "send_notification", lambda *a, **kw: True)
    monkeypatch.setattr(ses.smtplib, "SMTP", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no real SMTP")))
    monkeypatch.setattr(ses.smtplib, "SMTP_SSL", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no real SMTP")))

    sent_calls = []

    class Provider:
        def send_email(self, **kw):
            sent_calls.append(kw)
            return {"MessageId": "mid-freq-1"}

    monkeypatch.setattr(ses, "ses_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(ses, "mail_client", lambda *a, **kw: Provider())
    ses.save_settings(dict(sender_email="test@example.org", provider="ses",
                           postal_address="Test address", send_weekdays_only="0",
                           public_base_url="https://example.org", daily_limit="500"))

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="owner@example.test")
    ws_a = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (ws_a,))
    # second workspace
    now = ws.now_iso()
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws_b = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'owner@example.test','owner',?)", (ws_b, now))

    # sender for workspace A (existing fixture sender) and workspace B
    sid_a = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=?, enabled=1, provider='ses' WHERE id=?", (ws_a, sid_a))
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,provider,created_at) VALUES('b@sender.example.com','B Sender',?,0,'',1,'ses',?)", (ws_b, now))
    sid_b = db.execute("SELECT id FROM sender_accounts WHERE sender_email='b@sender.example.com'").fetchone()["id"]

    # campaigns, both active/sending-enabled, each with allowlisted sender
    cid_a = ws.create_campaign(db, ws_a, "Camp A", "recruiting", "owner@example.test")
    cid_b = ws.create_campaign(db, ws_b, "Camp B", "recruiting", "owner@example.test")
    for cid, sid, wsid in ((cid_a, sid_a, ws_a), (cid_b, sid_b, ws_b)):
        db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, now))
        db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
        db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()

    yield {"db": db, "ses": ses, "ws": ws, "ws_a": ws_a, "ws_b": ws_b,
           "sid_a": sid_a, "sid_b": sid_b, "cid_a": cid_a, "cid_b": cid_b,
           "sent_calls": sent_calls, "env": env}
    db.close()


def _queue_row(db, *, dot, recipient, campaign_id, sender_account_id, step_order=1):
    now = _iso(datetime.utcnow())
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,step_order,sequence_id)
           VALUES(?,?, 'Subj', 'Body', 'pending', '2001-01-01T00:00:00Z', 0, '', ?, ?,
               ?, ?, ?, 1)""",
        (dot, recipient, now, now, sender_account_id, campaign_id, step_order),
    )
    db.commit()
    return db.execute("SELECT id FROM send_queue WHERE recipient=? ORDER BY id DESC LIMIT 1", (recipient,)).fetchone()["id"]


def _sent_message(db, *, dot, recipient, sender_account_id, created_at):
    db.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id)
           VALUES(?,?, 's','b','sent',?,?)""",
        (dot, recipient, created_at, sender_account_id),
    )
    db.commit()


def test_cross_workspace_recent_send_defers(setup):
    """Contact emailed 1h ago via workspace A: workspace B's queued row to same email defers (stays pending)."""
    db = setup["db"]
    recipient = "recent@synthetic.example.com"
    grant_synthetic_permission(db, recipient)
    # sent 1 hour ago by workspace A's sender
    _sent_message(db, dot="D_A", recipient=recipient, sender_account_id=setup["sid_a"],
                  created_at=_iso(datetime.utcnow() - timedelta(hours=1)))
    qid = _queue_row(db, dot="D_B", recipient=recipient, campaign_id=setup["cid_b"],
                     sender_account_id=setup["sid_b"])
    db.commit()

    result = setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "pending", f"cross-workspace cooldown must defer (keep pending), got {row['status']} err={row['error']}"
    assert "frequency" in (row["error"] or "").lower() or "deferred" in (row["error"] or "").lower() or row["error"] != "", \
        "defer should leave a visible reason on the row"
    # no provider handoff for this recipient
    assert not any(c.get("Destination", {}).get("ToAddresses", [None])[0] == recipient for c in setup["sent_calls"]), \
        "deferred row must not be sent to provider"
    assert result.get("sent", 0) == 0


def test_cross_workspace_old_send_allows(setup):
    """Same contact, last send older than cooldown window: workspace B's row sends normally."""
    db = setup["db"]
    recipient = "old@synthetic.example.com"
    grant_synthetic_permission(db, recipient)
    # sent 10 days ago by workspace A's sender (default cooldown is 7d)
    _sent_message(db, dot="D_A2", recipient=recipient, sender_account_id=setup["sid_a"],
                  created_at=_iso(datetime.utcnow() - timedelta(days=10)))
    qid = _queue_row(db, dot="D_B2", recipient=recipient, campaign_id=setup["cid_b"],
                     sender_account_id=setup["sid_b"])
    db.commit()

    result = setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "sent", f"send older than cooldown window should dispatch normally, got {row['status']}; result={result}"
    assert len(setup["sent_calls"]) == 1
    assert setup["sent_calls"][0]["Destination"]["ToAddresses"] == [recipient]


def test_different_contact_same_domain_unaffected(setup):
    """Guard is per-recipient, not per-domain: different contact on same domain is unaffected."""
    db = setup["db"]
    recent = "first@same-domain.example.com"
    other = "second@same-domain.example.com"
    grant_synthetic_permission(db, recent)
    grant_synthetic_permission(db, other)
    _sent_message(db, dot="D_A3", recipient=recent, sender_account_id=setup["sid_a"],
                  created_at=_iso(datetime.utcnow() - timedelta(hours=1)))
    # queue a DIFFERENT recipient on the same domain for workspace B
    qid = _queue_row(db, dot="D_B3", recipient=other, campaign_id=setup["cid_b"],
                     sender_account_id=setup["sid_b"])
    db.commit()

    result = setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "sent", f"different recipient on same domain must not be frequency-blocked, got {row['status']} err={row['error']}; result={result}"
    assert len(setup["sent_calls"]) == 1
    assert setup["sent_calls"][0]["Destination"]["ToAddresses"] == [other]


def test_same_workspace_recent_send_not_blocked_by_cross_workspace_guard(setup):
    """Same-workspace recent send must not be blocked by the cross-workspace guard (guard is cross-workspace only)."""
    db = setup["db"]
    recipient = "samews@synthetic.example.com"
    grant_synthetic_permission(db, recipient)
    # recent send by SAME workspace A
    _sent_message(db, dot="D_A4", recipient=recipient, sender_account_id=setup["sid_a"],
                  created_at=_iso(datetime.utcnow() - timedelta(hours=1)))
    # dispatch another row for workspace A (same workspace) to same contact
    qid = _queue_row(db, dot="D_A4b", recipient=recipient, campaign_id=setup["cid_a"],
                     sender_account_id=setup["sid_a"], step_order=2)
    db.commit()

    result = setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    # The cross-workspace guard should NOT be the reason it is blocked. It may be deferred for other
    # reasons in some configs, but must not be 'shared_frequency_guard' / cross-workspace.
    err = (row["error"] or "").lower()
    assert "shared_frequency_guard" not in err and "another workspace" not in err, \
        f"same-workspace send must not trigger cross-workspace frequency guard: status={row['status']} err={row['error']}"
    # ideally sends; at minimum not blocked by cross-workspace guard
    if row["status"] != "sent":
        # if blocked, it must be for some other reason - surface it explicitly for review
        assert "frequency" not in err, f"blocked by frequency but should be same-workspace exempt: {row}"


def test_first_touch_vs_followup_same_guard_behavior(setup):
    """Guard is per-recipient/cross-workspace (sent_messages by recipient+sender workspace), not step-specific.

    Actual behavior: both first-touch (step_order=1) and followup (step_order=2) defer under the same
    cross-workspace cooldown; the guard does not distinguish first-touch vs followup.
    """
    db = setup["db"]
    for label, step in (("first", 1), ("follow", 2)):
        recipient = f"{label}-step@synthetic.example.com"
        grant_synthetic_permission(db, recipient)
        _sent_message(db, dot=f"D_{label}_A", recipient=recipient, sender_account_id=setup["sid_a"],
                      created_at=_iso(datetime.utcnow() - timedelta(hours=2)))
        qid = _queue_row(db, dot=f"D_{label}_B", recipient=recipient, campaign_id=setup["cid_b"],
                         sender_account_id=setup["sid_b"], step_order=step)
        db.commit()
        setup["ses"].process_send_queue(max_items=5)
        row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
        assert row["status"] == "pending", (
            f"{label} (step_order={step}) should be deferred by cross-workspace guard, got {row['status']} err={row['error']}")
        err = (row["error"] or "").lower()
        assert "another workspace" in err or "frequency" in err, row["error"]
