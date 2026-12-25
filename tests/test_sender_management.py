"""Sender management: owner-only onboarding, workspace isolation, secret safety, audit trail."""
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
    seed.execute("""CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT DEFAULT '', sender_email TEXT NOT NULL,
        sender_name TEXT DEFAULT '', smtp_username TEXT DEFAULT '', app_password TEXT DEFAULT '',
        reply_to TEXT DEFAULT '', daily_limit INTEGER DEFAULT 40, enabled INTEGER DEFAULT 1,
        workspace_id INTEGER, created_at TEXT)""")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def _cyber_ws(conn):
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.commit()
    return wsid


def test_add_sender_created_disabled_and_secret_safe(env):
    client, out = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/senders", json={
        "sender_email": "ops@cybersec.example.com", "sender_name": "Cyber Ops",
        "app_password": "secret-app-pw", "daily_limit": 50})
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["enabled"] is False  # never born-enabled — DNS/warmup first
    # inventory must never leak the password
    r2 = client.get(f"/api/workspaces/{wsid}/senders")
    senders = r2.json()["senders"]
    assert len(senders) == 1
    assert senders[0]["sender_email"] == "ops@cybersec.example.com"
    assert "app_password" not in senders[0]
    assert "secret-app-pw" not in r2.text


def test_toggle_enable_disable(env):
    client, out = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "a@cyber.example.com", "app_password": "pw"})
    sid = r.json()["sender_id"]
    r2 = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r2.json()["enabled"] is True
    r3 = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r3.json()["enabled"] is False


def test_workspace_isolation_toggle(env):
    client, out = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    truck = conn.execute("SELECT id FROM workspaces WHERE slug='truck-provider'").fetchone()["id"]
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id, created_at) VALUES('t@truck.com', ?, '2026-01-01')", (truck,))
    tid = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='t@truck.com'").fetchone()["id"]
    conn.commit()
    conn.close()
    # cybersec owner must NOT be able to toggle truck provider's sender through the cyber workspace
    r = client.post(f"/api/workspaces/{wsid}/senders/{tid}/toggle")
    assert r.status_code == 404


def test_duplicate_rejected(env):
    client, out = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    payload = {"sender_email": "a@cyber.example.com", "app_password": "pw"}
    assert client.post(f"/api/workspaces/{wsid}/senders", json=payload).status_code == 200
    assert client.post(f"/api/workspaces/{wsid}/senders", json=payload).status_code == 409


def test_validation(env):
    client, out = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    assert client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "not-an-email", "app_password": "pw"}).status_code == 400
    assert client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "a@b.com"}).status_code == 400  # no password


def test_audit_logged(env):
    client, out = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "a@cyber.example.com", "app_password": "pw"})
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM workspace_audit_log WHERE action='sender.add'").fetchall()
    assert len(rows) == 1
    assert "pw" not in rows[0]["detail"]  # secret never in audit detail
    conn.close()
