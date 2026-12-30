"""n5-02 review-hold / negative-review suppression probe (OC-5).

Asserts: leads suppressed pending operator review (review_negative path) must
NEVER receive mail from any send path. Also probes race: review arrives after
queue claim but before send handoff.
"""
from __future__ import annotations

import sqlite3

import pytest

from app import ses


def _mk_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE outreach_leads (
            dot_number TEXT PRIMARY KEY,
            status TEXT,
            assigned_campaign TEXT,
            notes TEXT,
            next_follow_up TEXT,
            current_step INTEGER DEFAULT 0,
            sequence_id INTEGER,
            paused_until TEXT,
            last_contacted_at TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE blocklist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            value TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL DEFAULT 'email',
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE sent_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            provider_message_id TEXT,
            tracking_token TEXT,
            status TEXT,
            error TEXT,
            created_at TEXT,
            replied_at TEXT,
            ooo_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            sender_account_id INTEGER,
            campaign_id INTEGER,
            enrollment_id INTEGER,
            logical_id TEXT
        );
        CREATE TABLE send_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            status TEXT,
            scheduled_at TEXT,
            attempts INTEGER DEFAULT 0,
            provider_message_id TEXT,
            error TEXT,
            created_at TEXT,
            updated_at TEXT,
            sender_account_id INTEGER,
            campaign_id INTEGER,
            enrollment_id INTEGER,
            logical_id TEXT
        );
        CREATE TABLE outreach_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            event_type TEXT,
            channel TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            notes TEXT,
            created_at TEXT
        );
        CREATE TABLE sender_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id INTEGER,
            name TEXT,
            email TEXT,
            enabled INTEGER DEFAULT 1,
            daily_limit INTEGER DEFAULT 100,
            hourly_limit INTEGER DEFAULT 10
        );
        CREATE TABLE campaigns (id INTEGER PRIMARY KEY AUTOINCREMENT, active INTEGER DEFAULT 1, name TEXT);
        CREATE TABLE campaign_workspace_link (
            campaign_id INTEGER PRIMARY KEY,
            workspace_id INTEGER,
            lifecycle TEXT,
            sending_enabled INTEGER DEFAULT 0
        );
        CREATE TABLE enrollments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER,
            workspace_id INTEGER,
            dot_number TEXT,
            contact_email TEXT,
            status TEXT,
            sequence_id INTEGER,
            step INTEGER DEFAULT 0,
            next_follow_up TEXT
        );
        CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            sender TEXT,
            subject TEXT,
            snippet TEXT,
            account_email TEXT,
            classification TEXT,
            body TEXT,
            inbound_msg_id TEXT,
            created_at TEXT
        );
        CREATE TABLE workspaces (
            id INTEGER PRIMARY KEY,
            name TEXT,
            slug TEXT,
            brand_label TEXT,
            status TEXT,
            configured INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE campaign_senders (
            campaign_id INTEGER,
            sender_account_id INTEGER,
            created_at TEXT
        );
        CREATE TABLE campaign_sender_allowlist (
            campaign_id INTEGER,
            sender_account_id INTEGER,
            created_at TEXT
        );
        CREATE TABLE send_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER,
            logical_id TEXT,
            status TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        """
    )
    conn.execute("ATTACH DATABASE ':memory:' AS fmcsa")
    conn.execute("CREATE TABLE fmcsa.leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT, power_units INTEGER, authority_status TEXT)")
    conn.commit()
    return conn


def _seed_review_hold_case(conn: sqlite3.Connection):
    ts = "2026-01-01T00:00:00+00:00"
    for tbl in ("fmcsa.leads",):
        conn.execute(
            f"INSERT OR IGNORE INTO {tbl}(dot_number, legal_name, email_address, phy_state, power_units, authority_status) VALUES(?,?,?,?,?,?)",
            ("1001", "Acme Trucking", "owner@acme.com", "TX", 5, "A"),
        )
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        ("1001", "contacted", "default", "", ts, ts),
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES(?,?,?,?,?,?)",
        ("1001", "owner@acme.com", "hi", "hello", "sent", ts),
    )
    conn.commit()


def _apply_review_negative_suppression(conn: sqlite3.Connection, *, dot: str = "1001", sender: str = "owner@acme.com"):
    """Mirror the production review-negative branch effect (compliance-first)."""
    ts = ses.now_iso()
    conn.execute(
        "UPDATE send_queue SET status='cancelled',error='negative reply under review',updated_at=? WHERE dot_number=? AND status='pending'",
        (ts, dot),
    )
    ses.suppress_email(conn, sender, "ambiguous opt-out language - suppressed compliance-first, held for operator review")
    ses.record_event(conn, dot, "negative_reply_review", "email", None, None, f"Ambiguous negative reply from {sender} - held for review")
    conn.commit()


def test_review_hold_suppresses_future_worker_claim_send_path():
    conn = _mk_db()
    _seed_review_hold_case(conn)
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,created_at,updated_at)
             VALUES(?,?,?,?, 'pending', ?, 0, ?, ?)""",
        ("1001", "owner@acme.com", "sub", "body", "2025-01-01T00:00:00Z", "2025-01-01T00:00:00Z", "2025-01-01T00:00:00Z"),
    )
    conn.commit()

    _apply_review_negative_suppression(conn)

    assert ses.is_blocked(conn, "owner@acme.com") is True
    dec = ses.dispatch_decision(conn, recipient="owner@acme.com", dot_number="1001", is_first_touch=True)
    assert dec["allow"] is False
    assert dec["rule"] in ("recipient_suppressed", "permission_ineligible")

    row = conn.execute("SELECT status,error FROM send_queue WHERE dot_number='1001'").fetchone()
    assert row["status"] == "cancelled"
    assert "review" in (row["error"] or "").lower() or "negative" in (row["error"] or "").lower()


def test_review_hold_blocks_manual_send_now_path_via_dispatch_and_blocklist():
    conn = _mk_db()
    _seed_review_hold_case(conn)
    _apply_review_negative_suppression(conn)

    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='1001'").fetchone()
    assert lead["status"] == "do_not_contact"
    assert ses.is_blocked(conn, "owner@acme.com") is True

    settings = ses.ses_settings(conn)
    with pytest.raises(Exception) as ei:
        ses.execute_authorized_submission(
            conn, settings, client=object(),
            recipient="owner@acme.com", subject="s", body="b",
            dot_number="1001", is_first_touch=True, queue_id=0,
            account_dict=None, tracking_token="t", pixel_url="", unsub_url="", logical_id="lid-1",
        )
    msg = str(ei.value).lower()
    assert "suppressed" in msg or "dispatchrefused" in type(ei.value).__name__.lower() or "block" in msg


def test_race_review_arrives_after_claim_but_before_handoff_blocks_send():
    """Race: row claimed/processing, then review suppression lands, then handoff. Must refuse."""
    conn = _mk_db()
    _seed_review_hold_case(conn)
    ts = "2026-01-01T00:00:00+00:00"
    conn.execute(
        """INSERT INTO send_queue(id,dot_number,recipient,subject,body,status,scheduled_at,attempts,created_at,updated_at)
             VALUES(1,'1001','owner@acme.com','sub','body','processing','2025-01-01T00:00:00Z',1,?,?)""",
        (ts, ts),
    )
    conn.commit()

    _apply_review_negative_suppression(conn)

    # worker post-claim suppression check (mirror logic)
    rcpt = "owner@acme.com"
    lead_state = conn.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("1001",)).fetchone()
    bl_hit = conn.execute("SELECT count(*) c FROM blocklist WHERE lower(value)=lower(?) AND kind='email'", (rcpt,)).fetchone()
    suppressed_now = (lead_state and lead_state["status"] in ("do_not_contact", "not_interested", "unsubscribed")) or (bl_hit and int(bl_hit["c"] or 0) > 0) or ses.is_blocked(conn, rcpt)
    assert suppressed_now is True

    settings = ses.ses_settings(conn)
    with pytest.raises(Exception) as ei:
        ses.execute_authorized_submission(
            conn, settings, client=object(),
            recipient=rcpt, subject="s", body="b",
            dot_number="1001", is_first_touch=True, queue_id=1,
            account_dict=None, tracking_token="t2", pixel_url="", unsub_url="", logical_id="lid-race-1",
        )
    assert "suppressed" in str(ei.value).lower() or "dispatchrefused" in type(ei.value).__name__.lower()

    row = conn.execute("SELECT status FROM send_queue WHERE id=1").fetchone()
    assert row["status"] != "sent"


def test_review_hold_blocks_campaign_enrollment_submission_decision():
    """New-style campaign enrollment path: prepare_campaign_submission must not be ready."""
    from app import workspaces

    conn = _mk_db()
    _seed_review_hold_case(conn)
    conn.execute("INSERT INTO workspaces(id,name,slug,brand_label,status,configured,created_at,updated_at) VALUES(1,'W','w','W','active',1,'t','t')")
    conn.execute("INSERT INTO campaigns(id,active,name) VALUES(10,1,'C')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled) VALUES(10,1,'active',1)")
    conn.execute("INSERT INTO sender_accounts(id,workspace_id,name,email,enabled,daily_limit,hourly_limit) VALUES(5,1,'s','s@example.com',1,100,10)")
    conn.execute("INSERT INTO campaign_senders(campaign_id,sender_account_id,created_at) VALUES(10,5,'t')")
    conn.execute(
        """INSERT INTO enrollments(id,campaign_id,workspace_id,dot_number,contact_email,status,sequence_id,step,next_follow_up)
             VALUES(77,10,1,'1001','owner@acme.com','active',1,0,'2025-01-01')"""
    )
    conn.commit()

    _apply_review_negative_suppression(conn)

    dec = workspaces.prepare_campaign_submission(conn, 77, step=0, recipient="owner@acme.com", subject="s", body="b")
    assert dec["ready"] is False
    reasons = " ".join(str(r) for r in dec.get("reasons", []))
    assert "suppressed" in reasons.lower() or "blocked" in reasons.lower() or "authorization" in reasons.lower() or "eligible" in reasons.lower()


def test_review_hold_blocks_reenrollment_attempt_by_shared_suppression():
    """Re-enrollment / new enrollment row still must not become send-ready when suppressed."""
    from app import workspaces

    conn = _mk_db()
    _seed_review_hold_case(conn)
    conn.execute("INSERT INTO workspaces(id,name,slug,brand_label,status,configured,created_at,updated_at) VALUES(1,'W','w','W','active',1,'t','t')")
    conn.execute("INSERT INTO campaigns(id,active,name) VALUES(10,1,'C')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled) VALUES(10,1,'active',1)")
    conn.execute("INSERT INTO sender_accounts(id,workspace_id,name,email,enabled,daily_limit,hourly_limit) VALUES(5,1,'s','s@example.com',1,100,10)")
    conn.execute("INSERT INTO campaign_senders(campaign_id,sender_account_id,created_at) VALUES(10,5,'t')")
    conn.execute(
        """INSERT INTO enrollments(id,campaign_id,workspace_id,dot_number,contact_email,status,sequence_id,step,next_follow_up)
             VALUES(88,10,1,'1001','owner@acme.com','active',1,0,'2025-01-01')"""
    )
    conn.commit()

    _apply_review_negative_suppression(conn)

    dec = workspaces.prepare_campaign_submission(conn, 88, step=0, recipient="owner@acme.com", subject="s", body="b")
    assert dec["ready"] is False
