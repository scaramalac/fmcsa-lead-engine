"""Workspace readiness checklist: honest gap reporting, workspace isolation."""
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
    seed.execute("CREATE TABLE IF NOT EXISTS sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40, workspace_id INTEGER, warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '')")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute("CREATE TABLE IF NOT EXISTS templates(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, workspace_id INTEGER DEFAULT 1)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.ses as ses_mod
    monkeypatch.setattr(ses_mod, "ses_settings", lambda conn: {})
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def test_unconfigured_workspace_reports_gaps(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.commit()
    conn.close()
    r = client.get(f"/api/workspaces/{wsid}/readiness")
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["ready"] is False
    by_key = {c["key"]: c for c in body["checks"]}
    assert by_key["senders"]["ok"] is False
    assert "assign" in by_key["senders"]["action"]
    assert by_key["templates"]["ok"] is False
    assert by_key["postal"]["ok"] is False  # no workspace postal, no global fallback in test env


def test_configured_workspace_becomes_ready(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id) VALUES('ops@cyber.com', ?)", (wsid,))
    conn.execute("INSERT INTO templates(name, workspace_id) VALUES('intro', ?)", (wsid,))
    conn.execute("INSERT INTO campaigns(id, name) VALUES(9, 'sec camp')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES(9, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("UPDATE workspaces SET postal_address='Cyber LLC, 1 Way, Austin TX' WHERE id=?", (wsid,))
    conn.commit()
    conn.close()
    r = client.get(f"/api/workspaces/{wsid}/readiness")
    body = r.json()
    # cybersecurity is deliberately disabled by design — all checks green but the
    # workspace-level activation gate keeps ready=False, honestly surfacing the last step
    assert body["ready"] is False
    assert body["status"] == "disabled"
    by_key = {c["key"]: c for c in body["checks"]}
    assert all(c["ok"] for c in body["checks"]), body
    assert by_key["postal"]["label"].endswith("workspace-specific")
    assert by_key["senders"]["ok"] is True


def test_workspace_isolation_of_counts(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    ws_cyber = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    ws_truck = conn.execute("SELECT id FROM workspaces WHERE slug='truck-provider'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (ws_cyber,))
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id) VALUES('a@truck.com', ?)", (ws_truck,))
    conn.commit()
    conn.close()
    r = client.get(f"/api/workspaces/{ws_cyber}/readiness")
    by_key = {c["key"]: c for c in r.json()["checks"]}
    assert by_key["senders"]["ok"] is False  # truck provider's sender must not count for cybersecurity

def test_warming_sender_shows_effective_capacity(env):
    """An enabled ramping sender is real but small capacity — the checklist must say so."""
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    from datetime import date
    today = date.today().isoformat()
    conn.execute("INSERT INTO sender_accounts(sender_email, enabled, daily_limit, workspace_id, warmup_enabled, ramp_start, created_at) VALUES ('ops@cyber.example.com', 1, 100, ?, 1, ?, ?)", (wsid, today, today))
    conn.commit()
    conn.close()
    r = client.get(f"/api/workspaces/{wsid}/readiness")
    assert r.status_code == 200, r.text[:200]
    by_key = {c["key"]: c for c in r.json()["checks"]}
    assert by_key["senders"]["ok"] is True
    assert "warming up" in by_key["senders"]["label"]
    assert "8/day effective" in by_key["senders"]["label"]  # day-0 floor, ramping toward 100
    assert "100/day" in by_key["senders"]["label"]

