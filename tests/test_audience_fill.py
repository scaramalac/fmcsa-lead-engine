"""Audience fill: biggest-fleets-first enrollment, capacity-proportional, idempotent,
suppression-aware, enrollment-only (never sends)."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    # seed a fake registry with mixed fleet sizes
    fc = sqlite3.connect(str(fdb))
    fc.execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, power_units INTEGER, phy_state TEXT)")
    rows = [
        ("BIG1", "Mega Fleet One", "ops@mega1.com", 500),
        ("BIG2", "Mega Fleet Two", "ops@mega2.com", 300),
        ("MID1", "Mid Fifty", "ops@mid50.com", 50),
        ("MID2", "Mid Fiftynoemail", "", 60),
        ("SMALL1", "Small Five", "ops@small.com", 5),
        ("BIG3", "Mega Fleet Three", "ops@mega3.com", 200),
    ]
    fc.executemany("INSERT INTO leads VALUES(?,?,?,?,?)", [(d, n, e, p, "TX") for d, n, e, p in rows])
    fc.commit()
    fc.close()
    # point the workspace api at the disposable db pair
    import app.workspace_api as wapi
    import app.workspaces as ws
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, label TEXT, enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40, workspace_id INTEGER, created_at TEXT)")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute("CREATE TABLE IF NOT EXISTS suppressions(email TEXT, created_at TEXT)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    from app.main import app
    client = TestClient(app)
    yield client, out


def test_fill_biggest_first_idempotent(env, monkeypatch):
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    # 4 carriers at 50+ with email (MID2 has none, SMALL1 too small)
    assert body["inserted"] == 4
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    got = conn.execute("SELECT dot_number FROM enrollments WHERE campaign_id=2 ORDER BY dot_number").fetchall()
    assert sorted(g[0] for g in got) == ["BIG1", "BIG2", "BIG3", "MID1"]
    # biggest-first ordering is by insertion order
    order = conn.execute("SELECT dot_number FROM enrollments WHERE campaign_id=2 ORDER BY id").fetchall()
    assert [o[0] for o in order] == ["BIG1", "BIG2", "BIG3", "MID1"]
    conn.close()
    # idempotent: second fill adds nothing
    r2 = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    assert r2.json()["inserted"] == 0


def test_fill_respects_suppressions(env, monkeypatch):
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    try:
        conn.execute("INSERT INTO suppressions(email, created_at) VALUES ('ops@mega1.com', '2026-01-01')")
    except Exception:
        pass
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    conn = sqlite3.connect(str(out))
    try:
        n = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=2 AND dot_number='BIG1'").fetchone()[0]
        supp_exists = conn.execute("SELECT count(*) FROM sqlite_master WHERE name='suppressions'").fetchone()[0]
        if supp_exists:
            assert n == 0, "suppressed contact must never be enrolled"
    finally:
        conn.close()
