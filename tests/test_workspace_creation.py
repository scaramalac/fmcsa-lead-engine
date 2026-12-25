"""Workspace provisioning: validation, slug rules, born-disabled invariant, ownership."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    sqlite3.connect(str(fdb)).execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY)").connection.close()
    import app.workspace_api as wapi
    import app.workspaces as ws
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute("CREATE TABLE IF NOT EXISTS sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, workspace_id INTEGER)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def test_create_workspace_born_disabled(env):
    client, out = env
    r = client.post("/api/workspaces", json={"name": "Apex Logistics Media"})
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["status"] == "disabled"  # structural invariant — never born active
    assert body["configured"] is False
    assert body["slug"] == "apex-logistics-media"
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    m = conn.execute("SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_email='stan@truckprovider.com'", (body["workspace_id"],)).fetchone()
    assert m["role"] == "owner"
    conn.close()


def test_slug_validation(env):
    client, _ = env
    assert client.post("/api/workspaces", json={"name": "X"}).status_code == 400  # too short
    assert client.post("/api/workspaces", json={"name": "ok name", "slug": "1bad"}).status_code == 400  # must start with letter
    assert client.post("/api/workspaces", json={"name": "ok name", "slug": "CAPS"}).status_code == 200  # lowercased by normalization


def test_slug_uniqueness_and_reserved(env):
    client, _ = env
    assert client.post("/api/workspaces", json={"name": "Copycat", "slug": "cybersecurity"}).status_code == 409
    assert client.post("/api/workspaces", json={"name": "First", "slug": "unique-one"}).status_code == 200
    assert client.post("/api/workspaces", json={"name": "Second", "slug": "unique-one"}).status_code == 409


def test_audit_logged(env):
    client, out = env
    client.post("/api/workspaces", json={"name": "Audit Trail Biz"})
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM workspace_audit_log WHERE action='workspace.create'").fetchall()
    assert len(rows) == 1
    conn.close()
