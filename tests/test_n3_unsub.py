"""n3 unsubscribe end-to-end verification (OC-12). Verify-only, no fixes."""
import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401


def _mk(env, *, recipient="carrier@smallco.com", token="tok123", dot="D1"):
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


def test_template_unsubscribe_url_rendered_when_provided_and_left_when_missing(env):
    s = env["ses"]
    db = s.connect()
    # rendered when URL provided
    body = "Hi\n\n{{unsubscribe_url}}"
    out = s.apply_compliance_footer(body, {"postal_address": "123 Main St"}, "https://x.test/api/unsub/tok")
    assert "{{unsubscribe_url}}" not in out
    assert "https://x.test/api/unsub/tok" in out

    # OBSERVED: when unsubscribe_url is empty, placeholder is left unrendered (no append/replace)
    out2 = s.apply_compliance_footer(body, {"postal_address": "123 Main St"}, "")
    assert "{{unsubscribe_url}}" in out2  # unrendered placeholder remains
    db.close()


def test_send_email_sets_rfc8058_one_click_headers(env):
    s = env["ses"]
    settings = {"sender_name": "S", "sender_email": "s@example.test", "smtp_username": "u", "postal_address": "123 Main"}
    # enforce_suppression False to avoid DB side effects; use dry-run by calling lower-level behavior via monkeypatch is heavy.
    # Instead prove header construction by calling send_email in a way that fails after headers? Easier: inspect source-level contract via actual send path.
    # Use send_email with missing password path guarded? Not reliable. So verify helper-level constants/behavior by building message through a small local reproduction.
    # Directly exercise: when unsubscribe_url provided, function should add headers; we confirm by invoking send_email against fake client that captures args.
    class FakeSES:
        def send_email(self, **args):
            self.args = args
            return {"MessageId": "mid-1"}
    fake = FakeSES()
    settings2 = dict(settings)
    settings2["use_ses"] = "1"
    mid = s.send_email(fake, settings2, "r@example.test", "sub", "hello", "", "https://x.test/api/unsub/tok123", extra_headers={}, enforce_suppression=False)
    assert mid == "mid-1"
    raw = fake.args["Content"]["Raw"]["Data"]
    assert b"List-Unsubscribe: <https://x.test/api/unsub/tok123>" in raw
    assert b"List-Unsubscribe-Post: List-Unsubscribe=One-Click" in raw


def test_get_never_mutates_valid_token(env):
    u = _mk(env)
    resp = u["client"].get(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200
    assert "unsubscribe" in resp.text.lower()
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n == 0
    q = u["db"].execute("SELECT status FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()[0]
    assert q == "pending"
    # GET records a visit event (observed behavior)
    visits = u["db"].execute("SELECT count(*) FROM outreach_events WHERE event_type='unsub_link_visit'").fetchone()[0]
    assert visits == 1
    u["db"].close()


def test_post_valid_token_suppresses_and_cancels_pending(env):
    u = _mk(env)
    resp = u["client"].post(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n >= 1
    q = u["db"].execute("SELECT status,error FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()
    assert q["status"] == "cancelled"
    assert q["error"] == "unsubscribed"
    u["db"].close()


def test_forged_or_unknown_token_returns_invalid_and_no_mutation(env):
    u = _mk(env)
    before = u["db"].execute("SELECT count(*) FROM blocklist").fetchone()[0]
    resp = u["client"].post("/api/unsub/forged-token-does-not-exist")
    assert resp.status_code == 200
    assert "invalid" in resp.text.lower() or "already been used" in resp.text.lower()
    after = u["db"].execute("SELECT count(*) FROM blocklist").fetchone()[0]
    assert after == before
    q = u["db"].execute("SELECT status FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()[0]
    assert q == "pending"
    u["db"].close()


def test_replay_post_is_idempotent_no_duplicate_suppression(env):
    u = _mk(env)
    for _ in range(3):
        r = u["client"].post(f"/api/unsub/{u['token']}")
        assert r.status_code == 200
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n == 1
    # unsubscribe event unique(sent_message_id) => one event row for same message
    ev = u["db"].execute("SELECT count(*) FROM unsubscribe_events WHERE recipient=?", (u["recipient"],)).fetchone()[0]
    assert ev == 1
    u["db"].close()


def test_rfc8058_one_click_post_records_mailbox_provider_kind(env):
    u = _mk(env)
    resp = u["client"].post(
        f"/api/unsub/{u['token']}",
        content="List-Unsubscribe=One-Click",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 200
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0]
    assert n == 1
    row = u["db"].execute("SELECT kind FROM unsubscribe_events WHERE recipient=? ORDER BY id DESC LIMIT 1", (u["recipient"],)).fetchone()
    assert row is not None
    assert row["kind"] == "mailbox_provider"
    u["db"].close()


def test_unsubscribe_cancels_pending_not_processing_rows(env):
    u = _mk(env)
    # add a processing row for same recipient
    u["db"].execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at) VALUES(?,?,?,?, 'processing',?,?,?)",
        (u["db"].execute("SELECT dot_number FROM send_queue LIMIT 1").fetchone()[0], u["recipient"], "s2", "b2", "", "2026-01-01", "2026-01-01"),
    )
    u["db"].commit()
    u["client"].post(f"/api/unsub/{u['token']}")
    rows = u["db"].execute("SELECT status, error FROM send_queue WHERE recipient=? ORDER BY id", (u["recipient"],)).fetchall()
    statuses = [(r["status"], r["error"]) for r in rows]
    # observed behavior: only pending rows cancelled by unsubscribe; processing row left as-is
    assert ("cancelled", "unsubscribed") in statuses
    assert ("processing", "") in statuses
    u["db"].close()


def test_queued_before_unsub_is_blocked_by_send_path_suppression_check(env):
    u = _mk(env)
    # simulate row queued before unsub (already present). Now unsubscribe happens.
    u["client"].post(f"/api/unsub/{u['token']}")
    # Exact suppression checks used by send path:
    # 1) process_send_queue pre-send check uses is_blocked() and lead status/blocklist
    assert u["s"].is_blocked(u["db"], u["recipient"]) is True
    # 2) send_email() suppression oracle
    reason = u["s"].recipient_is_suppressed(u["db"], u["recipient"])
    assert reason != ""
    assert "blocklist" in reason.lower() or "unsub" in reason.lower()
    # 3) permission ledger withdrawn
    ok, why = u["s"].recipient_eligible(u["db"], u["recipient"], "email")
    assert ok is False
    u["db"].close()


def test_cross_workspace_unsubscribe_is_global_same_email(env):
    # prove unsubscribe suppresses recipient email globally (not workspace-scoped)
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    recipient = "shared@sameco.com"
    # two sent messages / queue rows representing different campaigns/workspaces context
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,campaign_id) VALUES('D1',?,'s','b','tokA','sent','2026-01-01',101)", (recipient,))
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,campaign_id) VALUES('D2',?,'s','b','tokB','sent','2026-01-01',202)", (recipient,))
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D1',?,'s','b','pending','','2026-01-01','2026-01-01',101)", (recipient,))
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D2',?,'s','b','pending','','2026-01-01','2026-01-01',202)", (recipient,))
    db.commit()
    from app.main import app
    client = TestClient(app)

    # unsubscribe using token from workspace/campaign A
    r = client.post("/api/unsub/tokA")
    assert r.status_code == 200

    # recipient globally suppressed
    assert s.is_blocked(db, recipient) is True
    # pending rows for BOTH campaigns cancelled
    rows = db.execute("SELECT campaign_id,status,error FROM send_queue WHERE recipient=? ORDER BY campaign_id", (recipient,)).fetchall()
    assert [(r["campaign_id"], r["status"], r["error"]) for r in rows] == [(101, "cancelled", "unsubscribed"), (202, "cancelled", "unsubscribed")]
    db.close()


def test_no_expiry_invalid_after_message_deleted_or_missing(env):
    # observed behavior: token validity is existence in sent_messages; no expiry field checked.
    u = _mk(env)
    # delete the message row -> token becomes invalid/unknown
    u["db"].execute("DELETE FROM sent_messages WHERE tracking_token=?", (u["token"],))
    u["db"].commit()
    resp = u["client"].post(f"/api/unsub/{u['token']}")
    assert resp.status_code == 200
    assert "invalid" in resp.text.lower() or "already been used" in resp.text.lower()
    u["db"].close()
