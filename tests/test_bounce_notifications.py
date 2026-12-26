"""Bounce/complaint notification handling regression tests (synthetic, deterministic, no network)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT, email_address TEXT, legal_name TEXT, phy_state TEXT, "
        "authority_status TEXT, power_units INTEGER, truck_units INTEGER)"
    )
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses
    import app.alerts as alerts
    import app.workspaces as ws

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    ws.ensure_workspace_schema(conn)
    conn.commit()
    conn.close()

    # isolation: never allow real network/provider notifications
    monkeypatch.setattr(alerts, "fire_alert", lambda *a, **k: False)
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    monkeypatch.setattr(ses, "ses_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network SES")))
    return {"odb": odb, "fdb": fdb, "ses": ses, "ws": ws}


def _db(env):
    c = env["ses"].connect()
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _seed_lead(env, dot: str, email: str, state: str = "TX"):
    conn = _db(env)
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.execute(
        "INSERT OR REPLACE INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state,power_units,truck_units) VALUES(?,?,?,?,?,?)",
        (dot, email, f"Lead {dot}", state, 1, 1),
    )
    conn.execute(
        "INSERT OR REPLACE INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES(?, 'queued', ?, ?)",
        (dot, "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
    )
    conn.commit()
    conn.close()


def _seed_sent_and_pending(conn, dot: str, email: str, *, msg_id="msg-1"):
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,provider_message_id) VALUES(?,?,?,?,?,?,?)",
        (dot, email, "subj", "body", "sent", "2026-01-01 00:00:00", msg_id),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(?,?,?,?,?,?,?,?,?)",
        (dot, email, "followup", "body", "pending", "2020-01-01 00:00:00", "2026-01-01 00:00:00", "2026-01-01 00:00:00", 2),
    )


def test_hard_bounce_suppresses_durably_and_blocks_reenrollment_send(env, monkeypatch):
    ses = env["ses"]
    ws = env["ws"]
    email = "hardbounce@example.com"
    _seed_lead(env, "DHB", email)
    conn = _db(env)
    _seed_sent_and_pending(conn, "DHB", email, msg_id="hb-1")
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.commit()

    payload = {
        "notificationType": "Bounce",
        "bounce": {
            "bounceType": "Permanent",
            "bouncedRecipients": [{"emailAddress": email, "diagnosticCode": "550 user unknown"}],
        },
        "mail": {"messageId": "hb-1"},
    }
    res = ses.process_ses_payload(conn, payload)
    assert res["permanent"] is True
    assert res["suppressed"] >= 1

    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DHB'").fetchone()
    q = conn.execute("SELECT status,error FROM send_queue WHERE dot_number='DHB'").fetchone()
    msg = conn.execute("SELECT bounced_at FROM sent_messages WHERE dot_number='DHB'").fetchone()
    assert lead["status"] == "do_not_contact"
    assert q["status"] == "cancelled"
    assert "bounce" in (q["error"] or "").lower()
    assert msg["bounced_at"] is not None
    assert ses.is_blocked(conn, email) is True
    blocked_reason = ses.recipient_is_suppressed(conn, email)
    assert blocked_reason

    # simulate re-enrollment attempt: new workspace/campaign must still be blocked
    ws.ensure_workspace_schema(conn)
    conn.execute("INSERT OR IGNORE INTO workspaces(id,name,slug,created_at,updated_at) VALUES(1,'ReEnroll WS','reenroll-ws','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(100,'Camp',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,created_at,updated_at) VALUES(100,1,'active',1,0,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO enrollments(campaign_id,contact_email,dot_number,workspace_id,sequence_id,status,step,next_follow_up,enrolled_at,updated_at) VALUES(100,?,?,?,NULL,'active',0,'2020-01-01','2026-01-02','2026-01-02')", (email, 'DHB', 1))
    conn.execute("UPDATE outreach_leads SET status='queued', updated_at=? WHERE dot_number='DHB'", ("2026-01-02 00:00:00",))
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,campaign_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("DHB", email, "re-enroll", "body", "pending", "2020-01-01 00:00:00", "2026-01-02 00:00:00", "2026-01-02 00:00:00", 1, 100),
    )
    conn.commit()

    dec = ses.dispatch_decision(conn, recipient=email, dot_number="DHB", is_first_touch=True, campaign_id=100)
    assert dec["allow"] is False
    assert dec["rule"] in ("recipient_suppressed", "permission_ineligible")
    conn.close()


def test_complaint_notification_suppresses_immediately(env):
    ses = env["ses"]
    email = "complaint@example.com"
    _seed_lead(env, "DCM", email)
    conn = _db(env)
    _seed_sent_and_pending(conn, "DCM", email, msg_id="cp-1")
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.commit()

    payload = {
        "notificationType": "Complaint",
        "complaint": {"complainedRecipients": [{"emailAddress": email}]},
        "mail": {"messageId": "cp-1"},
    }
    res = ses.process_ses_payload(conn, payload)
    assert res["permanent"] is True
    assert res["suppressed"] >= 1

    assert ses.is_blocked(conn, email) is True
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DCM'").fetchone()
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DCM'").fetchone()
    perm = conn.execute("SELECT status, source FROM recipient_permissions WHERE contact=?", (email,)).fetchone()
    assert lead["status"] == "do_not_contact"
    assert q["status"] == "cancelled"
    assert perm is not None
    assert perm["status"] == "withdrawn"
    assert "complaint" in (perm["source"] or "").lower()

    dec = ses.dispatch_decision(conn, recipient=email, dot_number="DCM", is_first_touch=False)
    assert dec["allow"] is False
    conn.close()


def test_soft_bounce_does_not_permanently_suppress(env):
    ses = env["ses"]
    email = "soft@example.com"
    _seed_lead(env, "DSF", email)
    conn = _db(env)
    _seed_sent_and_pending(conn, "DSF", email, msg_id="sb-1")
    conn.commit()

    payload = {
        "notificationType": "Bounce",
        "bounce": {
            "bounceType": "Transient",
            "bouncedRecipients": [{"emailAddress": email, "diagnosticCode": "452 mailbox full"}],
        },
        "mail": {"messageId": "sb-1"},
    }
    res = ses.process_ses_payload(conn, payload)
    assert res["permanent"] is False
    assert res["suppressed"] == 0

    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DSF'").fetchone()
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DSF'").fetchone()
    assert lead["status"] == "queued"
    assert q["status"] == "pending"
    assert ses.is_blocked(conn, email) is False
    assert ses.recipient_is_suppressed(conn, email) == ""

    # classifier path also must not suppress transient failures
    marked = ses.mark_bounce(conn, email, "452 4.2.2 mailbox full, try again later")
    assert marked is True
    assert ses.is_blocked(conn, email) is False
    q2 = conn.execute("SELECT status FROM send_queue WHERE dot_number='DSF'").fetchone()
    assert q2["status"] == "pending"
    conn.close()


def test_suppression_survives_across_workspaces(env):
    ses = env["ses"]
    ws = env["ws"]
    email = "crossws@example.com"
    _seed_lead(env, "DWS", email)
    conn = _db(env)
    ws.ensure_workspace_schema(conn)
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.execute("INSERT OR IGNORE INTO workspaces(id,name,slug,created_at,updated_at) VALUES(10,'WS A','ws-a','2026-01-01','2026-01-01')")
    conn.execute("INSERT OR IGNORE INTO workspaces(id,name,slug,created_at,updated_at) VALUES(11,'WS B','ws-b','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(200,'Camp A',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(201,'Camp B',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,created_at,updated_at) VALUES(200,10,'active',1,0,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,created_at,updated_at) VALUES(201,11,'active',1,0,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO enrollments(campaign_id,contact_email,dot_number,workspace_id,sequence_id,status,step,next_follow_up,enrolled_at,updated_at) VALUES(200,?, 'DWS',10,NULL,'active',0,'2020-01-01','2026-01-01','2026-01-01')", (email,))
    _seed_sent_and_pending(conn, "DWS", email, msg_id="ws-1")
    conn.execute("UPDATE send_queue SET campaign_id=? WHERE dot_number='DWS'", (200,))
    conn.commit()

    # hard bounce in workspace A context
    payload = {
        "notificationType": "Bounce",
        "bounce": {"bounceType": "Permanent", "bouncedRecipients": [{"emailAddress": email}]},
        "mail": {"messageId": "ws-1"},
    }
    ses.process_ses_payload(conn, payload)
    assert ses.is_blocked(conn, email) is True

    # attempt to enroll/send in workspace B
    conn.execute("INSERT INTO enrollments(campaign_id,contact_email,dot_number,workspace_id,sequence_id,status,step,next_follow_up,enrolled_at,updated_at) VALUES(201,?, 'DWS',11,NULL,'active',0,'2020-01-01','2026-01-02','2026-01-02')", (email,))
    conn.execute("UPDATE outreach_leads SET status='queued', updated_at=? WHERE dot_number='DWS'", ("2026-01-02 00:00:00",))
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,campaign_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("DWS", email, "ws-b", "body", "pending", "2020-01-01 00:00:00", "2026-01-02 00:00:00", "2026-01-02 00:00:00", 1, 201),
    )
    conn.commit()

    dec_b = ses.dispatch_decision(conn, recipient=email, dot_number="DWS", is_first_touch=True, campaign_id=201)
    assert dec_b["allow"] is False
    assert dec_b["rule"] in ("recipient_suppressed", "permission_ineligible")

    # global suppression evidence
    reason = ses.recipient_is_suppressed(conn, email)
    assert reason
    conn.close()
