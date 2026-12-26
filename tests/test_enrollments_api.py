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
