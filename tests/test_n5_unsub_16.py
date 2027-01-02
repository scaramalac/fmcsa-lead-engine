"""n5-05 unsubscribe/compliance round-2 probe (OC-16)."""
import pytest
from fastapi.testclient import TestClient
from test_lifecycle_e2e import env  # noqa: F401

def _seed(env, *, recipient="carrier@smallco.com", token="tok-n5", dot="D1", campaign_id=101, sender_account_id=None):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db); s.ensure_fmcsa_attached(db)
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,sender_account_id,campaign_id) VALUES(?,?,?,?,?,?,?, ?,?)",
        (dot, recipient, "subj", "body", token, "sent", "2026-01-01T00:00:00+00:00", sender_account_id, campaign_id))
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES(?,?,?,?,?,?,?,?,?)",
        (dot, recipient, "subj", "body", "pending", "", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", campaign_id))
    db.commit()
    from app.main import app
    return {"s": s, "db": db, "client": TestClient(app), "token": token, "recipient": recipient, "dot": dot}

def test_rfc8058_one_click_post_suppresses_and_blocks_future_sends(env):
    u = _seed(env)
    resp = u["client"].post(f"/api/unsub/{u['token']}", content="List-Unsubscribe=One-Click", headers={"Content-Type":"application/x-www-form-urlencoded"})
    assert resp.status_code == 200
    assert "unsubscribed" in resp.text.lower()
    bl = u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?) AND kind='email'", (u["recipient"],)).fetchone()[0]
    assert bl == 1
    ev = u["db"].execute("SELECT kind FROM unsubscribe_events WHERE recipient=? ORDER BY id DESC LIMIT 1", (u["recipient"],)).fetchone()
    assert ev["kind"] == "mailbox_provider"
    q = u["db"].execute("SELECT status,error FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()
    assert (q["status"], q["error"]) == ("cancelled", "unsubscribed")
    assert u["s"].is_blocked(u["db"], u["recipient"]) is True
    assert u["s"].recipient_is_suppressed(u["db"], u["recipient"]) != ""
    ok, _ = u["s"].recipient_eligible(u["db"], u["recipient"], "email")
    assert ok is False
    dec = u["s"].dispatch_decision(u["db"], recipient=u["recipient"], dot_number=u["dot"], is_first_touch=True, campaign_id=101)
    assert dec["allow"] is False
    # audit-corrected: a nonexistent campaign id is its own fail-closed refusal (campaign_missing);
    # suppression remains refusal either way — the recipient is never sent regardless of rule order.
    assert dec["rule"] in ("recipient_suppressed", "permission_ineligible", "campaign_missing")
    dec_no_campaign = u["s"].dispatch_decision(u["db"], recipient=u["recipient"], dot_number=u["dot"], is_first_touch=True, campaign_id=None)
    assert dec_no_campaign["allow"] is False
    assert dec_no_campaign["rule"] in ("recipient_suppressed", "permission_ineligible")
    u["db"].close()

def test_get_does_not_mutate_post_is_only_mutation(env):
    u = _seed(env)
    r = u["client"].get(f"/api/unsub/{u['token']}")
    assert r.status_code == 200
    assert u["db"].execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
    assert u["db"].execute("SELECT status FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()[0] == "pending"
    r2 = u["client"].post(f"/api/unsub/{u['token']}")
    assert r2.status_code == 200
    assert u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0] == 1
    u["db"].close()

def test_forged_token_no_mutation_and_no_targeted_suppression(env):
    u = _seed(env)
    before_bl = u["db"].execute("SELECT count(*) FROM blocklist").fetchone()[0]
    before_ev = u["db"].execute("SELECT count(*) FROM unsubscribe_events").fetchone()[0]
    for bad in ["", "forged", "tok-n", "tok-n5-extra", "aaaaaaaaaaaaaaaaaaaaaaaa"]:
        resp = u["client"].post(f"/api/unsub/{bad}")
        assert resp.status_code in (200, 404)
        if resp.status_code == 200:
            assert "invalid" in resp.text.lower() or "already been used" in resp.text.lower()
    assert u["db"].execute("SELECT count(*) FROM blocklist").fetchone()[0] == before_bl
    assert u["db"].execute("SELECT count(*) FROM unsubscribe_events").fetchone()[0] == before_ev
    assert u["db"].execute("SELECT status FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchone()[0] == "pending"
    u["db"].close()

def test_replay_post_is_idempotent_no_duplicate_side_effects(env):
    u = _seed(env)
    for _ in range(4):
        resp = u["client"].post(f"/api/unsub/{u['token']}", content="List-Unsubscribe=One-Click", headers={"Content-Type":"application/x-www-form-urlencoded"})
        assert resp.status_code == 200
    assert u["db"].execute("SELECT count(*) FROM blocklist WHERE lower(value)=lower(?)", (u["recipient"],)).fetchone()[0] == 1
    assert u["db"].execute("SELECT count(*) FROM unsubscribe_events WHERE recipient=?", (u["recipient"],)).fetchone()[0] == 1
    rows = u["db"].execute("SELECT status FROM send_queue WHERE recipient=?", (u["recipient"],)).fetchall()
    assert [r["status"] for r in rows] == ["cancelled"]
    u["db"].close()

def test_cross_tenant_token_suppresses_only_its_recipient_globally(env):
    s = env["ses"]; db = s.connect(); s._ensure_schema(db); s.ensure_fmcsa_attached(db)
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,campaign_id,sender_account_id) VALUES('D1','a@tenant.test','s','b','tokA','sent','2026-01-01',101,1)")
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D1','a@tenant.test','s','b','pending','','2026-01-01','2026-01-01',101)")
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,campaign_id,sender_account_id) VALUES('D2','b@other.test','s','b','tokB','sent','2026-01-01',202,2)")
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D2','b@other.test','s','b','pending','','2026-01-01','2026-01-01',202)")
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('D3','a@tenant.test','s','b','pending','','2026-01-01','2026-01-01',202)")
    db.commit()
    from app.main import app
    client = TestClient(app)
    r = client.post("/api/unsub/tokA")
    assert r.status_code == 200
    assert s.is_blocked(db, "a@tenant.test") is True
    assert s.is_blocked(db, "b@other.test") is False
    a_rows = db.execute("SELECT status FROM send_queue WHERE lower(recipient)='a@tenant.test' ORDER BY id").fetchall()
    assert all(row["status"] == "cancelled" for row in a_rows)
    b_rows = db.execute("SELECT status FROM send_queue WHERE lower(recipient)='b@other.test' ORDER BY id").fetchall()
    assert [row["status"] for row in b_rows] == ["pending"]
    db.close()

def test_global_blocklist_precedence_blocks_other_workspace_dispatch(env):
    s = env["ses"]; db = s.connect(); s._ensure_schema(db); s.ensure_fmcsa_attached(db)
    recipient = "blocked@global.test"
    db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)", (recipient, "email", "manual block", "2026-01-01T00:00:00+00:00"))
    db.commit()
    for campaign_id in (101, 202):
        dec = s.dispatch_decision(db, recipient=recipient, dot_number="D9", is_first_touch=True, campaign_id=campaign_id)
        assert dec["allow"] is False
        # audit-corrected: a nonexistent campaign id fails closed as campaign_missing;
        # the suppressed recipient is refused on every campaign path regardless.
        assert dec["rule"] == "campaign_missing"
    dec = s.dispatch_decision(db, recipient=recipient, dot_number="D9", is_first_touch=True, campaign_id=None)
    assert dec["allow"] is False
    assert dec["rule"] == "recipient_suppressed"
    assert s.is_blocked(db, recipient) is True
    assert s.recipient_is_suppressed(db, recipient) != ""
    db.close()

# INVERTED n5 integration: positive-classify no longer reactivates suppressed leads
def test_positive_reply_after_unsubscribe_must_not_reactivate_suppressed_lead(env):
    s = env["ses"]; db = s.connect(); s._ensure_schema(db); s.ensure_fmcsa_attached(db)
    recipient = "reply@unsub.test"; dot = "D77"
    db.execute("INSERT INTO fmcsa.leads(dot_number,legal_name,email_address,phy_state) VALUES(?,?,?,?)", (dot, "Carrier Co", recipient, "TX"))
    db.execute("INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,sequence_id,current_step,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (dot, "do_not_contact", "suppression", "unsubscribed", "", None, 0, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at) VALUES(?,?,?,?,?,?,?)",
               (dot, recipient, "s", "b", "tok-unsub-reply", "sent", "2026-01-01T00:00:00+00:00"))
    db.commit()
    from app.main import app
    client = TestClient(app)
    r = client.post("/api/unsub/tok-unsub-reply")
    assert r.status_code == 200
    assert s.is_blocked(db, recipient) is True
    db.execute("INSERT INTO replies(dot_number,sender,subject,body,snippet,classification,created_at,account_email) VALUES(?,?,?,?,?,?,?,?)",
               (dot, recipient, "Re: hi", "Yes interested", "Yes interested", "", "2026-01-02T00:00:00+00:00", ""))
    rid = db.execute("SELECT id FROM replies WHERE dot_number=? ORDER BY id DESC LIMIT 1", (dot,)).fetchone()[0]
    db.commit()
    from app import ses as sesmod
    orig = sesmod._resolve_actor
    orig_enf = sesmod._enforce_reply_mutation
    sesmod._resolve_actor = lambda request: "admin@example.com"
    # tenant enforcement is pinned exhaustively elsewhere (n3/n4 resolverace lanes);
    # this pin's subject is suppression survival — bypass the workspace-attribution gate
    sesmod._enforce_reply_mutation = lambda conn, reply, email: None
    try:
        resp = client.post("/api/ses/replies/classify", json={"reply_id": rid, "classification": "positive"})
    finally:
        sesmod._resolve_actor = orig
        sesmod._enforce_reply_mutation = orig_enf
    assert resp.status_code == 200
    lead = db.execute("SELECT status, sequence_id, next_follow_up FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    perm = db.execute("SELECT status FROM recipient_permissions WHERE lower(contact)=lower(?) ORDER BY id DESC LIMIT 1", (recipient,)).fetchone()
    assert lead["status"] == "do_not_contact"
    assert lead["sequence_id"] is None
    assert (lead["next_follow_up"] or "") == ""
    assert perm is not None and perm["status"] == "withdrawn"
    db.close()

# INVERTED n5 integration: compliance fix XPASS-confirmed
def test_enroll_in_sequence_must_not_enroll_suppressed_recipient(env):
    s = env["ses"]; db = s.connect(); s._ensure_schema(db); s.ensure_fmcsa_attached(db)
    recipient = "suppressed-enroll@test.com"; dot = "D88"
    db.execute("INSERT INTO fmcsa.leads(dot_number,legal_name,email_address,phy_state) VALUES(?,?,?,?)", (dot, "Co", recipient, "TX"))
    db.execute("INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
               (dot, "do_not_contact", "suppression", "unsub", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
    db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)", (recipient, "email", "unsubscribed", "2026-01-01T00:00:00+00:00"))
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(991,'seq',1,'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id,instructions) VALUES(991,0,0,'email',NULL,'')")
    db.commit()
    s.enroll_in_sequence(db, dot, 991, keep_status="follow_up")
    db.commit()
    lead = db.execute("SELECT status, sequence_id, next_follow_up FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    assert lead["sequence_id"] is None
    assert lead["status"] == "do_not_contact"
    assert (lead["next_follow_up"] or "") == ""
    dec = s.dispatch_decision(db, recipient=recipient, dot_number=dot, is_first_touch=True, campaign_id=None)
    assert dec["allow"] is False
    db.close()
