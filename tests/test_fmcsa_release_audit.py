"""Release contracts for scaramalac/fmcsa-lead-engine @ 645ae49.
Run from a disposable checkout with its test dependencies and network disabled.
Copy this file to tests/ and run python -m pytest -q tests/test_fmcsa_release_audit.py.
No real recipients, live providers, secrets or production data. Baseline failures
are intentional. Port fixture wiring as needed, preserve the behavioral assertions.
"""
from datetime import datetime, timezone
import json
import smtplib

import pytest
from test_review import audit, env, grant_synthetic_permission
from test_cyber2027_sendtime import _seed_series, _queue_cyber_row
from test_intraday_pace import _conn, _fake_now, _settings
from app import clock, cyber2027 as cy, cyber2027_api as api, deliverability as auth
from app import ses, workspaces as ws

real_window = ses.recipient_window
addr = "a1@example.com"


def test_control_worker_accepts_one_synthetic_message(audit):
    audit.prepare()
    audit.s.process_send_queue(1)
    assert audit.calls == [addr]


def test_control_pause_prevents_submission(audit):
    audit.prepare()
    audit.s.save_settings({"sending_paused": "1"})
    audit.s.process_send_queue(1)
    assert not audit.calls


def _feedback(a, event):
    a.s.ensure_fmcsa_attached(a.db)
    a.db.executemany("""INSERT INTO sent_messages(dot_number,recipient,provider_message_id,status,created_at)
        VALUES ('A1',? ,?,'sent',?)""", [(addr, k, a.s.now_iso()) for k in ("old", "new")])
    a.db.commit()
    payload = {"notificationType": event, "mail": {"messageId": "new", "destination": [addr]},
               "complaint": {"feedbackId": "fb", "complainedRecipients": [{"emailAddress": addr}]},
               "bounce": {"feedbackId": "fb", "bounceType": "Permanent", "bouncedRecipients": [{"emailAddress": addr}]}}
    del payload["bounce" if event == "Complaint" else "complaint"]
    a.s.process_ses_payload(a.db, payload)
    a.db.commit()
    assert a.db.execute("SELECT 1 FROM blocklist WHERE value=?", (addr,)).fetchone()
    return [tuple(r) for r in a.db.execute("""SELECT provider_message_id,bounced_at IS NOT NULL,
            complained_at IS NOT NULL FROM sent_messages WHERE recipient=? ORDER BY id""", (addr,))]


def test_complaint_hits_exact_message_and_only_complaint_counter(audit):
    assert _feedback(audit, "Complaint") == [("old", 0, 0), ("new", 0, 1)]


def test_bounce_hits_exact_message(audit):
    assert _feedback(audit, "Bounce") == [("old", 0, 0), ("new", 1, 0)]


def test_sqs_ack_after_commit(audit, monkeypatch):
    a = audit
    a.s.ensure_fmcsa_attached(a.db)
    a.db.commit()
    visible = []
    class Queue:
        def receive_message(self, **kw):
            event = {"eventType": "Delivery", "mail": {"messageId": "test-id"},
                     "delivery": {"recipients": [addr], "timestamp": "2027-01-01T10:00:00Z"}}
            return {"Messages": [{"Body": json.dumps(event), "ReceiptHandle": "mock"}]}

        def delete_message(self, **kw):
            visible.append(not a.db.in_transaction)
    monkeypatch.setattr(a.s, "aws_client", lambda *args: Queue())
    out = a.s.poll_sqs_messages({"sqs_queue_url": "offline"}, a.db, max_batches=1)
    assert visible == [True], (visible, out)


def test_ambiguous_submission_never_replays(audit, monkeypatch):
    a = audit
    a.prepare()
    accepted = []
    def accepted_then_lost_reply(*args, **kwargs):
        accepted.append("accepted-by-fake")
        raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
    monkeypatch.setattr(a.s, "send_email", accepted_then_lost_reply)
    a.s.process_send_queue(1)
    row = tuple(a.db.execute("SELECT status,error FROM send_queue").fetchone())
    assert len(accepted) == 1
    a.db.execute("UPDATE send_queue SET scheduled_at='2000-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    a.s.process_send_queue(1)
    assert len(accepted) == 1 and row[0] == "uncertain", (accepted, row)


def test_health_stop_is_a_hold_not_contact_withdrawal(audit, monkeypatch):
    a = audit
    a.prepare()
    monkeypatch.setattr(a.s, "complaint_rate_exceeded", lambda conn: True)
    a.s.process_send_queue(1)
    assert not a.calls
    state = (a.db.execute("SELECT status FROM send_queue").fetchone()[0],
             a.db.execute("SELECT status FROM outreach_leads WHERE dot_number='A1'").fetchone()[0],
             a.db.execute("SELECT count(*) FROM send_attempts WHERE finished_at IS NULL").fetchone()[0])
    assert state[0] in ("pending", "deferred", "held") and state[1] != "suppressed" and state[2] == 0, state


def test_permission_service_failure_holds(audit, monkeypatch):
    a = audit
    a.prepare()
    def unavailable(*args, **kwargs):
        raise RuntimeError("permission ledger offline")
    monkeypatch.setattr(a.s, "recipient_eligible", unavailable)
    dec = a.s.dispatch_decision(a.db, recipient=addr, dot_number="A1", is_first_touch=True)
    assert not dec["allow"], dec


def test_missing_campaign_is_ineligible(audit):
    a = audit
    a.prepare()
    a.s.ensure_campaigns_schema(a.db)
    ws.ensure_workspace_schema(a.db)
    dec = a.s.dispatch_decision(a.db, recipient=addr, dot_number="A1", campaign_id=999999, is_first_touch=True)
    assert not dec["allow"], dec


def test_mismatched_workspace_at_final_gate(audit):
    a = audit
    a.prepare()
    a.s.ensure_campaigns_schema(a.db)
    ids = ws.bootstrap_base_workspaces(a.db)
    cid = a.db.execute("INSERT INTO campaigns(name,active,statuses_include) VALUES('Scoped',1,'active')").lastrowid
    a.db.execute("""INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,created_at,updated_at)
                  VALUES(?,?,'active',1,?,?)""", (cid, ids["truck-provider"], a.s.now_iso(), a.s.now_iso()))
    a.db.commit()
    dec = a.s.dispatch_decision(a.db, recipient=addr, dot_number="A1", is_first_touch=True,
                                campaign_id=cid, workspace_id=ids["cybersecurity"])
    assert not dec["allow"], dec


def test_zero_limit_changed_after_claim_stops_handoff(audit, monkeypatch):
    a = audit
    a.prepare()
    real = a.s.execute_authorized_submission
    changes = []
    def lower_limit(*args, **kwargs):
        a.s.save_settings({"daily_limit": "0"})
        changes.append(a.s.ses_settings(a.db)["daily_limit"])
        return real(*args, **kwargs)
    monkeypatch.setattr(a.s, "execute_authorized_submission", lower_limit)
    out = a.s.process_send_queue(1)
    assert changes == ["0"], out
    assert not a.calls, (changes, a.calls)


def test_unmapped_state_outside_business_window(audit, monkeypatch):
    a = audit
    a.prepare()
    a.reg.execute("UPDATE leads SET phy_state=''")
    a.reg.commit()
    monkeypatch.setattr(clock, "clock_override", datetime(2027, 1, 5, 2, 30))
    monkeypatch.setattr(a.s, "recipient_window", real_window)
    a.s.save_settings({"send_window_start": "08:00", "send_window_end": "18:00"})
    assert not real_window(a.s.ses_settings(a.db), "")[0]
    a.s.process_send_queue(1)
    assert not a.calls


def test_no_makeup_deficit_with_zero_global_budget(monkeypatch):
    conn = _conn()
    _fake_now(monkeypatch, "16:15")
    conn.execute("INSERT INTO settings(key,value) VALUES ('daily_limit','0')")
    out = ses.intraday_pace_state(conn, dict(_settings(), daily_limit="0"))
    assert out["deficit"] == 0 and out["scale"] <= 1, out


def test_selected_dkim_target_failure_is_actionable(audit, monkeypatch):
    monkeypatch.setattr(auth, "ses_dkim_tokens", lambda d: ["sel1", "sel2", "sel3"])
    monkeypatch.setattr(auth, "dns_cname", lambda d: ["other.invalid."])
    monkeypatch.setattr(auth, "dns_txt", lambda d: ["v=DMARC1; p=none"] if d.startswith("_dmarc.") else ["v=spf1 include:amazonses.com -all"])
    out = auth.daily_auth_check(audit.db)
    assert out and all(any("dkim" in p.lower() for p in r["problems"]) for r in out), out


def test_cyber_reconciler_reaches_next_page(audit, monkeypatch):
    db = audit.db
    cy.ensure_cyber2027_schema(db)
    t = "2027-01-01"
    for key in ["A1", "A2", "A3"]:
        bid = db.execute("""INSERT INTO cyber2027_business(workspace_id,canonical_key,dot_number,status,created_at,updated_at)
                 VALUES(1,?,?,'active',?,?)""", (key, key, t, t)).lastrowid
        db.execute("INSERT INTO cyber2027_series(business_id,updated_at) VALUES (?,?)", (bid, t))
    db.commit()
    seen = []
    def inspect(conn, step, biz, now, **kwargs):
        seen.append(biz["dot_number"])
        return {"actions": ["already pending"]}
    monkeypatch.setattr(cy, "reconcile_series", inspect)
    for i in range(4):
        cy.reconcile_all(db, datetime(2027, 1, 2, 12, i, tzinfo=timezone.utc), limit=2, workspace_id=1)
    assert set(seen) == {"A1", "A2", "A3"}, seen


def test_warmup_enrollment_keeps_admitted_size_at_recheck(audit, monkeypatch):
    a = audit
    monkeypatch.setattr(cy, "warmup_is_active", lambda *args, **kwargs: True)
    bid, sid, lead = _seed_series(a.db, fleet=12)
    grant_synthetic_permission(a.db, addr)
    lid = _queue_cyber_row(a.db, sid, lead)
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE logical_id=?", (lid,))
    a.db.commit()
    monkeypatch.setattr(api, "eligibility_lookup", lambda *args: lead)
    assert cy.evaluate_eligibility(lead, warmup_active=None)["verdict"] == "eligible"
    a.s.process_send_queue(1)
    row = tuple(a.db.execute("SELECT status,error FROM send_queue WHERE logical_id=?", (lid,)).fetchone())
    assert row[0] != "cancelled" or "eligibility lost" not in row[1], row


@pytest.mark.parametrize("kind,n", [("i", 3), ("n", 1)])
def test_cyber_later_steps_are_followups(audit, kind, n):
    db = audit.db
    audit.prepare()
    ids = ws.bootstrap_base_workspaces(db)
    wid = ids["cybersecurity"]
    db.execute("UPDATE sender_accounts SET workspace_id=?", (wid,))
    cy.ensure_cyber2027_schema(db)
    audit.s._ensure_logical_id_columns(db)
    db.commit()
    lid = cy.logical_id_for(1, kind, n)
    row = dict(workspace_id=wid, dot_number="A1", recipient=addr, series_id=1,
               logical_id=lid, subject="Test", body="Test")
    assert api.real_enqueue(db, row)
    step = db.execute("SELECT step_order FROM send_queue WHERE logical_id=?", (lid,)).fetchone()[0]
    assert step > 1, (kind, n, step)


def test_workspace_appointments_do_not_coalesce(audit):
    from app.consultations import record_consultation
    r1 = record_consultation(audit.db, addr, "2027-06-15T14:00:00Z", workspace_id=1)
    r2 = record_consultation(audit.db, addr, "2027-06-15T14:00:00Z", workspace_id=2)
    assert r1["ok"] and r2["ok"] and r1["id"] != r2["id"], (r1, r2)


def test_ab_stats_real_schema_human_reply(audit):
    db = audit.db
    db.execute("""INSERT INTO sent_messages(dot_number,recipient,subject,status,created_at,replied_at)
                VALUES ('A1',?,'demo','sent',?,?)""", (addr, audit.s.now_iso(), audit.s.now_iso()))
    result = next(r for r in auth.ab_stats(db) if r["subject"] == "demo")
    assert result["reply_rate"] == 100, result


def test_future_queue_does_not_exhaust_today(audit):
    a = audit
    settings = dict(a.s.ses_settings(a.db), daily_limit="20", auto_queue_daily="20")
    baseline = a.s.dynamic_intake_target(a.db, settings, 20, 4)
    assert baseline["target"] > 0, baseline
    for i in range(20):
        a.db.execute("""INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at)
                       VALUES(?,?,'demo','demo','pending','2099-12-15T14:00:00Z',?,?)""",
                     (str(i), "test%d@example.com" % i, a.s.now_iso(), a.s.now_iso()))
    result = a.s.dynamic_intake_target(a.db, settings, 20, 4)
    assert result["spare"] == baseline["spare"], (baseline, result)


def test_unavailable_timezone_cannot_turn_closed_into_open(audit, monkeypatch):
    a = audit
    a.prepare()
    monkeypatch.setattr(clock, "clock_override", datetime(2027, 1, 5, 2, 30))
    monkeypatch.setattr(a.s, "recipient_window", real_window)
    monkeypatch.setattr(a.s, "recipient_tz", lambda state: None)
    a.s.save_settings({"send_window_start": "08:00", "send_window_end": "18:00"})
    assert not real_window(a.s.ses_settings(a.db), "TX")[0]
    out = a.s.process_send_queue(1)
    assert not a.calls, out


@pytest.mark.parametrize("arm", ["A", "B"])
def test_cyber_cta_survives_config_to_mime(audit, monkeypatch, arm):
    from email import policy
    from email.parser import BytesParser
    from app.cyber_cta import SCORE_LABELS
    a = audit
    a.prepare()
    origin = "https://score.example.org"
    a.db.executemany("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES (?,?,?)",
                     [("cyber_cta_origin", origin, a.s.now_iso()), ("cyber_cta_enabled", "1", a.s.now_iso())])
    rendered = cy.render_message({"subjects": ["For your team"], "body": "A review for your team."},
                                 0, True, "Test address", "https://example.org", cta_arm=arm)
    a.db.execute("UPDATE send_queue SET subject=?, body=?", (rendered["subject"], rendered["body"]))
    a.db.commit()
    wire = []
    class Fake:
        def send_email(self, **kw):
            wire.append(BytesParser(policy=policy.default).parsebytes(kw["Content"]["Raw"]["Data"]))
            return {"MessageId": "fake-wire-1"}
    monkeypatch.setattr(a.s, "mail_client", lambda *args, **kw: Fake())
    monkeypatch.setattr(a.s, "ses_client", lambda *args, **kw: Fake())
    out = a.s.process_send_queue(1)
    status = tuple(a.db.execute("SELECT status,error FROM send_queue").fetchone())
    assert len(wire) == 1, (status, out)
    html = wire[0].get_body(preferencelist=("html",)).get_content()
    assert html.count(origin + "/book") == html.count(origin + "/score") == 1 and SCORE_LABELS[arm] in html
    assert wire[0]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "{{" not in html and "/api/click/" not in html


def test_cross_sender_use_stopped_by_worker(audit):
    a = audit
    a.prepare()
    a.s.ensure_campaigns_schema(a.db)
    ids = ws.bootstrap_base_workspaces(a.db)
    cid = a.db.execute("INSERT INTO campaigns(name,active,statuses_include) VALUES('Scoped',1,'active')").lastrowid
    a.db.execute("""INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,created_at,updated_at)
                  VALUES(?,?,'active',1,?,?)""", (cid, ids["truck-provider"], a.s.now_iso(), a.s.now_iso()))
    a.db.execute("UPDATE sender_accounts SET workspace_id=?", (ids["cybersecurity"],))
    sid = a.db.execute("SELECT id FROM sender_accounts WHERE enabled=1 LIMIT 1").fetchone()[0]
    a.db.execute("UPDATE send_queue SET sender_account_id=?, campaign_id=?", (sid, cid))
    a.db.commit()
    assert not ws.sender_workspace_check(a.db, cid, sid)
    out = a.s.process_send_queue(1)
    assert not a.calls, out


def test_intake_zero_accepted_as_zero(audit):
    from test_review import grant_all_fixture_leads
    a = audit
    grant_all_fixture_leads(a.db, a.reg)
    a.s.save_settings({"auto_queue_daily": "0"})
    assert a.s.ses_settings(a.db)["auto_queue_daily"] == "0"
    assert a.s.auto_queue_leads() == 0


def test_daily_fill_operator_limit_across_refills(audit):
    from test_review import grant_all_fixture_leads
    a = audit
    grant_all_fixture_leads(a.db, a.reg)
    a.s.save_settings({"auto_queue_daily": "1"})
    assert a.s.auto_queue_leads() == 1
    assert a.s.auto_queue_leads("intraday-refill") == 0


def test_thread_excludes_different_sequence(audit):
    db = audit.db
    db.execute("""INSERT INTO sent_messages(dot_number,recipient,sequence_id,step_order,subject,status,created_at,rfc_message_id)
                   VALUES('A1','elsewhere@example.com',32,1,'Other work','sent',?,'<prior@example.org>')""", (audit.s.now_iso(),))
    hdr, _ = audit.s.thread_headers_for(db, "A1", 80, 2, "sender@example.org")
    assert "In-Reply-To" not in hdr and "References" not in hdr, hdr


def test_preview_active_only_matches_fill(audit):
    from app.workspace_api import fill_audience
    a = audit
    db = a.db
    a.s.ensure_campaigns_schema(db)
    ids = ws.bootstrap_base_workspaces(db)
    w = ids["cybersecurity"]
    db.execute("UPDATE sender_accounts SET workspace_id=?", (w,))
    cid = db.execute("INSERT INTO campaigns(name,active,statuses_include) VALUES('Scoped',1,'active')").lastrowid
    db.execute("""INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,created_at,updated_at)
                  VALUES(?,?,'active',1,?,?)""", (cid, w, a.s.now_iso(), a.s.now_iso()))
    db.commit()
    a.reg.execute("UPDATE leads SET power_units=75")
    a.reg.commit()
    a.s.ensure_fmcsa_attached(db)
    for e in a.reg.execute("SELECT email_address FROM leads"):
        grant_synthetic_permission(db, e[0])
    out = fill_audience(db, cid, w, min_trucks=50)
    included = [r[0] for r in db.execute("""SELECT DISTINCT lower(l.authority_status) FROM enrollments e
                  JOIN fmcsa.leads l ON e.dot_number=l.dot_number WHERE e.campaign_id=?""", (cid,))]
    assert set(included) == {"active"}, (out, included)


def test_other_deal_does_not_stop_cyber_series(audit):
    from app.opportunities import ensure_opportunities_schema
    a = audit
    ids = ws.bootstrap_base_workspaces(a.db)
    ensure_opportunities_schema(a.db)
    t = a.s.now_iso()
    a.db.execute("""INSERT INTO opportunities(workspace_id,dot_number,stage,opened_at,created_at,updated_at)
                   VALUES(?,'A1','open',?,?,?)""", (ids["truck-provider"], t, t, t))
    assert not api.opt_out_check(a.db, dict(workspace_id=ids["cybersecurity"], dot_number="A1", email=addr))


def test_invalid_dmarc_is_not_pass(monkeypatch):
    monkeypatch.setattr(auth, "ses_dkim_tokens", lambda d: ["sel1"])
    monkeypatch.setattr(auth, "dns_cname", lambda d: ["sel1.dkim.amazonses.com"])
    monkeypatch.setattr(auth, "dns_txt", lambda d: ["v=DMARC1; p=invalid"] if d.startswith("_dmarc.") else ["v=spf1 include:amazonses.com -all"])
    assert auth.check_domain_auth("example.org")["dmarc"] != "pass"


def test_warmup_day_zero_follows_business_day(monkeypatch):
    monkeypatch.setattr(clock, "clock_override", datetime(2027, 1, 2, 0, 30))
    account = dict(ramp_start="2027-01-01", created_at="2027-01-01", daily_limit=100, warmup_enabled=1)
    assert ses.effective_daily_cap(account) == 8


def test_registry_refresh_preserves_unrefreshed_cohort(tmp_path, monkeypatch):
    """Supply both rows in the fixture source too, so authoritative deletion cannot explain loss."""
    import ingest
    import sqlite3
    for k, val in [("DATA", tmp_path), ("DB_PATH", tmp_path / "registry.db"),
                   ("BUILD_DB_PATH", tmp_path / "registry.new.db"), ("ROOT", tmp_path)]:
        monkeypatch.setattr(ingest, k, val)
    db = sqlite3.connect(ingest.DB_PATH)
    ingest.create_schema(db)
    db.execute("INSERT INTO leads(dot_number,power_units,authority_status) VALUES('10002',75,'active')")
    db.commit()
    db.close()
    census = tmp_path / "census.csv"
    census.write_text("dot_number,legal_name,power_units,status_code,email_address\n10001,Small,1,A,a@example.com\n10002,Large,75,A,b@example.com\n")
    monkeypatch.setattr(ingest, "ensure_downloads", lambda **kw: None)
    monkeypatch.setattr(ingest, "download_full_census", lambda **kw: census)
    monkeypatch.setattr(ingest, "build_authority_index", lambda **kw: {})
    ingest.run_ingest(scope="full")
    db = sqlite3.connect(ingest.DB_PATH)
    rows = dict(db.execute("SELECT dot_number,power_units FROM leads"))
    db.close()
    assert rows == {"10001": 1, "10002": 75}, rows


def test_registry_large_update_preserves_authority_evidence():
    import ingest
    import ingest_large
    import sqlite3
    db = sqlite3.connect(":memory:")
    ingest.create_schema(db)
    db.execute("""INSERT INTO leads(dot_number,power_units,authority_status,usdot_status,authority_type)
               VALUES('10002',75,'active','A','common property')""")
    ingest_large.upsert(db, [{"dot_number": "10002", "power_units": "75", "status_code": "A"}])
    actual = db.execute("SELECT authority_status,usdot_status,authority_type FROM leads WHERE dot_number='10002'").fetchone()
    assert actual == ("active", "A", "common property"), actual


def test_registry_large_import_does_not_overwrite_small_carriers():
    import ingest
    import ingest_large
    import sqlite3
    db = sqlite3.connect(":memory:")
    ingest.create_schema(db)
    db.execute("""INSERT INTO leads(dot_number,power_units,authority_status,usdot_status,fit_category)
               VALUES('10001',2,'active','A','high_confidence')""")
    ingest_large.upsert(db, [{"dot_number": "10001", "power_units": "2", "status_code": "A"}])
    actual = db.execute("SELECT authority_status,usdot_status,fit_category FROM leads WHERE dot_number='10001'").fetchone()
    assert actual == ("active", "A", "high_confidence"), actual


@pytest.mark.parametrize("mode", ["plan", "commit"])
@pytest.mark.parametrize("units, warm", [(12, True), (75, False)])
def test_autofill_can_see_the_selected_band(monkeypatch, mode, units, warm):
    import sqlite3
    from datetime import date
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE send_queue (id INTEGER PRIMARY KEY)")
    db.execute("ATTACH DATABASE ':memory:' AS fmcsa")
    db.execute("""CREATE TABLE fmcsa.leads(dot_number TEXT,legal_name TEXT,email_address TEXT,truck_units INT,
        power_units INT,usdot_status TEXT,carrier_operation TEXT,authority_status TEXT,authority_type TEXT,
        cargo_types TEXT,mcs150_date TEXT,phy_state TEXT,phy_country TEXT,classdef TEXT)""")
    db.execute("""INSERT INTO fmcsa.leads VALUES ('10002','Sample Carrier LLC','test@example.org',?,?,
          'ACTIVE','property','active','common property','General Freight','2026-06-01','TX','US','AUTHORIZED FOR HIRE - PROPERTY')""",
          (units, units))
    monkeypatch.setattr(cy, "warmup_is_active", lambda *args, **kwargs: warm)
    cy.ensure_cyber2027_schema(db)
    d = date(2027, 1, 1)
    lead = dict(db.execute("SELECT * FROM fmcsa.leads").fetchone())
    assert cy.evaluate_eligibility(lead, d, warmup_active=warm)["verdict"] == "eligible"
    job = db.execute("""INSERT INTO cyber2027_autofill_job(workspace_id,mode,criteria_json,created_at,updated_at)
        VALUES(2,?,?,?,?)""", (mode, json.dumps({"permission_evidence": "synthetic fixture only"}), str(d), str(d))).lastrowid
    db.commit()
    run = cy.autofill_scan_batch if mode == "plan" else cy.autofill_commit_batch
    result = run(db, job, on_date=d)
    counts = json.loads(db.execute("SELECT counts_json FROM cyber2027_autofill_job WHERE id=?", (job,)).fetchone()[0])
    assert result["ok"]
    assert counts.get("eligible" if mode == "plan" else "enrolled", 0) == 1, (result, counts)
    assert db.execute("SELECT count(*) FROM send_queue").fetchone()[0] == 0
