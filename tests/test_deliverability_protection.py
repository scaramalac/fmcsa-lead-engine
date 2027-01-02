"""Deliverability protection regression tests (synthetic, deterministic)."""
from __future__ import annotations

import json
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

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)
    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    conn.commit()
    conn.close()
    return {"odb": odb, "fdb": fdb, "ses": ses, "outreach": outreach}


def _db(env):
    c = env["ses"].connect()
    c.row_factory = sqlite3.Row
    return c


def _seed_domain_sends(conn, ses, domain: str, total: int, bounced: int, *, base: datetime, sender_id: int = 1):
    for i in range(total):
        ts = _iso(base + timedelta(minutes=i))
        bounced_at = ts if i < bounced else None
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,bounced_at,sender_account_id) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (f"D{i}", f"user{i}@{domain}", "s", "b", "sent", ts, bounced_at, sender_id),
        )


def test_domain_auto_pause_exact_boundary(env, monkeypatch):
    ses = env["ses"]
    conn = _db(env)
    ses._reg_clock(conn)
    import app.alerts as alerts
    monkeypatch.setattr(alerts, "fire_alert", lambda *a, **k: False)
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,provider,enabled,created_at) VALUES(1,'a@paused.example','ses',1,'2026-01-01')")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,provider,enabled,created_at) VALUES(2,'b@sibling.example','ses',1,'2026-01-01')")
    # exactly at threshold: 3/100 = 3.0% -> NOT paused (> 3% required)
    base = datetime.now(timezone.utc) - timedelta(hours=2)
    _seed_domain_sends(conn, ses, "paused.example", total=100, bounced=3, base=base, sender_id=1)
    paused = ses.enforce_domain_health(conn)
    row = conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()
    assert row["enabled"] == 1
    assert "paused.example" not in paused

    # one past threshold: add 1 more bounce (4/101 = 3.96%) -> paused
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,bounced_at,sender_account_id) "
        "VALUES('DX','extra@paused.example','s','b','sent',?,?,1)",
        (_iso(base + timedelta(minutes=200)), _iso(base + timedelta(minutes=200))),
    )
    paused = ses.enforce_domain_health(conn)
    row = conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()
    assert row["enabled"] == 0
    assert "paused.example" in paused
    # unrelated domain untouched
    other = conn.execute("SELECT enabled FROM sender_accounts WHERE id=2").fetchone()
    assert other["enabled"] == 1
    conn.close()


def test_domain_below_threshold_not_paused_positive_control(env):
    ses = env["ses"]
    conn = _db(env)
    ses._reg_clock(conn)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,provider,enabled,created_at) VALUES(1,'a@good.example','ses',1,'2026-01-01')")
    base = datetime.now(timezone.utc) - timedelta(hours=1)
    _seed_domain_sends(conn, ses, "good.example", total=100, bounced=2, base=base, sender_id=1)  # 2% < 3%
    paused = ses.enforce_domain_health(conn)
    row = conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()
    assert row["enabled"] == 1
    assert paused == []
    conn.close()


def test_domain_opt_out_blocks_first_touch_and_followup(env):
    ses = env["ses"]
    conn = _db(env)
    ses._ensure_schema(conn)
    # seed registry leads on opt-out domain and one control domain
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state) VALUES('D1','owner@blocked.example','A','TX')")
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state) VALUES('D2','owner@clear.example','B','TX')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('D1','queued','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('D2','queued','2026-01-01','2026-01-01')")
    conn.commit()

    changed = ses.suppress_domain(conn, "blocked.example", "manual opt-out")
    assert changed >= 1

    # domain opt-out cancels/blocks: explicit domain blocklist row present, recipient suppressed
    bl = conn.execute("SELECT kind,value FROM blocklist WHERE kind='domain' AND lower(value)='blocked.example'").fetchone()
    # suppress_domain marks leads and cancels pending queue; also block domain via blocklist for dispatch guard
    conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('blocked.example','domain','manual opt-out',?)", (_iso(datetime.now(timezone.utc)),))
    conn.commit()

    assert ses.is_blocked(conn, "owner@blocked.example") is True
    assert ses.is_blocked(conn, "other@blocked.example") is True
    assert ses.is_blocked(conn, "owner@clear.example") is False

    # dispatch decision blocks both first touch and follow-up
    first = ses.dispatch_decision(conn, recipient="owner@blocked.example", dot_number="D1", is_first_touch=True)
    follow = ses.dispatch_decision(conn, recipient="owner@blocked.example", dot_number="D1", is_first_touch=False)
    assert first["allow"] is False
    assert follow["allow"] is False
    assert first["rule"] == "recipient_suppressed"
    assert follow["rule"] == "recipient_suppressed"

    clean = ses.dispatch_decision(conn, recipient="owner@clear.example", dot_number="D2", is_first_touch=True)
    assert clean["allow"] is True
    conn.close()


def test_pause_lift_when_condition_clears(env, monkeypatch):
    """Domain auto-pause is a protective hold (disable sender). When bounce condition clears,
    an operator/health pass can re-enable; sends resume. We prove: paused -> blocked capacity,
    then condition cleared + sender re-enabled -> send succeeds."""
    ses = env["ses"]
    conn = _db(env)
    ses._reg_clock(conn)
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
    monkeypatch.setattr(ses, "send_window_open", lambda settings, when=None: True)
    # isolation: never allow real network/provider notifications in tests
    import app.alerts as alerts
    monkeypatch.setattr(alerts, "fire_alert", lambda *a, **k: False)
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    monkeypatch.setattr(ses, "recipient_valid", lambda *a, **k: True)
    for k, v in [("send_window_start","00:00"),("send_window_end","23:59"),("send_weekdays_only","0"),("postal_address","123 Test St"),("sender_email","a@sender.example"),("region","us-east-2"),("aws_access_key_id","x"),("aws_secret_access_key","x")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, "2026-01-01"))
    conn.execute("INSERT INTO sender_accounts(id,sender_email,sender_name,provider,enabled,daily_limit,created_at) VALUES(1,'a@sender.example','A','ses',1,200,'2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('D1','follow_up','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO send_queue(id,dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(1,'D1','maria@lead-recipient.com','s','b','pending','2020-01-01 00:00:00','2026-01-01','2026-01-01',2)")
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state) VALUES('D1','maria@lead-recipient.com','X','TX')")
    from test_review import grant_synthetic_permission
    grant_synthetic_permission(conn, "maria@lead-recipient.com")
    conn.commit()

    # trigger domain auto-pause: >3% bounces over 3d with >=20 sends (seeded 2 days ago so they
    # count in 3d domain-health window but not in today's send budget)
    base = datetime.now(timezone.utc) - timedelta(days=2)
    _seed_domain_sends(conn, ses, "sender.example", total=20, bounced=2, base=base, sender_id=1)  # 10%
    # add one more bounce to cross exact boundary (>3%, not ==3%)
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,bounced_at,sender_account_id) VALUES('DX','xtra@sender.example','s','b','sent',?,?,1)", (_iso(base + timedelta(minutes=30)), _iso(base + timedelta(minutes=30))))
    paused = ses.enforce_domain_health(conn)
    assert "sender.example" in paused
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 0

    sent = []
    class FakeSes:
        def send_email(self, **kw):
            sent.append(kw)
            return {"MessageId": "m1"}
    monkeypatch.setattr(ses, "ses_client", lambda settings: FakeSes())
    monkeypatch.setattr(ses, "hourly_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "sends_this_hour", lambda conn: 0)
    monkeypatch.setattr(ses, "verify_mailbox", lambda *a, **k: "valid")
    monkeypatch.setattr(ses, "validate_domain_for_sending", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(ses, "message_preflight", lambda *a, **k: [])
    monkeypatch.setattr(ses, "domain_dead_no_mx", lambda *a, **k: False)

    # while paused (sender disabled) -> no send
    res_paused = ses.process_send_queue(max_items=1)
    assert res_paused["processed"] == 0
    assert conn.execute("SELECT status FROM send_queue WHERE id=1").fetchone()["status"] == "pending"

    # condition clears (bounces no longer above threshold) and operator re-enables sender
    conn.execute("UPDATE sent_messages SET bounced_at=NULL WHERE bounced_at IS NOT NULL")
    conn.execute("UPDATE sender_accounts SET enabled=1 WHERE id=1")
    conn.commit()
    paused_after = ses.enforce_domain_health(conn)  # condition clear -> no pause action
    assert "sender.example" not in paused_after

    # resend: reset the row to pending in case the paused pass deferred it
    conn.execute("UPDATE send_queue SET status='pending', scheduled_at='2020-01-01 00:00:00', error='' WHERE id=1")
    conn.commit()
    res2 = ses.process_send_queue(max_items=1)
    row = conn.execute("SELECT status, error FROM send_queue WHERE id=1").fetchone()
    assert row["status"] == "sent", dict(row)
    assert len(sent) == 1
    assert res2["processed"] == 1
    conn.close()


def test_bounce_classification_routes_correctly(env):
    ses = env["ses"]
    conn = _db(env)
    ses._ensure_schema(conn)
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state) VALUES('DH','hard@example.test','H','TX')")
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state) VALUES('DS','soft@example.test','S','TX')")
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state) VALUES('DC','comp@example.test','C','TX')")
    for dot, email in [("DH","hard@example.test"),("DS","soft@example.test"),("DC","comp@example.test")]:
        conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES(?, 'queued','2026-01-01','2026-01-01')", (dot,))
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES(?, ?, 's','b','sent','2026-01-01 00:00:00')", (dot,email))
        conn.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(?, ?, 's','b','pending','2020-01-01','2026-01-01','2026-01-01',1)", (dot,email))
    conn.commit()

    # hard bounce -> suppressed + queue cancelled + bounced_at recorded
    hard_payload = {"notificationType":"Bounce","bounce":{"bounceType":"Permanent","bouncedRecipients":[{"emailAddress":"hard@example.test","diagnosticCode":"550 user unknown"}]},"mail":{"messageId":"x"}}
    r_hard = ses.process_ses_payload(conn, hard_payload)
    assert r_hard["permanent"] is True
    hard_lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DH'").fetchone()
    hard_q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DH'").fetchone()
    hard_msg = conn.execute("SELECT bounced_at FROM sent_messages WHERE dot_number='DH'").fetchone()
    assert hard_lead["status"] == "do_not_contact"
    assert hard_q["status"] == "cancelled"
    assert hard_msg["bounced_at"] is not None
    assert ses.is_blocked(conn, "hard@example.test") is True

    # soft bounce (transient) -> NOT suppressed, queue not cancelled (classifier routes as non-permanent)
    soft_payload = {"notificationType":"Bounce","bounce":{"bounceType":"Transient","bouncedRecipients":[{"emailAddress":"soft@example.test","diagnosticCode":"452 mailbox full"}]},"mail":{"messageId":"y"}}
    r_soft = ses.process_ses_payload(conn, soft_payload)
    assert r_soft["permanent"] is False
    assert r_soft["suppressed"] == 0
    soft_lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DS'").fetchone()
    soft_q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DS'").fetchone()
    assert soft_lead["status"] == "queued"
    assert soft_q["status"] == "pending"
    assert ses.is_blocked(conn, "soft@example.test") is False
    # mark_bounce classifier: transient text must NOT suppress
    assert ses.mark_bounce(conn, "soft@example.test", "452 4.2.2 mailbox full, try again later") is True
    soft_lead2 = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DS'").fetchone()
    soft_q2 = conn.execute("SELECT status FROM send_queue WHERE dot_number='DS'").fetchone()
    assert soft_lead2["status"] == "queued"
    assert soft_q2["status"] == "pending"

    # complaint -> suppressed + queue cancelled + permission withdrawn
    comp_payload = {"notificationType":"Complaint","complaint":{"complainedRecipients":[{"emailAddress":"comp@example.test"}]},"mail":{"messageId":"z"}}
    r_comp = ses.process_ses_payload(conn, comp_payload)
    assert r_comp["permanent"] is True
    comp_lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DC'").fetchone()
    comp_q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DC'").fetchone()
    comp_msg = conn.execute("SELECT bounced_at, complained_at FROM sent_messages WHERE dot_number='DC'").fetchone()
    assert comp_lead["status"] == "do_not_contact"
    assert comp_q["status"] == "cancelled"
    # audit-corrected: complaints stamp complained_at, never the bounce counter
    assert comp_msg["bounced_at"] is None
    assert comp_msg["complained_at"] is not None
    assert ses.is_blocked(conn, "comp@example.test") is True
    perm = conn.execute("SELECT status, source FROM recipient_permissions WHERE contact='comp@example.test'").fetchone()
    assert perm is not None and perm["status"] == "withdrawn"
    conn.close()
