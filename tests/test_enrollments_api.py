"""Enrollments viewer: who is in the campaign, membership-enforced, registry-enriched."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    reg = sqlite3.connect(str(fdb))
    reg.execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, power_units INTEGER, email_address TEXT)")
    reg.execute("INSERT INTO leads VALUES('111','MEGA FLEET INC',34955,'ops@mega.example.com')")
    reg.commit()
    reg.close()
    import app.workspace_api as wapi
    import app.workspaces as ws
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute("""CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT NOT NULL, workspace_id INTEGER,
        warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '')""")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def _setup(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner','2026-01-01')", (cy,))
    conn.execute("INSERT INTO campaigns(id,name) VALUES(5,'cyber camp')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(5,?,'active','2026-01-01','2026-01-01')", (cy,))
    conn.execute("INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,enrolled_at,updated_at) VALUES(5,?,'111','ops@mega.example.com','active',0,'2026-01-01','2026-01-01')", (cy,))
    conn.execute("INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,enrolled_at,updated_at) VALUES(5,?,'222','x@y.example.com','completed',2,'2026-01-02','2026-01-02')", (cy,))
    conn.commit()
    conn.close()
    return client


def test_enrollments_visible_with_registry_identity(env):
    client = _setup(env)
    r = client.get("/api/campaigns/5/enrollments")
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["counts"].get("active") == 1 and body["counts"].get("completed") == 1
    rows = body["enrollments"]
    assert len(rows) == 2
    mega = [x for x in rows if x["dot_number"] == "111"][0]
    assert mega.get("legal_name") == "MEGA FLEET INC" and mega.get("power_units") == 34955, \
        "registry identity enrichment must surface company name + fleet size"


def test_enrollments_membership_enforced(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    # campaign exists but stan is NOT a member of cyber here
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT INTO campaigns(id,name) VALUES(5,'cyber camp')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(5,?,'active','2026-01-01','2026-01-01')", (cy,))
    conn.commit()
    conn.close()
    r = client.get("/api/campaigns/5/enrollments")
    assert r.status_code == 403, r.text[:150]


def test_enrollments_unknown_campaign_404(env):
    client = _setup(env)
    r = client.get("/api/campaigns/999/enrollments")
    assert r.status_code == 404

def _enrollment_with_queue(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner','2026-01-01')", (cy,))
    conn.execute("INSERT INTO campaigns(id,name) VALUES(5,'cyber camp')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(5,?,'active','2026-01-01','2026-01-01')", (cy,))
    conn.execute("INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,enrolled_at,updated_at) VALUES(5,?,'111','ops@mega.example.com','active',0,'2026-01-01','2026-01-01')", (cy,))
    conn.execute("""CREATE TABLE IF NOT EXISTS send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, recipient TEXT, subject TEXT, body TEXT,
        status TEXT, scheduled_at TEXT, attempts INTEGER DEFAULT 0, error TEXT DEFAULT '',
        created_at TEXT, updated_at TEXT, logical_id TEXT, sender_account_id INTEGER, campaign_id INTEGER, step_order INTEGER, enrollment_id INTEGER)""")
    conn.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id) VALUES('111','ops@mega.example.com','s','b','pending','2001-01-01','2026-01-01','2026-01-01',5)")
    conn.commit()
    enr_id = conn.execute("SELECT id FROM enrollments WHERE dot_number='111'").fetchone()["id"]
    conn.close()
    return client, out, enr_id


def test_close_enrollment_cancels_staged_sends(env):
    """a closed enrollment must not keep sending what is already staged — the queue rows
    cancel atomically with the close."""
    client, out, enr_id = _enrollment_with_queue(env)
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "closed"})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["queue_cancelled"] == 1
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    enr = conn.execute("SELECT status, close_reason FROM enrollments WHERE id=?", (enr_id,)).fetchone()
    assert enr["status"] == "closed" and enr["close_reason"] == "operator_removed"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='111'").fetchone()
    assert q["status"] == "cancelled"
    conn.close()


def test_pause_resume_cycle(env):
    client, out, enr_id = _enrollment_with_queue(env)
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "paused"})
    assert r.status_code == 200 and r.json()["status"] == "paused"
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "active"})
    assert r.status_code == 200 and r.json()["status"] == "active"
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT status FROM enrollments WHERE id=?", (enr_id,)).fetchone()["status"] == "active"
    conn.close()


def test_enrollment_status_membership_enforced(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT INTO campaigns(id,name) VALUES(5,'cyber camp')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(5,?,'active','2026-01-01','2026-01-01')", (cy,))
    conn.execute("INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,enrolled_at,updated_at) VALUES(5,?,'111','ops@mega.example.com','active',0,'2026-01-01','2026-01-01')", (cy,))
    conn.commit()
    enr_id = conn.execute("SELECT id FROM enrollments WHERE dot_number='111'").fetchone()["id"]
    conn.close()
    # stan is NOT a member of cyber in this fixture — must refuse
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "closed"})
    assert r.status_code == 403, r.text[:150]
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT status FROM enrollments WHERE id=?", (enr_id,)).fetchone()["status"] == "active", "refused mutation must not apply"
    conn.close()



def _scoped_fixture(env):
    """two enrollments in the same campaign for the same dot but different contacts,
    plus a sequence with two steps — exercises enrollment-scoped cancellation and rewind."""
    client, out, enr_id = _enrollment_with_queue(env)
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,sequence_id,enrolled_at,updated_at) VALUES(5,?,'111','other@contact.example.com','active',1,9,'2026-01-01','2026-01-01')", (cy,))
    conn.execute("UPDATE enrollments SET sequence_id=9, step=1 WHERE id=?", (enr_id,))
    conn.execute("""CREATE TABLE IF NOT EXISTS sequence_steps(
        id INTEGER PRIMARY KEY AUTOINCREMENT, sequence_id INTEGER, step_order INTEGER, delay_days INTEGER DEFAULT 1)""")
    conn.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days) VALUES(9,1,1),(9,2,2)")
    # enrollment 1's staged step-1 row (stamped) + enrollment 2's row (stamped to the other enrollment)
    other_id = conn.execute("SELECT id FROM enrollments WHERE contact_email='other@contact.example.com'").fetchone()["id"]
    conn.execute("UPDATE send_queue SET enrollment_id=?, step_order=1 WHERE dot_number='111' AND recipient='ops@mega.example.com'", (enr_id,))
    conn.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,campaign_id,step_order,enrollment_id) VALUES('111','other@contact.example.com','s','b','pending','2001-01-01','2026-01-01','2026-01-01',5,1,?)", (other_id,))
    conn.commit()
    conn.close()
    return client, out, enr_id, other_id


def test_pause_cancels_only_the_target_enrollments_rows(env):
    """OC-5 finding 2: cancellation is enrollment-scoped — a second contact's row in the
    same campaign for the same dot must survive."""
    client, out, enr_id, other_id = _scoped_fixture(env)
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["queue_cancelled"] == 1
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    mine = conn.execute("SELECT status FROM send_queue WHERE enrollment_id=?", (enr_id,)).fetchone()
    other = conn.execute("SELECT status FROM send_queue WHERE enrollment_id=?", (other_id,)).fetchone()
    assert mine["status"] == "cancelled"
    assert other["status"] == "pending", "the other contact's row must not be cancelled"
    conn.close()


def test_resume_rewinds_the_cancelled_step(env):
    """OC-5 finding 3: resume re-stages the cancelled step instead of silently skipping it —
    step counter rewinds past the cancelled step, exactly once."""
    client, out, enr_id, _ = _scoped_fixture(env)
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "paused"})
    assert r.status_code == 200
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "active"})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["steps_rewound"] == 1
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    enr = conn.execute("SELECT step FROM enrollments WHERE id=?", (enr_id,)).fetchone()
    # step-1 row cancelled while enrollment.step was 1 — rewound to 0 so step 1 re-stages
    assert enr["step"] == 0, f"step must rewind below the cancelled step, got {enr['step']}"
    conn.close()
    # second resume must not rewind again — rows are consumed
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "paused"})
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    conn.execute("UPDATE enrollments SET step=1 WHERE id=?", (enr_id,))
    conn.commit()
    conn.close()
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "active"})
    assert r.json()["steps_rewound"] == 0


def test_legacy_unstamped_rows_still_cancel_by_dot_campaign(env):
    """backward compatibility: rows predating the enrollment_id column (NULL) cancel via the
    legacy dot+campaign fallback."""
    client, out, enr_id = _enrollment_with_queue(env)
    r = client.post(f"/api/enrollments/{enr_id}/status", json={"status": "closed"})
    assert r.status_code == 200
    assert r.json()["queue_cancelled"] == 1
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    q = conn.execute("SELECT status, enrollment_id FROM send_queue WHERE dot_number='111'").fetchone()
    assert q["status"] == "cancelled" and q["enrollment_id"] is None
    conn.close()
