"""n3-02: unsubscribe mechanism end-to-end verification (OC-17, verify-only).

Traces unsubscribe_url rendering, endpoint behavior (valid/forged/replay/one-click),
suppression propagation timing vs queued/in-flight sends, and cross-workspace scope.
"""
import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401


def _client():
    from app.main import app
    return TestClient(app)


def _mk(env, *, dot="D1", recipient="carrier@smallco.com", token="tok123", sender_account_id=None):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,sender_account_id) VALUES(?,?,?,?,?,?,?,?)",
        (dot, recipient, "subj", "body", token, "sent", "2026-01-01 00:00:00", sender_account_id),
    )
    db.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(?,?,?,?,?,'','2026-01-01','2026-01-01',1)",
        (dot, recipient, "s", "b", "pending"),
    )
    try:
        db.execute(
            "INSERT INTO recipient_permissions(contact,channel,purpose,status,source,created_at,updated_at) VALUES(?,'email','recruiting','affirmative','test','2026-01-01','2026-01-01')",
            (recipient.lower(),),
        )
    except Exception:
        pass
    db.commit()
    return s, db


# ---------- template / rendering ----------

def test_unsubscribe_url_builder():
    from app.ses import unsubscribe_url
    assert unsubscribe_url("https://portal.example.com/", "tok123") == "https://portal.example.com/api/unsub/tok123"


def test_apply_compliance_footer_replaces_placeholder_and_is_idempotent():
    from app.ses import apply_compliance_footer
    body = "Hi\n\nIf not relevant: {{unsubscribe_url}}"
    out = apply_compliance_footer(body, {}, "https://p.example.com/api/unsub/t1")
    assert "{{unsubscribe_url}}" not in out
    assert "https://p.example.com/api/unsub/t1" in out
    out2 = apply_compliance_footer(out, {}, "https://p.example.com/api/unsub/t1")
    assert out2.count("https://p.example.com/api/unsub/t1") == 1


def test_apply_compliance_footer_appends_when_missing():
    from app.ses import apply_compliance_footer
    out = apply_compliance_footer("Hello", {}, "https://p.example.com/api/unsub/t1")
    assert out.rstrip().endswith("Unsubscribe: https://p.example.com/api/unsub/t1")


def test_send_email_injects_list_unsubscribe_headers_and_unsub_link(env):
    s = env["ses"]
    settings = {"sender_email": "sales@example.com", "sender_name": "Sales", "postal_address": "123 Main St"}
    sent = {}

    class FakeSES:
        def send_email(self, **args):
            sent["raw"] = args["Content"]["Raw"]["Data"]
            return {"MessageId": "mid-1"}

    mid = s.send_email(FakeSES(), settings, "person@example.com", "Subj", "Body {{unsubscribe_url}}",
                       unsubscribe_url="https://p.example.com/api/unsub/t1", enforce_suppression=False)
    assert mid == "mid-1"
    raw = sent["raw"]
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "ignore")
    assert "List-Unsubscribe: <https://p.example.com/api/unsub/t1>" in raw
    assert "List-Unsubscribe-Post: List-Unsubscribe=One-Click" in raw
    assert "https://p.example.com/api/unsub/t1" in raw
    assert "{{unsubscribe_url}}" not in raw


# ---------- endpoint behavior ----------

def test_valid_get_renders_confirm_no_mutation(env):
    s, db = _mk(env)
    client = _client()
    r = client.get("/api/unsub/tok123")
    assert r.status_code == 200
    assert "confirm" in r.text.lower()
    assert "<form" in r.text.lower()
    assert db.execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
    assert db.execute("SELECT status FROM send_queue").fetchone()[0] == "pending"
    db.close()


def test_forged_token_get_no_mutation_no_confirm(env):
    s, db = _mk(env)
    client = _client()
    r = client.get("/api/unsub/forged-not-real")
    assert r.status_code == 200
    assert "invalid" in r.text.lower()
    assert db.execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
    db.close()


def test_forged_token_post_no_mutation_returns_generic(env):
    s, db = _mk(env)
    client = _client()
    r = client.post("/api/unsub/forged-not-real")
    assert r.status_code == 200
    assert "invalid" in r.text.lower()
    assert db.execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
    db.close()


def test_valid_post_suppresses_and_cancels_pending(env):
    s, db = _mk(env)
    client = _client()
    r = client.post("/api/unsub/tok123")
    assert r.status_code == 200
    assert "unsubscribed" in r.text.lower() or "no longer receive" in r.text.lower()
    row = db.execute("SELECT value,kind,reason FROM blocklist WHERE lower(value)='carrier@smallco.com'").fetchone()
    assert row is not None
    assert row["kind"] == "email"
    q = db.execute("SELECT status,error FROM send_queue WHERE recipient='carrier@smallco.com'").fetchone()
    assert q["status"] == "cancelled"
    assert "unsubscrib" in (q["error"] or "").lower()
    perm = db.execute("SELECT status, withdrawal_reason FROM recipient_permissions WHERE lower(contact)='carrier@smallco.com' ORDER BY id DESC LIMIT 1").fetchone()
    assert perm is not None and perm["status"] == "withdrawn"
    db.close()


def test_replay_post_idempotent_no_duplicate_blocklist(env):
    s, db = _mk(env)
    client = _client()
    for _ in range(3):
        r = client.post("/api/unsub/tok123")
        assert r.status_code == 200
    assert db.execute("SELECT count(*) FROM blocklist WHERE lower(value)='carrier@smallco.com'").fetchone()[0] == 1
    ev = db.execute("SELECT count(*) FROM unsubscribe_events WHERE recipient='carrier@smallco.com'").fetchone()[0]
    assert ev == 1
    db.close()


def test_rfc8058_one_click_post_suppresses_and_is_distinguished(env):
    s, db = _mk(env)
    client = _client()
    r = client.post("/api/unsub/tok123", data="List-Unsubscribe=One-Click",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    assert db.execute("SELECT count(*) FROM blocklist WHERE lower(value)='carrier@smallco.com'").fetchone()[0] == 1
    kinds = [row["event_type"] for row in db.execute("SELECT event_type FROM outreach_events WHERE dot_number='D1'").fetchall()]
    assert "unsub_mailbox_provider" in kinds
    assert "unsub_confirmed" not in kinds
    ue = db.execute("SELECT kind,source FROM unsubscribe_events WHERE recipient='carrier@smallco.com'").fetchone()
    assert ue["kind"] == "mailbox_provider"
    db.close()


def test_head_never_mutates(env):
    """GET is the only safe read route; HEAD is not explicitly handled (405) and must not mutate."""
    s, db = _mk(env)
    client = _client()
    r = client.head("/api/unsub/tok123")
    assert r.status_code in (200, 405)
    assert db.execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
    assert db.execute("SELECT status FROM send_queue").fetchone()[0] == "pending"
    db.close()


def test_no_token_expiry_token_remains_valid_until_used(env):
    """Tokens are lookup keys in sent_messages (no expiry column/logic observed); replay is idempotent."""
    s, db = _mk(env)
    client = _client()
    r = client.post("/api/unsub/tok123")
    assert r.status_code == 200
    assert db.execute("SELECT count(*) FROM blocklist WHERE lower(value)='carrier@smallco.com'").fetchone()[0] == 1
    db.close()


# ---------- suppression propagation / in-flight ----------

def test_pending_queued_send_cancelled_by_unsubscribe(env):
    s, db = _mk(env)
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES('D1','carrier@smallco.com','s2','b2','pending','','2026-01-01','2026-01-01',2)")
    db.commit()
    s.perform_unsubscribe("tok123")
    statuses = [r["status"] for r in db.execute("SELECT status FROM send_queue WHERE lower(recipient)='carrier@smallco.com' ORDER BY id").fetchall()]
    assert statuses == ["cancelled", "cancelled"]
    db.close()


def test_processing_row_not_cancelled_by_unsubscribe_sql_but_blocked_by_suppression(env):
    """Proves timing gap: perform_unsubscribe cancels only status='pending' rows.
    A row already claimed to 'processing' is NOT status-updated by unsubscribe SQL;
    but suppression state IS written and the send path's guards block before provider handoff."""
    s, db = _mk(env)
    db.execute("UPDATE send_queue SET status='processing', updated_at='2026-01-01' WHERE recipient='carrier@smallco.com'")
    db.commit()
    email = s.perform_unsubscribe("tok123", kind="confirmed")
    assert email == "carrier@smallco.com"

    q = db.execute("SELECT status,error FROM send_queue WHERE recipient='carrier@smallco.com'").fetchone()
    # timing gap evidence: SQL only cancelled pending
    assert q["status"] == "processing"

    # suppression is recorded
    assert s.is_blocked(db, "carrier@smallco.com") is True
    reason = s.recipient_is_suppressed(db, "carrier@smallco.com")
    assert reason and "blocklist" in reason.lower()

    dec = s.dispatch_decision(db, recipient="carrier@smallco.com", dot_number="D1", is_first_touch=True)
    assert dec["allow"] is False
    assert dec["rule"] in ("recipient_suppressed", "permission_ineligible")

    # mirrors process_send_queue post-claim guard (ses.py ~4522-4534)
    lead_state = db.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    bl_hit = db.execute("SELECT count(*) c FROM blocklist WHERE lower(value)=lower(?) AND kind='email'", ("carrier@smallco.com",)).fetchone()
    suppressed_now = (lead_state and lead_state["status"] in ("do_not_contact", "not_interested", "unsubscribed")) or (bl_hit and int(bl_hit["c"] or 0) > 0) or s.is_blocked(db, "carrier@smallco.com")
    assert suppressed_now is True
    db.close()


def test_dispatch_decision_blocks_after_unsubscribe_even_without_queue_cancel(env):
    s, db = _mk(env)
    db.execute("DELETE FROM send_queue")
    db.commit()
    s.perform_unsubscribe("tok123")
    dec = s.dispatch_decision(db, recipient="carrier@smallco.com", dot_number="D1", is_first_touch=False)
    assert dec["allow"] is False
    db.close()


def test_send_email_enforces_suppression_after_unsubscribe(env):
    s, db = _mk(env)
    s.perform_unsubscribe("tok123")
    settings = {"sender_email": "sales@example.com", "sender_name": "Sales", "postal_address": "123 Main St"}

    class FakeSES:
        def send_email(self, **args):
            raise AssertionError("provider should not be called for suppressed recipient")

    with pytest.raises(Exception) as ei:
        s.send_email(FakeSES(), settings, "carrier@smallco.com", "Subj", "Body", unsubscribe_url="https://p.example.com/api/unsub/t1", enforce_suppression=True)
    assert "suppress" in str(ei.value).lower() or "blocklist" in str(ei.value).lower()
    db.close()


# ---------- cross-workspace ----------

def test_unsubscribe_is_global_not_scoped_to_workspace(env):
    """suppress_email inserts global blocklist row (no workspace_id) and permission_withdraw is keyed
    by contact/channel; dispatch_decision/is_blocked consult global blocklist. An unsubscribe from a
    message tied to workspace A suppresses sends for workspace B (same recipient)."""
    s, db = _mk(env)
    db.execute("CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY, name TEXT, brand_label TEXT, visual_color TEXT, settings_json TEXT)")
    db.execute("INSERT OR IGNORE INTO workspaces(id,name,brand_label,visual_color,settings_json) VALUES(1,'WSA','A Brand','#111','{}')")
    db.execute("INSERT OR IGNORE INTO workspaces(id,name,brand_label,visual_color,settings_json) VALUES(2,'WSB','B Brand','#222','{}')")
    cols = {r[1] for r in db.execute("PRAGMA table_info(sender_accounts)").fetchall()}
    if "workspace_id" not in cols:
        db.execute("ALTER TABLE sender_accounts ADD COLUMN workspace_id INTEGER")
    db.execute("INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,workspace_id) VALUES(10,'a','a@a.com','A','','','',40,1,'2026-01-01',1)")
    db.execute("INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,workspace_id) VALUES(20,'b','b@b.com','B','','','',40,1,'2026-01-01',2)")
    db.execute("UPDATE sent_messages SET sender_account_id=10 WHERE tracking_token='tok123'")
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sender_account_id) VALUES('D2','carrier@smallco.com','sB','bB','pending','','2026-01-01','2026-01-01',1,20)")
    db.commit()

    s.perform_unsubscribe("tok123", kind="confirmed")

    bl = db.execute("SELECT value,kind FROM blocklist WHERE lower(value)='carrier@smallco.com'").fetchone()
    assert bl is not None
    rows = db.execute("SELECT sender_account_id,status FROM send_queue WHERE lower(recipient)='carrier@smallco.com' ORDER BY id").fetchall()
    assert all(r["status"] == "cancelled" for r in rows)
    dec = s.dispatch_decision(db, recipient="carrier@smallco.com", dot_number="D2", is_first_touch=True)
    assert dec["allow"] is False
    db.close()
