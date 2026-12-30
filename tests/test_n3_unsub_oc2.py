"""n3-02 unsubscribe mechanism end-to-end verification (OC-2). Verify-only."""
from __future__ import annotations

import sqlite3

import pytest
from fastapi import Request

from test_lifecycle_e2e import env  # noqa: F401


def _db(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _seed_sent(conn, dot="D1", recipient="lead@example.com", token="tok1", sender_account_id=None):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,tracking_token,sender_account_id,created_at)
           VALUES(?,?,?,?,?,?,?,datetime('now'))""",
        (dot, recipient, "subj", "body", "sent", token, sender_account_id),
    )
    conn.commit()


def _seed_queue(conn, dot="D1", recipient="lead@example.com", status="pending"):
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at)
           VALUES(?,?,?,?,?, '2001-01-01',0,'','2026-01-01','2026-01-01')""",
        (dot, recipient, "subj", "body", status),
    )
    conn.commit()


def _fake_req(path="/api/unsub/tok1", method="GET"):
    return Request({"type":"http","method":method,"path":path,"scheme":"https",
                    "headers":[(b"host",b"example.org")], "server":("example.org",443), "query_string":b""})


# --- URL rendering ---

def test_unsubscribe_url_builder():
    from app.ses import unsubscribe_url
    assert unsubscribe_url("https://portal.example.com", "abc") == "https://portal.example.com/api/unsub/abc"
    assert unsubscribe_url("https://portal.example.com/", "abc") == "https://portal.example.com/api/unsub/abc"


def test_apply_compliance_footer_renders_placeholder():
    from app.ses import apply_compliance_footer
    settings = {"postal_address":"123 Main St, Chicago IL 60601", "sender_name":"Stan"}
    body = "Hi\n\nUnsubscribe: {{unsubscribe_url}}"
    out = apply_compliance_footer(body, settings, unsubscribe_url="https://x.test/api/unsub/t1")
    assert "{{unsubscribe_url}}" not in out
    assert "https://x.test/api/unsub/t1" in out


def test_apply_compliance_footer_appends_when_missing():
    from app.ses import apply_compliance_footer
    settings = {"postal_address":"123 Main St, Chicago IL 60601", "sender_name":"Stan"}
    out = apply_compliance_footer("Hi", settings, unsubscribe_url="https://x.test/api/unsub/t1")
    assert "Unsubscribe: https://x.test/api/unsub/t1" in out


def test_unrendered_placeholder_when_unsub_url_empty_is_not_blocked_by_preflight(env):
    """FINDING probe: if base_url missing => unsub_url empty, placeholder remains.
    preflight excludes {{unsubscribe_url}} from unexpanded placeholder block and
    sees 'unsub' text present, so it does NOT block. Message would ship with literal placeholder."""
    from app.ses import apply_compliance_footer, message_preflight, render_text
    settings = {"postal_address":"123 Main St, Chicago IL 60601", "sender_name":"Stan"}
    body = "Hi {{first_name}}\n\nUnsubscribe: {{unsubscribe_url}}"
    rendered = render_text(body, {"first_name":"Bob"}, {})
    after_footer = apply_compliance_footer(rendered, settings, unsubscribe_url="")
    findings = message_preflight("Hello", after_footer, settings, is_followup=False)
    blocks = [f for f in findings if f.get("severity") == "block"]
    # This asserts current (risky) behavior for evidence.
    assert "{{unsubscribe_url}}" in after_footer
    assert not any(f.get("check") == "unexpanded_placeholders" for f in blocks)
    assert not any(f.get("check") == "unsubscribe_missing" for f in blocks)


def test_missing_unsub_and_no_placeholder_is_blocked(env):
    from app.ses import apply_compliance_footer, message_preflight
    settings = {"postal_address":"123 Main St, Chicago IL 60601", "sender_name":"Stan"}
    body = "Hi there\n\nPlease reply."
    after_footer = apply_compliance_footer(body, settings, unsubscribe_url="")
    findings = message_preflight("Hello", after_footer, settings, is_followup=False)
    assert any(f.get("check") == "unsubscribe_missing" and f.get("severity") == "block" for f in findings)


# --- endpoint behavior ---

def test_unsub_get_valid_token_renders_confirm_and_records_visit(env):
    conn = _db(env)
    _seed_sent(conn, token="tok_valid")
    from app.ses import unsubscribe_get
    resp = unsubscribe_get("tok_valid")
    assert resp.status_code == 200
    body = bytes(resp.body).decode("utf-8", "ignore").lower()
    assert "unsubscribe" in body
    # confirm form/button present
    assert "form" in body
    # visit recorded
    ev = conn.execute("SELECT event_type FROM outreach_events WHERE event_type='unsub_link_visit'").fetchall()
    assert len(ev) == 1
    # no suppression created by GET
    bl = conn.execute("SELECT * FROM blocklist").fetchall()
    assert len(bl) == 0
    conn.close()


def test_unsub_get_invalid_token_no_mutation(env):
    conn = _db(env)
    from app.ses import unsubscribe_get
    resp = unsubscribe_get("forged-token")
    assert resp.status_code == 200
    body = bytes(resp.body).decode("utf-8", "ignore").lower()
    assert "invalid" in body or "already been used" in body
    assert conn.execute("SELECT count(*) c FROM blocklist").fetchone()["c"] == 0
    assert conn.execute("SELECT count(*) c FROM outreach_events WHERE event_type='unsub_link_visit'").fetchone()["c"] == 0
    conn.close()


def test_unsub_post_valid_token_suppresses_and_cancels_pending(env):
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    _seed_sent(conn, token="tok_post")
    _seed_queue(conn, status="pending")
    # also a processing row - should it be cancelled?
    conn.execute("""INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at)
                    VALUES('D1','lead@example.com','subj','body','processing','2001-01-01',0,'','2026-01-01','2026-01-01')""")
    conn.commit()
    from app.ses import unsubscribe_post
    resp = unsubscribe_post("tok_post", list_unsubscribe="")
    assert resp.status_code == 200
    # blocklist row created
    bl = conn.execute("SELECT value,kind,reason FROM blocklist WHERE lower(value)='lead@example.com'").fetchall()
    assert len(bl) == 1
    assert bl[0]["reason"] == "unsubscribed"
    # pending cancelled
    rows = conn.execute("SELECT status,error FROM send_queue ORDER BY id").fetchall()
    statuses = [(r["status"], r["error"]) for r in rows]
    assert ("cancelled", "unsubscribed") in statuses
    # processing row: current code cancels only pending
    processing = [r for r in rows if r["status"] == "processing"]
    assert len(processing) == 1, "processing row was cancelled (unexpected) - adjust if implementation changes"
    conn.close()


def test_unsub_post_forged_token_no_mutation(env):
    conn = _db(env)
    _seed_queue(conn, status="pending")
    from app.ses import unsubscribe_post
    resp = unsubscribe_post("nope", list_unsubscribe="")
    assert resp.status_code == 200
    assert conn.execute("SELECT count(*) c FROM blocklist").fetchone()["c"] == 0
    q = conn.execute("SELECT status FROM send_queue").fetchone()
    assert q["status"] == "pending"
    conn.close()


def test_unsub_post_replay_idempotent(env):
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    _seed_sent(conn, token="tok_replay")
    _seed_queue(conn, status="pending")
    from app.ses import unsubscribe_post
    unsubscribe_post("tok_replay", list_unsubscribe="")
    unsubscribe_post("tok_replay", list_unsubscribe="")
    bl = conn.execute("SELECT * FROM blocklist WHERE lower(value)='lead@example.com'").fetchall()
    assert len(bl) == 1
    # unsubscribe_events unique by sent_message_id
    ev = conn.execute("SELECT * FROM unsubscribe_events").fetchall()
    assert len(ev) == 1
    conn.close()


def test_unsub_no_token_expiry(env):
    """Lane asks to probe expired token. Implementation has no expiry check - token remains valid."""
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    # old sent message
    conn.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,tracking_token,created_at)
           VALUES('D1','lead@example.com','subj','body','sent','tok_old','2000-01-01 00:00:00')""")
    conn.commit()
    from app.ses import unsubscribe_post
    resp = unsubscribe_post("tok_old", list_unsubscribe="")
    assert resp.status_code == 200
    bl = conn.execute("SELECT * FROM blocklist WHERE lower(value)='lead@example.com'").fetchall()
    assert len(bl) == 1, "old token was accepted (no expiry) - finding if expiry required"
    conn.close()


# --- RFC8058 one-click ---

def test_rfc8058_one_click_post_records_mailbox_provider_kind(env):
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    _seed_sent(conn, token="tok_1click")
    from app.ses import unsubscribe_post
    resp = unsubscribe_post("tok_1click", list_unsubscribe="List-Unsubscribe=One-Click")
    assert resp.status_code == 200
    ev = conn.execute("SELECT kind,source FROM unsubscribe_events").fetchone()
    assert ev["kind"] == "mailbox_provider"
    conn.close()


def test_rfc8058_headers_set_when_unsub_url_present():
    # evidence by source/behavior: send_email sets headers when unsubscribe_url is truthy
    from app.ses import send_email
    import inspect
    src = inspect.getsource(send_email)
    assert 'List-Unsubscribe' in src
    assert 'List-Unsubscribe-Post' in src
    assert 'List-Unsubscribe=One-Click' in src


# --- suppression propagation / in-flight send ---

def test_suppression_blocks_dispatch_decision_after_unsub(env):
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    _seed_sent(conn, token="tok_gate")
    from app.ses import unsubscribe_post, dispatch_decision
    unsubscribe_post("tok_gate", list_unsubscribe="")
    # dispatch_decision should now block
    dec = dispatch_decision(conn, recipient="lead@example.com", dot_number="D1", is_first_touch=True)
    assert dec["allow"] is False
    assert dec["rule"] in ("recipient_suppressed", "suppression_unknown")
    conn.close()


def test_is_blocked_true_after_unsub(env):
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    _seed_sent(conn, token="tok_block")
    from app.ses import unsubscribe_post, is_blocked
    unsubscribe_post("tok_block", list_unsubscribe="")
    assert is_blocked(conn, "lead@example.com") is True
    conn.close()


def test_inflight_processing_row_not_cancelled_but_suppression_checks_exist(env):
    """Proves: unsubscribe cancels pending only; processing row remains processing.
    Safety relies on suppression checks at worker/dispatch/send_email layers."""
    conn = _db(env)
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('D1','Co','lead@example.com','TX')")
    f.commit(); f.close()
    _seed_sent(conn, token="tok_inflight")
    conn.execute("""INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at)
                    VALUES('D1','lead@example.com','subj','body','processing','2001-01-01',0,'','2026-01-01','2026-01-01')""")
    conn.commit()
    from app.ses import unsubscribe_post, is_blocked
    unsubscribe_post("tok_inflight", list_unsubscribe="")
    q = conn.execute("SELECT status FROM send_queue").fetchone()
    assert q["status"] == "processing"  # not cancelled by unsubscribe
    # but suppression oracle blocks
    assert is_blocked(conn, "lead@example.com") is True
    conn.close()


# --- cross-workspace unsubscribe ---

def test_cross_workspace_unsubscribe_is_global(env):
    """Unsubscribe is global: blocklist/lead status/queue cancel by recipient, not workspace."""
    conn = _db(env)
    # two leads sharing same email in different workspaces/campaign contexts
    f = sqlite3.connect(str(env["fdb"]))
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('A1','Co','shared@example.com','TX')")
    f.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state) VALUES('B1','Co','shared@example.com','TX')")
    f.commit(); f.close()
    conn.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at) VALUES('A1','contacted',1,1,'2001-01-01','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at) VALUES('B1','contacted',1,1,'2001-01-01','2026-01-01','2026-01-01')")
    _seed_sent(conn, dot="A1", recipient="shared@example.com", token="tok_ws")
    _seed_queue(conn, dot="B1", recipient="shared@example.com", status="pending")
    conn.commit()
    from app.ses import unsubscribe_post
    unsubscribe_post("tok_ws", list_unsubscribe="")
    # both leads suppressed via blocklist/recipient suppression
    bl = conn.execute("SELECT * FROM blocklist WHERE lower(value)='shared@example.com'").fetchall()
    assert len(bl) == 1
    # B1 pending queue cancelled
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='B1'").fetchone()
    assert q["status"] == "cancelled"
    # lead statuses set do_not_contact by suppress_email
    a = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='A1'").fetchone()["status"]
    b = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='B1'").fetchone()["status"]
    assert a == "do_not_contact"
    assert b == "do_not_contact"
    conn.close()
