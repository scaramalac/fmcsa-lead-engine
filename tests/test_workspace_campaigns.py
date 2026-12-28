"""Round-5 Part B core: workspace isolation, independent enrollments, migration safety.
All synthetic — disposable in-memory-style fixture dbs, no network, no real recipients."""
import sqlite3
import pytest


def _ago(days):
    from datetime import datetime, timedelta
    return (datetime.utcnow() - timedelta(days=days)).isoformat() + "Z"


from app import workspaces as ws


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, objective TEXT,
        statuses_include TEXT, statuses_exclude TEXT, min_fit TEXT, sequence_id INTEGER, enrollment_limit INTEGER,
        send_schedule TEXT, owner TEXT, active INTEGER DEFAULT 1, version INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT)""")
    c.execute("""CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, label TEXT,
        enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40)""")
    c.execute("""CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, sequence_id INTEGER,
        next_follow_up TEXT, current_step INTEGER DEFAULT 0, owner TEXT DEFAULT '')""")
    c.execute("""CREATE TABLE sent_messages(id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT, sender_account_id INTEGER,
        status TEXT DEFAULT 'sent', created_at TEXT, complained_at TEXT, bounced_at TEXT)""")
    c.execute("""CREATE TABLE sequences(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT)""")
    c.execute("""CREATE TABLE sequence_steps(id INTEGER PRIMARY KEY AUTOINCREMENT, sequence_id INTEGER, step_order INTEGER,
        delay_days INTEGER DEFAULT 0, channel TEXT DEFAULT 'email', template_id INTEGER)""")
    ws.ensure_workspace_schema(c)
    yield c
    c.close()


def _materialize_seq(conn, cid):
    """Activation-honest fixture: campaigns must carry a materialized sequence — exactly
    what the wizard templates step does in production."""
    ws.materialize_campaign_sequence(conn, cid, [1])
    conn.commit()


def test_bootstrap_creates_two_workspaces_cybersecurity_disabled(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    assert set(ids) == {"truck-provider", "cybersecurity"}
    cyber = conn.execute("SELECT * FROM workspaces WHERE slug='cybersecurity'").fetchone()
    assert cyber["status"] == "disabled" and cyber["configured"] == 0
    tp = conn.execute("SELECT * FROM workspaces WHERE slug='truck-provider'").fetchone()
    assert tp["status"] == "active"
    # repeatable
    ids2 = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    assert ids2 == ids


def test_migration_dry_run_counts_without_writing(conn):
    conn.execute("INSERT INTO sender_accounts(sender_email,label) VALUES('a@tp.example.test','A')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id) VALUES('D1','queued',1)")
    conn.commit()
    before = conn.execute("SELECT count(*) FROM enrollments").fetchone()[0]
    counts = ws.migrate_legacy_to_workspaces(conn, dry_run=True)
    assert counts["outreach_leads_to_map"] == 1
    assert counts["sender_accounts_to_assign"] == 1
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == before
    assert conn.execute("SELECT count(*) FROM sender_accounts WHERE workspace_id IS NOT NULL").fetchone()[0] == 0


def test_migration_maps_legacy_and_is_repeatable(conn):
    conn.execute("INSERT INTO sender_accounts(sender_email,label) VALUES('a@tp.example.test','A')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up) VALUES('D1','follow_up',3,2,'2026-01-05')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('D2','do_not_contact')")
    conn.commit()
    counts = ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    assert counts["enrollments_created_this_run"] == 2
    enr = conn.execute("SELECT * FROM enrollments WHERE dot_number='D1'").fetchone()
    assert enr["step"] == 2 and enr["next_follow_up"] == "2026-01-05" and enr["status"] == "active"
    dnc = conn.execute("SELECT * FROM enrollments WHERE dot_number='D2'").fetchone()
    assert dnc["status"] == "closed" and dnc["close_reason"].startswith("legacy-status:")
    acct = conn.execute("SELECT workspace_id FROM sender_accounts").fetchone()
    assert acct["workspace_id"] == counts["workspace_id"]
    # repeatable — no duplicates on second run
    counts2 = ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    assert counts2["enrollments_created_this_run"] == 0
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == 2


def test_migration_never_enables_sending_anywhere(conn):
    ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    for link in conn.execute("SELECT * FROM campaign_workspace_link").fetchall():
        cyber_link = conn.execute("SELECT w.status FROM workspaces w WHERE w.id=?", (link["workspace_id"],)).fetchone()
        if cyber_link["status"] == "disabled":
            assert link["sending_enabled"] == 0


def test_rollback_freezes_and_preserves_evidence(conn):
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('D1','queued')")
    conn.commit()
    ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    n_before = conn.execute("SELECT count(*) FROM enrollments").fetchone()[0]
    counts = ws.rollback_workspace_migration(conn)
    # nothing deleted — evidence retained
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == n_before
    assert conn.execute("SELECT count(*) FROM sender_accounts WHERE workspace_id IS NOT NULL").fetchone()[0] == 0
    # migration re-runnable after rollback without duplication
    ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == n_before


def test_new_campaign_starts_draft_with_sending_off(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    conn.execute("INSERT INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                 (ids["cybersecurity"], "owner@example.test", "owner", ws.now_iso()))
    conn.commit()
    cid = ws.create_campaign(conn, ids["cybersecurity"], "Carrier Security Services", "security services", "owner@example.test")
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
    assert link["lifecycle"] == "draft"
    assert link["sending_enabled"] == 0 and link["auto_enroll_enabled"] == 0
    camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    assert camp["active"] == 0


def test_create_campaign_requires_membership_and_role(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    with pytest.raises(PermissionError):
        ws.create_campaign(conn, ids["truck-provider"], "X", "x", "stranger@example.test")
    conn.execute("INSERT INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                 (ids["truck-provider"], "viewer@example.test", "viewer", ws.now_iso()))
    conn.commit()
    with pytest.raises(PermissionError):
        ws.create_campaign(conn, ids["truck-provider"], "X", "x", "viewer@example.test")


def test_independent_enrollments_same_carrier_two_campaigns(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    for w in ids.values():
        conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                     (w, "owner@example.test", "owner", ws.now_iso()))
    c1 = ws.create_campaign(conn, ids["truck-provider"], "Recruiting A", "recruiting", "owner@example.test")
    c2 = ws.create_campaign(conn, ids["cybersecurity"], "Security A", "security", "owner@example.test")
    conn.commit()
    r1 = ws.enroll_contact(conn, c1, "D1", "carrier@example.test", "owner@example.test")
    r2 = ws.enroll_contact(conn, c2, "D1", "carrier@example.test", "owner@example.test")
    assert r1["created"] and r2["created"] and r1["enrollment_id"] != r2["enrollment_id"]
    # duplicate in same campaign refused
    r3 = ws.enroll_contact(conn, c1, "D1", "carrier@example.test", "owner@example.test")
    assert not r3["created"] and r3["reason"] == "duplicate_active_enrollment"
    # progression in one is independent of the other
    conn.execute("UPDATE enrollments SET step=3 WHERE id=?", (r1["enrollment_id"],))
    conn.commit()
    other = conn.execute("SELECT step FROM enrollments WHERE id=?", (r2["enrollment_id"],)).fetchone()
    assert other["step"] == 0


def test_sender_never_crosses_workspace(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                 (ids["cybersecurity"], "owner@example.test", "owner", ws.now_iso()))
    conn.execute("INSERT INTO sender_accounts(sender_email,label) VALUES('a@tp.example.test','TP sender')")
    tp_acct = conn.execute("SELECT id FROM sender_accounts").fetchone()["id"]
    ws.migrate_legacy_to_workspaces(conn, dry_run=False)  # assigns account to truck-provider
    cyber_camp = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security", "owner@example.test")
    conn.commit()
    assert not ws.sender_workspace_check(conn, cyber_camp, tp_acct)  # foreign workspace — never


def test_shared_frequency_guard_defers_without_cancelling(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    conn.execute("INSERT INTO sender_accounts(sender_email,label) VALUES('a@tp.example.test','TP')")
    tp_acct = conn.execute("SELECT id FROM sender_accounts").fetchone()["id"]
    ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    conn.execute("INSERT INTO sent_messages(recipient,sender_account_id,status,created_at) VALUES('c@example.test',?,'sent',?)",
                 (tp_acct, ws.now_iso()))
    conn.commit()
    res = ws.shared_frequency_check(conn, "c@example.test", ids["cybersecurity"], min_days=7)
    assert not res["eligible"] and res["reason"] == "shared_frequency_guard"
    assert res["next_eligible_days"] > 6
    # same workspace unaffected by its own touch
    res2 = ws.shared_frequency_check(conn, "c@example.test", ids["truck-provider"], min_days=7)
    assert res2["eligible"]
    # stale touch beyond the window passes
    conn.execute("UPDATE sent_messages SET created_at='2020-01-01T00:00:00'")
    conn.commit()
    assert ws.shared_frequency_check(conn, "c@example.test", ids["cybersecurity"], min_days=7)["eligible"]


def test_logical_intent_ids_distinct_per_campaign_and_step():
    a = ws.logical_intent_id(1, 10, 1, "c@example.test")
    b = ws.logical_intent_id(2, 11, 1, "c@example.test")
    c = ws.logical_intent_id(1, 10, 2, "c@example.test")
    assert len({a, b, c}) == 3 and all(x.startswith("li_") for x in (a, b, c))
    assert a == ws.logical_intent_id(1, 10, 1, "c@example.test")  # stable across retries


def test_duplicate_campaign_carries_no_enrollments_or_approvals(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    c1 = ws.create_campaign(conn, ids["truck-provider"], "Orig", "recruiting", "owner@example.test")
    conn.commit()
    ws.enroll_contact(conn, c1, "D1", "c@example.test", "owner@example.test")
    c2 = ws.duplicate_campaign_structure(conn, c1, "owner@example.test")
    assert conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (c2,)).fetchone()[0] == 0
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (c2,)).fetchone()
    assert link["lifecycle"] == "draft" and link["sending_enabled"] == 0


def _setup_two(conn):
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    for w in ids.values():
        conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                     (w, "owner@example.test", "owner", ws.now_iso()))
    conn.commit()
    return ids


def test_activation_blocked_until_revision_confirmed_and_workspace_ready(conn):
    ids = _setup_two(conn)
    cid = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security", "owner@example.test")
    conn.commit()
    _materialize_seq(conn, cid)
    # unconfigured workspace blocks
    gate = ws.activation_gate(conn, cid, "owner@example.test", confirm_revision=1)
    assert not gate["activatable"]
    reasons = {b["reason"] for b in gate["blockers"]}
    assert "workspace_unconfigured" in reasons and "never_approved" in reasons and "no_senders" in reasons
    # configure workspace + approve revision 1
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    ws.approve_revision(conn, cid, 1, "owner@example.test")
    # still blocked: no senders + no explicit confirmation
    gate = ws.activation_gate(conn, cid, "owner@example.test", confirm_revision=None)
    assert not gate["activatable"]
    # add a workspace-owned sender
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    sid = conn.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    conn.commit()
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=1)
    assert res["activated"] and res["sending_enabled"] is False
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
    assert link["lifecycle"] == "active" and link["sending_enabled"] == 0


def test_editing_after_approval_invalidates_activation(conn):
    ids = _setup_two(conn)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    cid = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security", "owner@example.test")
    _materialize_seq(conn, cid)
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    sid = conn.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    conn.commit()
    ws.approve_revision(conn, cid, 1, "owner@example.test")
    # critical edit bumps revision
    nxt = ws.snapshot_revision(conn, cid, "owner@example.test")
    assert nxt == 2
    gate = ws.activation_gate(conn, cid, "owner@example.test", confirm_revision=2)
    assert not gate["activatable"]
    assert any(b["reason"] == "approval_stale" for b in gate["blockers"])
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=2)
    assert not res["activated"]
    # confirming the wrong revision also blocks
    ws.approve_revision(conn, cid, 2, "owner@example.test")
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=1)
    assert not res["activated"]
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=2)
    assert res["activated"]


def test_pause_archive_restore_lifecycle(conn):
    ids = _setup_two(conn)
    cid = ws.create_campaign(conn, ids["truck-provider"], "R", "recruiting", "owner@example.test")
    conn.commit()
    assert ws.pause_campaign(conn, cid, "owner@example.test")["paused"]
    assert ws.archive_campaign(conn, cid, "owner@example.test")["archived"]
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
    assert link["lifecycle"] == "archived" and link["sending_enabled"] == 0
    res = ws.restore_campaign_to_draft(conn, cid, "owner@example.test")
    assert res["lifecycle"] == "draft"  # never restores straight to active


def test_brand_aware_unsubscribe_pages():
    """B3: the unsubscribe page renders the brand that owns the original message's sending
    identity — never a foreign brand, legacy defaults to Truck Provider."""
    import sqlite3 as sql
    from app.ses import workspace_brand_for_token, render_unsub_pages
    conn = sql.connect(":memory:")
    conn.row_factory = sql.Row
    conn.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, tracking_token TEXT, sender_account_id INTEGER)")
    conn.execute("CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, workspace_id INTEGER)")
    conn.execute("CREATE TABLE workspaces(id INTEGER PRIMARY KEY, brand_label TEXT, name TEXT, visual_color TEXT, settings_json TEXT DEFAULT '{}')")
    conn.execute("INSERT INTO workspaces VALUES(2,'SecureHaul','SecureHaul','#0e7490','{}')")
    conn.execute("INSERT INTO sender_accounts VALUES(1,2)")
    conn.execute("INSERT INTO sent_messages VALUES(1,'tok-cyber',1)")
    conn.execute("INSERT INTO sent_messages VALUES(2,'tok-legacy',NULL)")
    cyber = workspace_brand_for_token(conn, "tok-cyber")
    assert cyber["name"] == "SecureHaul" and cyber["color"] == "#0e7490"
    legacy = workspace_brand_for_token(conn, "tok-legacy")
    assert legacy["name"] == "Truck Provider"  # legacy content owned by Truck Provider
    unknown = workspace_brand_for_token(conn, "tok-nonexistent")
    assert unknown["name"] == "Truck Provider"  # never a foreign guess
    confirm, done = render_unsub_pages(cyber)
    assert "SecureHaul" in confirm and "Truck" not in confirm.split("logo")[1][:60]
    conn.close()


def test_cybersecurity_email_opt_out_regime_sms_still_disabled(conn):
    """Operator-confirmed regime (Stan, Dec 25 — see PR discussion): cybersecurity email is
    cold B2B outreach under the SAME CAN-SPAM opt-out regime as recruiting. withdrawal still
    hard-stops everywhere; SMS/calling remain disabled for security services regardless."""
    ids = _setup_two(conn)
    cyber = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security services", "owner@example.test")
    recr = ws.create_campaign(conn, ids["truck-provider"], "Rec", "recruiting", "owner@example.test")
    conn.commit()
    # cybersecurity email: opt-out regime allows by policy, same as recruiting
    r = ws.evaluate_channel_authorization(conn, cyber, "email", "c@example.test")
    assert r["allow"] and r["regime"] == "opt_out"
    # SMS/calling OFF for cybersecurity even WITH evidence — unchanged hard boundary
    r = ws.evaluate_channel_authorization(conn, cyber, "sms", "c@example.test", {"affirmative_consent": {"documented": True}})
    assert not r["allow"] and r["regime"] == "disabled"
    r = ws.evaluate_channel_authorization(conn, cyber, "call", "c@example.test", {"affirmative_consent": {"documented": True}})
    assert not r["allow"] and r["regime"] == "disabled"
    # recruiting email: opt-out regime allows by policy
    r = ws.evaluate_channel_authorization(conn, recr, "email", "c@example.test")
    assert r["allow"] and r["regime"] == "opt_out"
    # recruiting SMS still requires affirmative consent (TCPA)
    r = ws.evaluate_channel_authorization(conn, recr, "sms", "c@example.test")
    assert not r["allow"]


def test_cross_workspace_suppression_applies_to_both(conn):
    # real evidence tables (the historical `suppression` table never existed in production —
    # the original version of this test tested a placebo). complaints in the blocklist are global.
    conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('c@example.test','email','complaint seed','2026-01-01')")
    conn.execute("INSERT INTO unsubscribe_events(recipient,created_at) VALUES('u@example.test','2026-01-01')")
    conn.commit()
    r = ws.cross_workspace_suppression_check(conn, "c@example.test")
    assert r["blocked"] and r["scope"] == "global" and "complaint" in r["reason"]
    # confirmed opt-outs are stop-all across both businesses
    r = ws.cross_workspace_suppression_check(conn, "u@example.test")
    assert r["blocked"] and r["scope"] == "global" and "opt-out" in r["reason"]
    r = ws.cross_workspace_suppression_check(conn, "clean@example.test")
    assert not r["blocked"]


def test_audience_preview_delta_readonly(conn):
    conn.execute("ATTACH ':memory:' AS fmcsa")
    conn.execute("""CREATE TABLE fmcsa.leads(dot_number TEXT, authority_status TEXT, email_address TEXT, phy_state TEXT, power_units TEXT)""")
    conn.execute("INSERT INTO fmcsa.leads VALUES('D1','active','a@x.test','TX','2')")
    conn.execute("INSERT INTO fmcsa.leads VALUES('D2','withdrawn','b@x.test','TX','1')")
    conn.execute("INSERT INTO fmcsa.leads VALUES('D3','discontinued','c@x.test','CA','3')")
    conn.execute("INSERT INTO fmcsa.leads VALUES('D4','','d@x.test','TX','1')")
    conn.commit()
    ids = _setup_two(conn)
    cid = ws.create_campaign(conn, ids["truck-provider"], "R", "recruiting", "owner@example.test")
    conn.commit()
    ws.enroll_contact(conn, cid, "D1", "a@x.test", "owner@example.test")
    prev = ws.audience_preview(conn, cid, {"statuses": ["active", "withdrawn"], "state": "tx"})
    assert prev["unique_companies"] == 2  # D1 active + D2 withdrawn in TX
    assert prev["delta"]["new_records"] == 1 and prev["delta"]["already_enrolled_active"] == 1
    # discontinued is independently selectable (canonical 11)
    prev = ws.audience_preview(conn, cid, {"statuses": ["discontinued"]})
    assert prev["unique_companies"] == 1
    # none-status selectable
    prev = ws.audience_preview(conn, cid, {"statuses": ["none"]})
    assert prev["unique_companies"] == 1
    # read-only: enrollment count unchanged
    assert conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (cid,)).fetchone()[0] == 1


def test_reply_routing_verified_vs_quarantined(conn):
    ids = _setup_two(conn)
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('a@tp.example.test','tp',?)", (ids["truck-provider"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('b@sec.example.test','sec',?)", (ids["cybersecurity"],))
    tp_acct = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='a@tp.example.test'").fetchone()["id"]
    conn.execute("ALTER TABLE sent_messages ADD COLUMN provider_message_id TEXT")
    conn.execute("ALTER TABLE sent_messages ADD COLUMN dot_number TEXT")
    conn.execute("INSERT INTO sent_messages(recipient,sender_account_id,status,created_at,provider_message_id,dot_number) VALUES('c@x.test',?,'sent',?,'pm-1','D1')", (tp_acct, ws.now_iso()))
    conn.commit()
    # strongest signal: original provider message id in thread headers
    r = ws.route_inbound_event(conn, from_email="c@x.test", to_mailbox="a@tp.example.test", in_reply_to="<pm-1@ses>")
    assert r["routed"] and r["workspace_id"] == ids["truck-provider"] and not r["quarantined"]
    # bare address with no verified signal → quarantine, never a guess
    r = ws.route_inbound_event(conn, from_email="c@x.test", to_mailbox="")
    assert r["quarantined"] and not r["routed"]
    # shared mailbox with no thread evidence → quarantine
    r = ws.route_inbound_event(conn, from_email="filing@agent.test", to_mailbox="unknown@nowhere.test")
    assert r["quarantined"]


def test_positive_reply_effects_scoped_to_owning_campaign(conn):
    ids = _setup_two(conn)
    c1 = ws.create_campaign(conn, ids["truck-provider"], "R", "recruiting", "owner@example.test")
    c2 = ws.create_campaign(conn, ids["cybersecurity"], "S", "security", "owner@example.test")
    conn.commit()
    e1 = ws.enroll_contact(conn, c1, "D1", "c@x.test", "owner@example.test")
    e2 = ws.enroll_contact(conn, c2, "D1", "c@x.test", "owner@example.test")
    res = ws.positive_reply_scoped_effects(conn, {"routed": True, "enrollment_id": e1["enrollment_id"], "campaign_id": c1})
    assert res["applied"]
    s1 = conn.execute("SELECT status FROM enrollments WHERE id=?", (e1["enrollment_id"],)).fetchone()["status"]
    s2 = conn.execute("SELECT status FROM enrollments WHERE id=?", (e2["enrollment_id"],)).fetchone()["status"]
    assert s1 == "replied" and s2 == "active"  # other workspace untouched
    # unattributed reply: no automated effects
    res = ws.positive_reply_scoped_effects(conn, {"routed": False})
    assert not res["applied"]


def test_wizard_full_flow_and_revision_confirmation(conn):
    ids = _setup_two(conn)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    sid = conn.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.commit()
    w = ws.wizard_start(conn, ids["cybersecurity"], "owner@example.test", "Carrier Security", "security services")
    cid = w["campaign_id"]
    # invalid purpose rejected
    r = ws.wizard_update(conn, cid, "owner@example.test", "purpose", {"purpose": "bogus"})
    assert not r["ok"] and r["errors"]
    r = ws.wizard_update(conn, cid, "owner@example.test", "purpose", {"purpose": "security services"})
    assert r["ok"] and r["next_step"] == "audience"
    r = ws.wizard_update(conn, cid, "owner@example.test", "audience", {"statuses": ["active", "withdrawn"], "state": "tx"})
    assert r["ok"] and r["next_step"] == "templates"
    r = ws.wizard_update(conn, cid, "owner@example.test", "templates", {"template_ids": [1, 2]})
    assert r["ok"]
    # foreign sender refused in route step
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('a@tp.example.test','tp',?)", (ids["truck-provider"],))
    foreign = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='a@tp.example.test'").fetchone()["id"]
    conn.commit()
    r = ws.wizard_update(conn, cid, "owner@example.test", "route", {"sender_account_ids": [sid, foreign]})
    assert not r["ok"] and "another workspace" in r["errors"][0]
    r = ws.wizard_update(conn, cid, "owner@example.test", "route", {"sender_account_ids": [sid]})
    assert r["ok"]
    r = ws.wizard_update(conn, cid, "owner@example.test", "schedule", {"daily_limit": 50})
    assert r["ok"]
    review = ws.wizard_review(conn, cid, "owner@example.test")
    assert review["current_revision"] >= 1
    # wrong confirmation revision refused
    r = ws.wizard_complete(conn, cid, "owner@example.test", confirm_revision=999)
    assert not r["activated"] and "confirmation mismatch" in r["errors"][0]
    # correct confirmation activates — but sending stays OFF
    r = ws.wizard_complete(conn, cid, "owner@example.test", confirm_revision=review["current_revision"])
    assert r["activated"] and r["sending_enabled"] is False
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
    assert link["lifecycle"] == "active" and link["sending_enabled"] == 0


def test_wizard_edit_after_completion_invalidates(conn):
    ids = _setup_two(conn)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    conn.commit()
    w = ws.wizard_start(conn, ids["cybersecurity"], "owner@example.test", "Sec", "security services")
    cid = w["campaign_id"]
    rev_before = conn.execute("SELECT max(revision) mr FROM campaign_revisions WHERE campaign_id=?", (cid,)).fetchone()["mr"]
    ws.wizard_update(conn, cid, "owner@example.test", "audience", {"statuses": ["active"]})
    rev_after = conn.execute("SELECT max(revision) mr FROM campaign_revisions WHERE campaign_id=?", (cid,)).fetchone()["mr"]
    assert rev_after > rev_before  # every material edit bumps the revision


def test_prepare_campaign_submission_full_gate(conn):
    """acceptance machinery: one intended submission per campaign, all gates enforced."""
    ids = _setup_two(conn)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id IN (?,?)", (ids["truck-provider"], ids["cybersecurity"]))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('a@tp.example.test','tp',?)", (ids["truck-provider"],))
    sec_sid = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='s@sec.example.test'").fetchone()["id"]
    conn.commit()
    cyber = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security services", "owner@example.test")
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cyber, sec_sid, ws.now_iso()))
    conn.commit()
    e = ws.enroll_contact(conn, cyber, "D1", "c@x.test", "owner@example.test")
    # draft campaign: not ready
    r = ws.prepare_campaign_submission(conn, e["enrollment_id"], step=1, recipient="c@x.test", subject="s", body="b")
    assert not r["ready"] and any(x["reason"] == "campaign_not_active" for x in r["reasons"])
    # activate lifecycle + sending: under the operator-confirmed opt-out regime (Dec 25)
    # authorization passes — the remaining gates (workspace, suppression, frequency, sender
    # ownership) are what the decision layer enforces for cyber
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cyber,))
    conn.commit()
    r = ws.prepare_campaign_submission(conn, e["enrollment_id"], step=1, recipient="c@x.test", subject="s", body="b")
    assert r["ready"] and r["sender_account_id"] == sec_sid
    # recruiting campaign: opt-out regime passes authorization
    recr = ws.create_campaign(conn, ids["truck-provider"], "R", "recruiting", "owner@example.test")
    tp_sid = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='a@tp.example.test'").fetchone()["id"]
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (recr, tp_sid, ws.now_iso()))
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (recr,))
    conn.commit()
    e2 = ws.enroll_contact(conn, recr, "D1", "c@x.test", "owner@example.test")
    r = ws.prepare_campaign_submission(conn, e2["enrollment_id"], step=1, recipient="c@x.test", subject="s", body="b")
    assert r["ready"] and r["intent_id"].startswith("li_") and r["sender_account_id"] == tp_sid
    # separate intents per campaign for the same carrier — never the same identity
    i1 = ws.logical_intent_id(recr, e2["enrollment_id"], 1, "c@x.test")
    i2 = ws.logical_intent_id(cyber, e["enrollment_id"], 1, "c@x.test")
    assert i1 != i2


def test_brand_artifact_scan_catches_foreign_language():
    cyber_msg = "Hi — sharing a fraud-prevention checklist for your fleet's safety program."
    assert ws.brand_artifact_scan(cyber_msg, "SecureHaul Security")["clean"]
    contaminated = cyber_msg + " P.S. ask about our lease-purchase program at Truck Provider"
    r = ws.brand_artifact_scan(contaminated, "SecureHaul Security")
    assert not r["clean"] and "truck provider" in r["foreign_artifacts"]
    recr_msg = "88% of gross, dispatch included — flatbed/step-deck."
    assert ws.brand_artifact_scan(recr_msg, "Truck Provider")["clean"]


def test_wizard_complete_route_not_shadowed_by_step_route():
    """regression: /wizard/complete must not be captured as a step name — the testing agent
    caught it returning 400 'unknown wizard step complete' when registered after /wizard/{step}."""
    import inspect
    import app.workspace_api as wapi
    src = inspect.getsource(wapi)
    complete_pos = src.find('"/api/campaigns/{campaign_id}/wizard/complete"')
    step_pos = src.find('"/api/campaigns/{campaign_id}/wizard/{step}"')
    assert complete_pos != -1 and step_pos != -1
    assert complete_pos < step_pos, "fixed-path route must register before the parameterized one"


def test_audience_preview_endpoint_exists():
    import app.workspace_api as wapi
    assert hasattr(wapi, "audience_preview_api")


def test_no_table_collision_with_legacy_campaign_versions():
    """regression: the legacy campaign system already owns a table named campaign_versions
    (version/snapshot/changed_by shape) — the workspace revision ledger must use its own
    distinct table so production databases with the legacy table never collide."""
    import inspect
    import app.workspaces as wsmod
    src = inspect.getsource(wsmod)
    assert "campaign_revisions" in src
    assert "INSERT INTO campaign_versions" not in src
    assert "FROM campaign_versions" not in src

def test_dispatch_rechecks_cross_workspace_frequency(conn):
    """The shared frequency guard is enforced at DISPATCH time, not just enqueue: a contact
    mailed by one business within the window must not receive the sibling business's mail
    even when the row was enqueued before the first send happened. same-workspace operation
    is unaffected — legacy single-workspace sending unchanged."""
    from app import ses as s
    ids = _setup_two(conn)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id IN (?,?)", (ids["truck-provider"], ids["cybersecurity"]))
    # foreign (truck-provider) sender mailed this contact 2 days ago
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('a@tp.example.test','tp',?)", (ids["truck-provider"],))
    tp_sid = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='a@tp.example.test'").fetchone()["id"]
    conn.execute("INSERT INTO sent_messages(recipient,sender_account_id,status,created_at) VALUES('c@x.test',?,'sent',?)", (tp_sid, _ago(2)))
    # cyber campaign is the one trying to send now
    cyber = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security services", "owner@example.test")
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cyber,))
    conn.execute("UPDATE campaigns SET active=1 WHERE id=?", (cyber,))
    conn.commit()
    dec = s.dispatch_decision(conn, recipient="c@x.test", dot_number="", is_first_touch=True, campaign_id=cyber)
    assert not dec["allow"] and dec["rule"] == "shared_frequency_guard", dec
    # a clean contact passes
    dec2 = s.dispatch_decision(conn, recipient="clean@x.test", dot_number="", is_first_touch=True, campaign_id=cyber)
    assert dec2["allow"], dec2


def test_dispatch_frequency_same_workspace_unaffected(conn, monkeypatch):
    # pin permissive day policy — frequency semantics are the unit under test,
    # not whether today happens to be a follow-up day on the wall clock
    monkeypatch.setattr("app.ses.sending_policy", lambda c, when=None: {"first_touch": True, "followup": True})
    from app import ses as s
    ids = _setup_two(conn)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["truck-provider"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('a@tp.example.test','tp',?)", (ids["truck-provider"],))
    tp_sid = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='a@tp.example.test'").fetchone()["id"]
    # same-workspace sender mailed the contact yesterday — recruiting follow-ups must NOT defer
    conn.execute("INSERT INTO sent_messages(recipient,sender_account_id,status,created_at) VALUES('c@x.test',?,'sent',?)", (tp_sid, _ago(1)))
    recr = ws.create_campaign(conn, ids["truck-provider"], "R", "recruiting", "owner@example.test")
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (recr,))
    conn.execute("UPDATE campaigns SET active=1 WHERE id=?", (recr,))
    conn.commit()
    dec = s.dispatch_decision(conn, recipient="c@x.test", dot_number="", is_first_touch=False, campaign_id=recr)
    assert dec["allow"], dec

def test_activation_blocked_without_postal_identity(conn):
    """CAN-SPAM substance over flags: a fully-configured, approved, sender-owned campaign
    still cannot activate with no postal identity anywhere — compliance is not a courtesy."""
    ids = _setup_two(conn)
    cid = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security", "owner@example.test")
    _materialize_seq(conn, cid)
    conn.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (ids["cybersecurity"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    sid = conn.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    conn.commit()
    ws.approve_revision(conn, cid, 1, "owner@example.test")
    gate = ws.activation_gate(conn, cid, "owner@example.test", confirm_revision=1)
    assert not gate["activatable"]
    assert any(b["reason"] == "no_postal_identity" for b in gate["blockers"])
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=1)
    assert not res["activated"]
    # workspace-specific postal clears the blocker
    conn.execute("UPDATE workspaces SET postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    conn.commit()
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=1)
    assert res["activated"]


def test_activation_blocked_without_sequence_steps(conn):
    """Dispatchability substance: a campaign with no materialized sequence would activate,
    enroll — and send exactly nothing, silently (zero-step enrollments close invalid_sequence).
    the gate must surface it before the operator concludes the pipeline is live."""
    ids = _setup_two(conn)
    cid = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security", "owner@example.test")
    # note: NO _materialize_seq — the campaign has no sequence at all
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    sid = conn.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    conn.commit()
    ws.approve_revision(conn, cid, 1, "owner@example.test")
    gate = ws.activation_gate(conn, cid, "owner@example.test", confirm_revision=1)
    assert not gate["activatable"]
    assert any(b["reason"] == "no_sequence_steps" for b in gate["blockers"]), gate["blockers"]
    # materializing clears it
    _materialize_seq(conn, cid)
    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=1)
    assert res["activated"]

def test_sending_enable_is_the_final_deliberate_step(conn):
    """activation only makes a campaign ELIGIBLE — sending enablement is the second,
    separate human-intent switch. enable: owner-only, lifecycle must be active, gate
    re-validated FRESH. disable: safe direction, always allowed for managers."""
    ids = _setup_two(conn)
    cid = ws.create_campaign(conn, ids["cybersecurity"], "Sec", "security", "owner@example.test")
    _materialize_seq(conn, cid)
    conn.execute("UPDATE workspaces SET configured=1, status='active', postal_address='100 Test Way, Austin TX 78701' WHERE id=?", (ids["cybersecurity"],))
    conn.execute("INSERT INTO sender_accounts(sender_email,label,workspace_id) VALUES('s@sec.example.test','sec',?)", (ids["cybersecurity"],))
    sid = conn.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    conn.commit()
    ws.approve_revision(conn, cid, 1, "owner@example.test")

    # cannot enable before activation — enablement is never the first step
    res = ws.set_sending_enabled(conn, cid, "owner@example.test", True, confirm_revision=1)
    assert res["refused"] and res["reason"] == "campaign_not_active"

    res = ws.activate_campaign(conn, cid, "owner@example.test", confirm_revision=1)
    assert res["activated"]

    # non-owner cannot enable (owner-only switch)
    import pytest
    with pytest.raises(PermissionError):
        ws.set_sending_enabled(conn, cid, "viewer@example.test", True, confirm_revision=1)

    # owner enables — gate re-validated fresh inside
    res = ws.set_sending_enabled(conn, cid, "owner@example.test", True, confirm_revision=1)
    assert res["sending_enabled"] is True
    link = conn.execute("SELECT sending_enabled FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
    assert link["sending_enabled"] == 1

    # disable is the safe direction — always allowed
    res = ws.set_sending_enabled(conn, cid, "owner@example.test", False)
    assert res["sending_enabled"] is False

    # gate freshness: edit AFTER approval invalidates re-enablement (approval_stale)
    ws.snapshot_revision(conn, cid, "owner@example.test")
    conn.commit()
    res = ws.set_sending_enabled(conn, cid, "owner@example.test", True, confirm_revision=1)
    assert res["refused"] and res["reason"] == "gate_not_passing"

def test_empty_email_can_never_be_a_member(conn):
    """defense in depth: even if an empty-string membership row ever exists (legacy bootstrap,
    manual insert, bug), an unauthenticated/empty actor must not match it — otherwise every
    anonymous request would act as workspace owner. regression for the tester's finding."""
    ids = _setup_two(conn)
    conn.execute("INSERT INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                 (ids["cybersecurity"], "", "owner", ws.now_iso()))
    conn.commit()
    assert ws.user_role(conn, ids["cybersecurity"], "") is None
    assert ws.user_role(conn, ids["cybersecurity"], None) is None
    import pytest
    with pytest.raises(PermissionError):
        ws.require_workspace_role(conn, ids["cybersecurity"], "", "viewer")
    # a real member is unaffected
    conn.execute("INSERT INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                 (ids["cybersecurity"], "real@example.test", "owner", ws.now_iso()))
    conn.commit()
    assert ws.user_role(conn, ids["cybersecurity"], "real@example.test") == "owner"

