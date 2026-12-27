"""Workspace-safe tasks: tenant isolation + lifecycle (P23 slice)."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("FMCSA_DB_PATH", str(tmp_path / "nonexistent-fmcsa.db"))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT NOT NULL DEFAULT '', due_date TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', done INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute('''CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT NOT NULL, workspace_id INTEGER,
        warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '')''')
    import app.workspaces as ws
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def _cyber(out):
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
    conn.close()
    return row["id"] if row else None


def test_legacy_workspace1_tasks_still_work(env):
    client, _ = env
    r = client.post("/api/outreach/tasks", json={"note": "call back", "dot_number": "123", "due_date": "2026-12-28"})
    assert r.status_code == 200, r.text[:200]
    tid = r.json()["id"]
    rows = client.get("/api/outreach/tasks").json()["rows"]
    assert any(t["id"] == tid for t in rows)
    # legacy rows default to workspace 1
    conn = sqlite3.connect(env[1])
    ws = conn.execute("SELECT workspace_id FROM tasks WHERE id=?", (tid,)).fetchone()[0]
    conn.close()
    assert ws == 1


def test_cyber_tasks_invisible_to_non_member(env):
    client, out = env
    cy = _cyber(out)
    if not cy:
        pytest.skip("single-workspace bootstrap")
    # stan is NOT a cyber member in this fixture — create must be denied
    r = client.post("/api/outreach/tasks", json={"note": "x", "workspace_id": cy})
    assert r.status_code == 403
    r = client.get(f"/api/outreach/tasks?workspace={cy}")
    assert r.status_code == 403


def test_cyber_member_crud_lifecycle(env):
    client, out = env
    cy = _cyber(out)
    if not cy:
        pytest.skip("single-workspace bootstrap")
    conn = sqlite3.connect(out)
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner','2026-01-01')", (cy,))
    conn.commit()
    conn.close()
    r = client.post("/api/outreach/tasks", json={"note": "cyber follow-up", "workspace_id": cy, "dot_number": "999"})
    assert r.status_code == 200, r.text[:200]
    tid = r.json()["id"]
    # visible in cyber listing, absent from workspace-1 listing
    cyber_rows = client.get(f"/api/outreach/tasks?workspace={cy}").json()["rows"]
    assert any(t["id"] == tid for t in cyber_rows)
    ws1_rows = client.get("/api/outreach/tasks?workspace=1").json()["rows"]
    assert not any(t["id"] == tid for t in ws1_rows)
    # reschedule
    r = client.patch(f"/api/outreach/tasks/{tid}", json={"due_date": "2026-12-30"})
    assert r.status_code == 200
    # done stamps completed_at
    r = client.post(f"/api/outreach/tasks/{tid}/done")
    assert r.status_code == 200
    conn = sqlite3.connect(out)
    row = conn.execute("SELECT done, completed_at, due_date FROM tasks WHERE id=?", (tid,)).fetchone()
    conn.close()
    assert row[0] == 1 and row[1] is not None and row[2] == "2026-12-30"


def test_done_on_foreign_workspace_denied(env):
    """IDOR anchor: a cyber task's done/delete/patch must deny non-members even with the exact id."""
    client, out = env
    cy = _cyber(out)
    if not cy:
        pytest.skip("single-workspace bootstrap")
    conn = sqlite3.connect(out)
    from app.outreach import ensure_tasks_workspace
    ensure_tasks_workspace(conn)
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'other@x.com','owner','2026-01-01')", (cy,))
    conn.execute("INSERT INTO tasks(dot_number,due_date,note,created_at,workspace_id) VALUES('1','2026-01-01','foreign','2026-01-01',?)", (cy,))
    tid = conn.execute("SELECT max(id) FROM tasks").fetchone()[0]
    conn.commit()
    conn.close()
    # stan is not a cyber member — all mutations denied
    assert client.post(f"/api/outreach/tasks/{tid}/done").status_code == 403
    assert client.patch(f"/api/outreach/tasks/{tid}", json={"due_date": "2027-01-01"}).status_code == 403
    assert client.delete(f"/api/outreach/tasks/{tid}").status_code == 403
