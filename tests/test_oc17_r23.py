import json
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import cyber2027 as c27

UTC = timezone.utc


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")
    from app.main import app
    with TestClient(app):
        pass
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="owner@example.test")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'owner@example.test', 'owner', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(3, 'Other', 'other', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(3, 'other@example.test', 'viewer', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    return TestClient(app), str(out)


def _registry(tmp_path, monkeypatch, rows):
    reg_path = str(tmp_path / "fmcsa.db")
    reg = sqlite3.connect(reg_path)
    reg.execute(
        "CREATE TABLE leads (dot_number TEXT, legal_name TEXT, email_address TEXT, truck_units INTEGER,"
        " power_units INTEGER, usdot_status TEXT, carrier_operation TEXT, authority_status TEXT,"
        " authority_type TEXT, cargo_types TEXT, mcs150_date TEXT, phy_state TEXT, phy_country TEXT, classdef TEXT)"
    )
    for r in rows:
        reg.execute("INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", r)
    reg.commit()
    reg.close()
    monkeypatch.setenv("FMCSA_DB_PATH", reg_path)


# --- 1) sequence save path: ordering/delay persistence (data layer via real API route) ---

def test_sequence_save_persists_step_order_and_delay(env):
    client, db = env
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(900,'t1','s1','b1','email','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(901,'t2','s2','b2','email','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(902,'t3','s3','b3','email','2026-01-01','2026-01-01')")
    conn.commit()
    conn.close()

    payload = {
        "name": "r23 proof seq",
        "description": "d",
        "active": 1,
        "steps": [
            {"delay_days": 0, "channel": "email", "template_id": 900},
            {"delay_days": 5, "channel": "email", "template_id": 901},
            {"delay_days": 14, "channel": "email", "template_id": 902},
        ],
    }
    r = client.post("/api/sequences", json=payload)
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["ok"] is True
    seq_id = body["id"]

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT step_order, delay_days, channel, template_id FROM sequence_steps WHERE sequence_id=? ORDER BY step_order",
        (seq_id,),
    ).fetchall()
    conn.close()
    got = [(r["step_order"], r["delay_days"], r["channel"], r["template_id"]) for r in rows]
    assert got == [(1, 0, "email", 900), (2, 5, "email", 901), (3, 14, "email", 902)]


def test_sequence_resave_replaces_steps_and_preserves_new_order(env):
    """Re-saving a sequence must delete old steps and persist the new ordering/delays (no stale rows)."""
    client, db = env
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(910,'t1','s1','b1','email','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(911,'t2','s2','b2','email','2026-01-01','2026-01-01')")
    conn.commit(); conn.close()

    r1 = client.post("/api/sequences", json={"name": "s", "steps": [
        {"delay_days": 0, "channel": "email", "template_id": 910},
        {"delay_days": 2, "channel": "email", "template_id": 911},
    ]})
    seq_id = r1.json()["id"]
    r2 = client.post("/api/sequences", json={"id": seq_id, "name": "s2", "steps": [
        {"delay_days": 7, "channel": "email", "template_id": 911},
    ]})
    assert r2.status_code == 200 and r2.json()["id"] == seq_id

    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT step_order, delay_days, template_id FROM sequence_steps WHERE sequence_id=? ORDER BY step_order", (seq_id,)).fetchall()
    conn.close()
    assert [(r[0], r[1], r[2]) for r in rows] == [(1, 7, 911)]


# --- 2) first_touch_share edge values: clamp behavior ---

def test_first_touch_share_edge_values_and_clamp(env):
    _, db = env
    import app.ses as ses
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row

    def set_share(val):
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share',?,?)", (str(val), "2026-01-01"))
        conn.commit()

    # exact edges
    set_share("0.0")
    assert ses.first_touch_share(conn) == 0.0
    set_share("0")
    assert ses.first_touch_share(conn) == 0.0
    set_share("1.0")
    assert ses.first_touch_share(conn) == 1.0
    set_share("1")
    assert ses.first_touch_share(conn) == 1.0

    # out of range clamps
    set_share("-0.5")
    assert ses.first_touch_share(conn) == 0.0
    set_share("-999")
    assert ses.first_touch_share(conn) == 0.0
    set_share("1.5")
    assert ses.first_touch_share(conn) == 1.0
    set_share("99")
    assert ses.first_touch_share(conn) == 1.0

    # malformed / empty fall back to default 0.5
    set_share("not-a-number")
    assert ses.first_touch_share(conn) == 0.5
    set_share("")
    assert ses.first_touch_share(conn) == 0.5
    conn.execute("DELETE FROM settings WHERE key='first_touch_share'")
    conn.commit()
    assert ses.first_touch_share(conn) == 0.5
    conn.close()


# --- 3) enrollment-liveness invariant: status flipped mid-queue (extension beyond deleted case) ---

def _build_send_env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach2.db"
    fdb = tmp_path / "fmcsa2.db"
    import app.outreach as outreach
    import app.ses as ses
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb, raising=False)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)
    fc = sqlite3.connect(str(fdb))
    fc.execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT, company_officer TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, authority_grant_date TEXT)")
    fc.commit(); fc.close()
    outreach.init_outreach_db()
    c = ses.connect(); ses._ensure_schema(c); c.commit(); c.close()
    return {"odb": odb, "fdb": fdb, "ses": ses}


def _pin_permissive_sending(db):
    now = "2026-01-01T00:00:00Z"
    for k, v in [("sending_paused", "0"), ("send_window_start", "00:00"), ("send_window_end", "23:59"), ("send_weekdays_only", "0"),
                 ("daily_limit", "2000"), ("provider", "ses"), ("postal_address", "123 Main St"), ("sender_name", "T"), ("sender_email", "t@example.test")]:
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, now))
    db.commit()


def _mk_workspace_campaign_sender(db):
    import app.workspaces as ws
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="o@example.test")
    wsid = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (wsid,))
    db.execute("INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled) VALUES('t','t@example.test','T',2000,1,'2026-01-01',0)")
    sid = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=? WHERE id=?", (wsid, sid))
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'s',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(900,'t','sub','{{unsubscribe_link}} body','email','2026-01-01','2026-01-01')")
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',900)")
    cid = ws.create_campaign(db, wsid, "C", "recruiting", "o@example.test")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()
    return {"ws": ws, "wsid": wsid, "sid": sid, "cid": cid}


def _stub_provider(env, monkeypatch, calls):
    ses = env["ses"]
    def fake_send_email(client, settings, recipient, subject, body, *a, **kw):
        calls.append({"recipient": recipient})
        return "mid-fake-1"
    monkeypatch.setattr(ses, "send_email", fake_send_email)
    monkeypatch.setattr(ses, "ses_client", lambda settings: object())
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.clock as clock
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 6, 16, 15, 0, 0, tzinfo=timezone.utc))


@pytest.mark.parametrize("flipped_status", ["paused", "cancelled", "closed", "completed"])
def test_enrollment_status_flipped_mid_queue_never_dispatches(tmp_path, monkeypatch, flipped_status):
    """Extension of enrollment-liveness (deleted case already covered): a queued row whose enrollment exists
    but is no longer active must not dispatch."""
    env = _build_send_env(tmp_path, monkeypatch)
    db = sqlite3.connect(str(env["odb"]))
    db.row_factory = sqlite3.Row
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)
    ctx["ws"].enroll_contact(db, ctx["cid"], "D2", "d2@example.test", "o@example.test", sequence_id=99)
    db.commit()
    eid = db.execute("SELECT id FROM enrollments WHERE dot_number='D2'").fetchone()["id"]
    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,sender_account_id,campaign_id,enrollment_id)
           VALUES('D2',900,99,1,'d2@example.test','sub','Hello {{unsubscribe_link}}','pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',?,?,?)""",
        (ctx["sid"], ctx["cid"], eid),
    )
    qid = db.execute("SELECT id FROM send_queue WHERE dot_number='D2'").fetchone()["id"]
    db.execute("UPDATE enrollments SET status=?, updated_at='2026-01-02' WHERE id=?", (flipped_status, eid))
    db.commit()

    calls = []
    _stub_provider(env, monkeypatch, calls)
    env["ses"].process_send_queue(5)

    row = db.execute("SELECT status,error FROM send_queue WHERE id=?", (qid,)).fetchone()
    sent = db.execute("SELECT count(*) c FROM sent_messages WHERE dot_number='D2'").fetchone()["c"]
    db.close()
    assert calls == [], f"provider called despite enrollment {flipped_status}"
    assert sent == 0
    assert row["status"] == "cancelled"
    assert "enrollment" in (row["error"] or "").lower()


# --- 4) cyber2027 content endpoint: cross-workspace / non-member denial (beyond existing viewer-denied import) ---

def test_cyber2027_content_denies_authenticated_non_member(env, monkeypatch):
    """A logged-in user with no membership in the cyber workspace must not read content."""
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "other@example.test")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 403


def test_cyber2027_content_denies_unauthenticated(env, monkeypatch):
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 401


def test_cyber2027_content_allows_cyber_viewer(env, monkeypatch):
    """Positive control: a viewer who IS a member of the cyber workspace can read content."""
    client, db = env
    conn = sqlite3.connect(db)
    conn.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2,'viewer@cyber.test','viewer','2026-12-27T00:00:00')")
    conn.commit(); conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "viewer@cyber.test")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 200
    assert r.json()["records"] == []

