"""n5-05 unsub/compliance round-2 probe (OC-15).

Covers (per lane card):
- RFC 8058 one-click + suppression interplay
- unsubscribed lead later replies positively ? correct behavior?
- re-enrollment attempts against suppressed leads
- token forgery/replay across tenants
- global blocklist vs workspace suppression precedence

Synthetic fixtures only. No app code changes.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient


def _mk_env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setenv("PUBLIC_WEB_BASE_URL", "https://example.test")

    import app.outreach as outreach
    import app.ses as ses
    import app.workspaces as ws

    outreach.OUTREACH_DB_PATH = odb
    ses.OUTREACH_DB_PATH = odb
    outreach.FMCSA_DB_PATH = fdb
    ses.FMCSA_DB_PATH = fdb
    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    ws.ensure_workspace_schema(conn)
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    # two workspaces/senders
    conn.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id,provider,app_password) "
        "VALUES(1,'tp','tp@tp.test','TP',100,1,'2026-01-01',0,?, 'smtp','x')",
        (ids["truck-provider"],),
    )
    conn.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id,provider,app_password) "
        "VALUES(2,'cy','cy@cy.test','CY',100,1,'2026-01-01',0,?, 'smtp','x')",
        (ids["cybersecurity"],),
    )
    conn.commit()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, company_officer TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, docket_number TEXT, email TEXT,
  phone TEXT, cell_phone TEXT, authority_grant_date TEXT)"""
    )
    for dot, email, state in [
        ("DTP", "lead@carrier.test", "TX"),
        ("DCY", "cyberlead@carrier.test", "CA"),
        ("DSHARED", "shared@carrier.test", "IL"),
    ]:
        fc.execute(
            "INSERT INTO leads(dot_number,legal_name,company_officer,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status,usdot_status,docket_number,email,phone,cell_phone,authority_grant_date) "
            "VALUES(?,?,?,?,?,1,1,'high_confidence','2026-01-01','Active','','','','','','')",
            (dot, f"{dot} LLC", "Owner", email, state),
        )
    fc.commit()
    fc.close()
    return ses, outreach, ws, conn, ids


def _client():
    from app.main import app
    return TestClient(app, raise_server_exceptions=False)


def _seed_sent(conn, *, dot, recipient, token, sender_account_id=1, campaign_id=None):
    conn.execute(
        """INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,sender_account_id,tracking_token,campaign_id)
           VALUES(NULL,?,?,?,?, 'sent','2026-01-01T00:00:00Z',?,?,?)""",
        (dot, recipient, "subj", "body", sender_account_id, token, campaign_id),
    )
    conn.commit()
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _seed_lead(conn, dot, status="contacted", seq_id=None):
    conn.execute(
        "INSERT OR REPLACE INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,last_contacted_at,sequence_id,current_step,created_at,updated_at) "
        "VALUES(?,?,'default','',NULL,NULL,?,0,'2026-01-01','2026-01-01')",
        (dot, status, seq_id),
    )
    conn.commit()


def _seed_queue(conn, *, dot, recipient, status="pending"):
    conn.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at)
           VALUES(?,NULL,NULL,1,?, 's','b', ?, '2026-01-02T00:00:00Z',0,'','2026-01-01','2026-01-01')""",
        (dot, recipient, status),
    )
    conn.commit()


# --- RFC 8058 one-click / mutation path ---

def test_rfc8058_one_click_post_suppresses_and_cancels_queue(tmp_path, monkeypatch):
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "contacted")
    _seed_queue(conn, dot="DTP", recipient="lead@carrier.test")
    _seed_sent(conn, dot="DTP", recipient="lead@carrier.test", token="tok_tp_1", sender_account_id=1)
    c = _client()

    # GET must not mutate
    g = c.get("/api/unsub/tok_tp_1")
    assert g.status_code == 200
    assert "Unsubscribe?" in g.text
    row = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DTP'").fetchone()
    assert row["status"] == "contacted"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DTP'").fetchone()
    assert q["status"] == "pending"
    bl = conn.execute("SELECT count(*) FROM blocklist WHERE lower(value)='lead@carrier.test'").fetchone()[0]
    assert bl == 0

    # RFC 8058 one-click POST
    p = c.post("/api/unsub/tok_tp_1", data={"List-Unsubscribe": "One-Click"})
    assert p.status_code == 200
    assert "unsubscribed" in p.text.lower()

    row = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DTP'").fetchone()
    assert row["status"] == "do_not_contact"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DTP'").fetchone()
    assert q["status"] == "cancelled"
    bl = conn.execute("SELECT reason FROM blocklist WHERE lower(value)='lead@carrier.test' AND kind='email'").fetchone()
    assert bl is not None
    ev = conn.execute("SELECT kind, source FROM unsubscribe_events WHERE recipient='lead@carrier.test'").fetchone()
    assert ev["kind"] == "mailbox_provider"
    assert ev["source"] == "mailbox_provider"
    conn.close()


def test_unknown_or_forged_token_does_not_mutate(tmp_path, monkeypatch):
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "contacted")
    _seed_queue(conn, dot="DTP", recipient="lead@carrier.test")
    c = _client()

    for tok in ["", "nope", "tok_forged_aaaaaaaaaaaaaaaaaaaa", "../../etc/passwd"]:
        g = c.get(f"/api/unsub/{tok}")
        assert g.status_code in (200, 404)
        p = c.post(f"/api/unsub/{tok}", data={"List-Unsubscribe": "One-Click"})
        assert p.status_code in (200, 404)

    row = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DTP'").fetchone()
    assert row["status"] == "contacted"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DTP'").fetchone()
    assert q["status"] == "pending"
    assert conn.execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM unsubscribe_events").fetchone()[0] == 0
    conn.close()


def test_replay_same_token_is_idempotent_no_duplicate_event(tmp_path, monkeypatch):
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "contacted")
    _seed_sent(conn, dot="DTP", recipient="lead@carrier.test", token="tok_replay", sender_account_id=1)
    c = _client()

    r1 = c.post("/api/unsub/tok_replay", data={"List-Unsubscribe": "One-Click"})
    r2 = c.post("/api/unsub/tok_replay", data={"List-Unsubscribe": "One-Click"})
    r3 = c.post("/api/unsub/tok_replay")
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200

    # one unsubscribe_event row per sent_message (UNIQUE(sent_message_id))
    n = conn.execute("SELECT count(*) FROM unsubscribe_events WHERE recipient='lead@carrier.test'").fetchone()[0]
    assert n == 1
    # blocklist row is also stable (INSERT OR IGNORE on unique value)
    b = conn.execute("SELECT count(*) FROM blocklist WHERE lower(value)='lead@carrier.test' AND kind='email'").fetchone()[0]
    assert b == 1
    conn.close()


# --- cross-tenant / token scope ---

def test_token_is_scoped_to_sent_message_recipient_not_cross_tenant_mutation(tmp_path, monkeypatch):
    """Token for workspace A recipient must not suppress unrelated workspace B recipient."""
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "contacted")
    _seed_lead(conn, "DCY", "contacted")
    _seed_queue(conn, dot="DCY", recipient="cyberlead@carrier.test")
    _seed_sent(conn, dot="DTP", recipient="lead@carrier.test", token="tok_a_only", sender_account_id=1)
    c = _client()

    c.post("/api/unsub/tok_a_only", data={"List-Unsubscribe": "One-Click"})

    # A suppressed
    a = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DTP'").fetchone()["status"]
    assert a == "do_not_contact"
    # B untouched
    b = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DCY'").fetchone()["status"]
    assert b == "contacted"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DCY'").fetchone()["status"]
    assert q == "pending"
    assert conn.execute("SELECT count(*) FROM blocklist WHERE lower(value)='cyberlead@carrier.test'").fetchone()[0] == 0
    conn.close()


# --- suppression vs positive reply interplay ---

def test_unsubscribed_lead_reply_does_not_make_recipient_sendable(tmp_path, monkeypatch):
    """After unsub, a later positive/reply must not clear global suppression."""
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "contacted")
    _seed_sent(conn, dot="DTP", recipient="lead@carrier.test", token="tok_pos", sender_account_id=1)
    c = _client()
    c.post("/api/unsub/tok_pos", data={"List-Unsubscribe": "One-Click"})

    # simulate inbound reply by same recipient
    ses.mark_reply(conn, "lead@carrier.test")
    conn.commit()

    reason = ses.recipient_is_suppressed(conn, "lead@carrier.test")
    assert reason != "", "unsubscribed recipient became sendable after reply"
    assert "blocklist" in reason.lower() or "do_not_contact" in reason.lower() or "lead status" in reason.lower()
    conn.close()


@pytest.mark.xfail(strict=True, reason="mark_reply resurrects unsubscribed/do_not_contact lead to replied status (suppression state corruption) even though blocklist still blocks send")
def test_unsubscribed_lead_reply_must_not_resurrect_status(tmp_path, monkeypatch):
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "contacted")
    _seed_sent(conn, dot="DTP", recipient="lead@carrier.test", token="tok_pos2", sender_account_id=1)
    c = _client()
    c.post("/api/unsub/tok_pos2", data={"List-Unsubscribe": "One-Click"})

    ses.mark_reply(conn, "lead@carrier.test")
    conn.commit()
    st = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DTP'").fetchone()["status"]
    assert st in ("do_not_contact", "unsubscribed")
    conn.close()


# --- re-enrollment / send path ---

@pytest.mark.xfail(strict=True, reason="enroll_in_sequence overwrites do_not_contact/unsubscribed lead status to follow_up with no suppression guard")
def test_enroll_in_sequence_must_not_resurrect_suppressed_lead(tmp_path, monkeypatch):
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    _seed_lead(conn, "DTP", "do_not_contact")
    # also on blocklist (real unsub path)
    conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('lead@carrier.test','email','unsubscribed','2026-01-01')")
    conn.execute("INSERT INTO sequences(id,name,description,active,created_at,updated_at) VALUES(99,'s','',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO sequence_steps(id,sequence_id,step_order,delay_days,channel,template_id,instructions) VALUES(1,99,1,0,'email',NULL,'')")
    conn.commit()

    ses.enroll_in_sequence(conn, "DTP", 99)
    conn.commit()
    st = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DTP'").fetchone()["status"]
    assert st == "do_not_contact"
    conn.close()


def test_suppressed_recipient_blocked_by_central_suppression_even_if_status_corrupted(tmp_path, monkeypatch):
    """Defense-in-depth: blocklist blocks even if outreach_leads status is wrong."""
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    # corrupted state: lead is contacted but email is on blocklist
    _seed_lead(conn, "DTP", "contacted")
    conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('lead@carrier.test','email','unsubscribed','2026-01-01')")
    conn.commit()

    reason = ses.recipient_is_suppressed(conn, "lead@carrier.test")
    assert "blocklist" in reason.lower()
    conn.close()


def test_global_blocklist_precedence_over_workspace_allowance(tmp_path, monkeypatch):
    """Global blocklist suppression must apply regardless of workspace/campaign context."""
    ses, outreach, ws, conn, ids = _mk_env(tmp_path, monkeypatch)
    # recipient suppressed globally
    conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('lead@carrier.test','email','unsubscribed','2026-01-01')")
    conn.commit()

    # even if we look from cyber workspace context, central suppression is global
    reason = ses.recipient_is_suppressed(conn, "lead@carrier.test")
    assert reason != ""
    assert "blocklist" in reason.lower()

    # a different workspace's lead with different email is not suppressed
    ok = ses.recipient_is_suppressed(conn, "cyberlead@carrier.test")
    # may be suppressed for other reasons? should be clear in this synthetic setup
    assert ok == "" or "blocklist" not in ok.lower()
    conn.close()
