"""Outbox visibility: workspace-scoped queue introspection with membership enforcement."""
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
    seed.execute("""CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT DEFAULT '', sender_email TEXT NOT NULL,
        sender_name TEXT DEFAULT '', smtp_username TEXT DEFAULT '', app_password TEXT DEFAULT '',
        reply_to TEXT DEFAULT '', daily_limit INTEGER DEFAULT 40, enabled INTEGER DEFAULT 1,
        workspace_id INTEGER, warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '',
        created_at TEXT)""")
    seed.execute("""CREATE TABLE IF NOT EXISTS send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER, recipient TEXT, subject TEXT, body TEXT, status TEXT, scheduled_at TEXT,
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT,
        logical_id TEXT, sender_account_id INTEGER, campaign_id INTEGER)""")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def _qrow(conn, dot, campaign_id, recipient, status="pending", updated="2001-01-01T00:00:00Z"):
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,campaign_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (dot, recipient, "subject-" + dot, "body", status, "2001-01-01T00:00:00Z", "2001-01-01T00:00:00Z", updated, 1, campaign_id))


def _ws_ids(conn):
    tp = conn.execute("SELECT id FROM workspaces WHERE slug='truck-provider'").fetchone()["id"]
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    return tp, cy


def test_outbox_scoped_per_workspace_and_legacy_visible_only_at_home(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    tp, cy = _ws_ids(conn)
    # make stan owner of cyber too
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner','2026-01-01')", (cy,))
    # campaign 5 -> cyber, campaign 6 -> truck-provider
    conn.execute("INSERT INTO campaigns(id,name) VALUES(5,'cyber camp')")
    conn.execute("INSERT INTO campaigns(id,name) VALUES(6,'tp camp')")
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(5,?,'active','2026-01-01','2026-01-01')", (cy,))
    conn.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(6,?,'active','2026-01-01','2026-01-01')", (tp,))
    conn.commit()
    _qrow(conn, "c1", 5, "cyber-lead@example.com")
    _qrow(conn, "t1", 6, "tp-lead@example.com")
    _qrow(conn, "l1", None, "legacy-lead@example.com")
    conn.commit()
    conn.close()

    r = client.get(f"/api/outbox?workspace={cy}")
    assert r.status_code == 200, r.text[:200]
    recips = [u["recipient"] for u in r.json()["upcoming"]]
    assert "cyber-lead@example.com" in recips
    assert "tp-lead@example.com" not in recips, "cross-workspace leakage"
    assert "legacy-lead@example.com" not in recips, "legacy funnel must not leak into other workspaces"

    r = client.get(f"/api/outbox?workspace={tp}")
    recips = [u["recipient"] for u in r.json()["upcoming"]]
    assert "tp-lead@example.com" in recips
    assert "legacy-lead@example.com" in recips, "legacy rows belong to the legacy home workspace"
    assert "cyber-lead@example.com" not in recips


def test_outbox_counts_and_sent_today(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    tp, cy = _ws_ids(conn)
    _qrow(conn, "s1", None, "sent-one@example.com", status="sent", updated="2999-01-01T00:00:00Z")
    conn.commit()
    conn.close()
    r = client.get(f"/api/outbox?workspace={tp}")
    assert r.status_code == 200
    body = r.json()
    assert body["counts"].get("sent") == 1
    # the sent row is dated far outside today — sent_today is computed on the real clock,
    # so it must be zero here; correctness of the boundary itself is covered by clock tests.
    assert body["sent_today"] == 0


def test_outbox_requires_membership(env):
    client, out = env
    # workspace id 999 does not exist — stan has no membership there
    r = client.get("/api/outbox?workspace=999")
    assert r.status_code == 403, r.text[:200]
