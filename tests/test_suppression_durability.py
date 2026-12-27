"""Regression tests: suppression durability (QWEN-054).

Verifies suppression entries survive every send path:
- suppressed recipient never dispatched even when manually queued
- suppression check happens at dispatch (not just enqueue) — row queued, then suppressed, then dispatch blocks
- re-import / re-enroll of a suppressed lead never reactivates sending (suppressed stays blocked at dispatch)
- global blocklist + per-workspace/cross-workspace suppression compose correctly (strictest wins)

Synthetic fixtures only; disposable DB; no network.
"""
import sqlite3
from datetime import datetime, timedelta

import pytest

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness
from test_review import grant_synthetic_permission


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat() + "Z"


@pytest.fixture()
def setup(env, monkeypatch):
    ses = env["ses"]
    from app import workspaces as ws

    # permissive sending policy; deterministic dispatch
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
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
            return {"MessageId": "mid-supp-1"}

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
    now = ws.now_iso()
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws_b = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'owner@example.test','owner',?)", (ws_b, now))

    sid_a = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=?, enabled=1, provider='ses' WHERE id=?", (ws_a, sid_a))
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,provider,created_at) VALUES('b@sender.example.com','B Sender',?,0,'',1,'ses',?)", (ws_b, now))
    sid_b = db.execute("SELECT id FROM sender_accounts WHERE sender_email='b@sender.example.com'").fetchone()["id"]

    cid_a = ws.create_campaign(db, ws_a, "Camp A", "recruiting", "owner@example.test")
    cid_b = ws.create_campaign(db, ws_b, "Camp B", "recruiting", "owner@example.test")
    for cid, sid in ((cid_a, sid_a), (cid_b, sid_b)):
        db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, now))
        db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
        db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()

    yield {"db": db, "ses": ses, "ws": ws, "ws_a": ws_a, "ws_b": ws_b,
           "sid_a": sid_a, "sid_b": sid_b, "cid_a": cid_a, "cid_b": cid_b,
           "sent_calls": sent_calls}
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


def _block_email(db, email, reason="manual block", kind="email"):
    ts = _iso(datetime.utcnow())
    db.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
    db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)", (email.lower(), kind, reason, ts))
    db.commit()


def test_suppressed_recipient_never_dispatched_even_when_manually_queued(setup):
    db = setup["db"]
    recipient = "suppressed@ex.test"
    grant_synthetic_permission(db, recipient)
    _block_email(db, recipient, "manual block")
    qid = _queue_row(db, dot="D1", recipient=recipient, campaign_id=setup["cid_a"], sender_account_id=setup["sid_a"])

    setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] != "sent", f"suppressed recipient must never be dispatched: {dict(row)}"
    assert row["status"] in ("cancelled", "pending", "failed", "uncertain")
    assert not any(c.get("Destination", {}).get("ToAddresses", [None])[0] == recipient for c in setup["sent_calls"])


def test_suppression_checked_at_dispatch_not_just_enqueue(setup):
    """Row queued while clean, then recipient suppressed, then dispatch must block it."""
    db = setup["db"]
    recipient = "later@ex.test"
    grant_synthetic_permission(db, recipient)
    qid = _queue_row(db, dot="D2", recipient=recipient, campaign_id=setup["cid_a"], sender_account_id=setup["sid_a"])
    # confirm it's queued pending before suppression
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()["status"] == "pending"

    # suppress AFTER queueing (simulates unsubscribe/complaint arriving after enqueue)
    _block_email(db, recipient, "unsubscribe")

    setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] != "sent", f"dispatch-time suppression must block queued row: {dict(row)}"
    assert not any(c.get("Destination", {}).get("ToAddresses", [None])[0] == recipient for c in setup["sent_calls"])


def test_reimport_or_reenroll_suppressed_lead_never_reactivates_sending(setup):
    """Re-enrolling/re-importing a suppressed contact does not make them sendable."""
    db = setup["db"]
    ws = setup["ws"]
    recipient = "reimport@ex.test"
    grant_synthetic_permission(db, recipient)
    _block_email(db, recipient, "complaint - global suppression")

    # re-enroll (import-like) after suppression
    res = ws.enroll_contact(db, setup["cid_a"], "D3", recipient, "owner@example.test", sequence_id=1)
    db.commit()
    assert res.get("enrollment_id")

    # even if a queue row exists for that suppressed recipient, dispatch must not send
    qid = _queue_row(db, dot="D3", recipient=recipient, campaign_id=setup["cid_a"], sender_account_id=setup["sid_a"])
    setup["ses"].process_send_queue(max_items=5)

    row = db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] != "sent"
    assert not any(c.get("Destination", {}).get("ToAddresses", [None])[0] == recipient for c in setup["sent_calls"])
    # suppression entry still present
    bl = db.execute("SELECT reason FROM blocklist WHERE lower(value)=?", (recipient.lower(),)).fetchone()
    assert bl is not None and "complaint" in (bl["reason"] or "").lower()


def test_global_blocklist_and_cross_workspace_suppression_compose_strictest_wins(setup):
    """Global blocklist (email) blocks in workspace A; cross-workspace complaint/unsub evidence blocks in B too."""
    db = setup["db"]
    recipient = "global@ex.test"
    grant_synthetic_permission(db, recipient)
    _block_email(db, recipient, "unsubscribe - stop all")

    # queued in workspace A
    q_a = _queue_row(db, dot="D4A", recipient=recipient, campaign_id=setup["cid_a"], sender_account_id=setup["sid_a"])
    # queued in workspace B (different campaign/workspace, same suppressed recipient)
    q_b = _queue_row(db, dot="D4B", recipient=recipient, campaign_id=setup["cid_b"], sender_account_id=setup["sid_b"])

    setup["ses"].process_send_queue(max_items=10)

    row_a = db.execute("SELECT status FROM send_queue WHERE id=?", (q_a,)).fetchone()
    row_b = db.execute("SELECT status FROM send_queue WHERE id=?", (q_b,)).fetchone()
    assert row_a["status"] != "sent", f"workspace A must honor global suppression: {dict(row_a)}"
    assert row_b["status"] != "sent", f"workspace B must honor global suppression: {dict(row_b)}"
    assert not any(c.get("Destination", {}).get("ToAddresses", [None])[0] == recipient for c in setup["sent_calls"])


def test_complaint_evidence_blocks_across_workspaces_strictest_wins(setup):
    """A complaint recorded in sent_messages (global evidence) blocks dispatch in another workspace."""
    db = setup["db"]
    recipient = "complained@ex.test"
    grant_synthetic_permission(db, recipient)
    # complaint evidence tied to workspace A sender history
    db.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id,complained_at)
           VALUES('D5','%s','s','b','sent',?, ?, ?)""" % recipient,
        (_iso(datetime.utcnow() - timedelta(days=1)), setup["sid_a"], _iso(datetime.utcnow() - timedelta(days=1))),
    )
    db.commit()

    q_b = _queue_row(db, dot="D5B", recipient=recipient, campaign_id=setup["cid_b"], sender_account_id=setup["sid_b"])
    setup["ses"].process_send_queue(max_items=5)

    row_b = db.execute("SELECT status FROM send_queue WHERE id=?", (q_b,)).fetchone()
    assert row_b["status"] != "sent", f"complaint evidence must block cross-workspace dispatch: {dict(row_b)}"
    assert not any(c.get("Destination", {}).get("ToAddresses", [None])[0] == recipient for c in setup["sent_calls"])
