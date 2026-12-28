"""Endpoint-level tenant hardening: send-path triggers, template/sequence content mutations,
reply-send and AI-draft enforcement. Regression proofs for the ENDPOINT_AUTH_AUDIT class-C cluster."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    # workspace 2 exists with its own recruiter — the cross-tenant actor fixture
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, created_at) VALUES(2, 'cyber', '2026-12-27T00:00:00')")
    seed.execute("INSERT INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'ops@cyber.example.com', 'recruiter', '2026-12-27T00:00:00')")
    seed.execute("INSERT INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'junior@truckprovider.com', 'viewer', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    conn = sqlite3.connect(str(out))
    try:
        conn.execute("ALTER TABLE templates ADD COLUMN workspace_id INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass
    conn.execute("DELETE FROM templates WHERE id IN (101,102)")
    conn.execute("INSERT INTO replies(id, dot_number, sender, subject, body, classification, created_at) VALUES(1, 'DOT1', 'carrier@example.com', 're: capacity', 'interested', '', '2026-12-27T10:00:00')")
    conn.execute("INSERT INTO templates(id, channel, name, subject, body, active, created_at, updated_at, workspace_id) VALUES(101, 'email', 'ws1 tpl', 's', 'b', 1, '2026-12-27', '2026-12-27', 1)")
    conn.execute("INSERT INTO templates(id, channel, name, subject, body, active, created_at, updated_at, workspace_id) VALUES(102, 'email', 'ws2 tpl', 's', 'b', 1, '2026-12-27', '2026-12-27', 2)")
    conn.commit()
    conn.close()
    yield TestClient(app), str(out)


def _as(monkeypatch, email):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: email)


# ---- template mutations ----

def test_template_create_cross_workspace_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "ops@cyber.example.com")  # recruiter in ws2, nothing in ws1
    r = client.post("/api/templates", json={"name": "evil", "body": "x", "workspace_id": 1})
    assert r.status_code == 403, r.text[:200]


def test_template_create_own_workspace_allowed(env, monkeypatch):
    client, db = env
    _as(monkeypatch, "ops@cyber.example.com")
    r = client.post("/api/templates", json={"name": "mine", "body": "x", "workspace_id": 2})
    assert r.status_code == 200, r.text[:300]


def test_template_update_cross_workspace_denied(env, monkeypatch):
    client, db = env
    _as(monkeypatch, "ops@cyber.example.com")
    r = client.post("/api/templates", json={"id": 101, "name": "hijacked", "body": "x"})
    assert r.status_code == 403, r.text[:200]
    conn = sqlite3.connect(db)
    name = conn.execute("SELECT name FROM templates WHERE id=101").fetchone()[0]
    conn.close()
    assert name == "ws1 tpl"


def test_template_update_own_workspace_allowed(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "ops@cyber.example.com")
    r = client.post("/api/templates", json={"id": 102, "name": "renamed", "body": "x"})
    assert r.status_code == 200, r.text[:300]


def test_template_delete_cross_workspace_denied(env, monkeypatch):
    client, db = env
    _as(monkeypatch, "ops@cyber.example.com")
    r = client.delete("/api/templates/101")
    assert r.status_code == 403, r.text[:200]
    conn = sqlite3.connect(db)
    active = conn.execute("SELECT active FROM templates WHERE id=101").fetchone()[0]
    conn.close()
    assert active == 1


def test_template_mutation_unauthenticated_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "")
    r = client.post("/api/templates", json={"name": "x", "body": "x", "workspace_id": 2})
    assert r.status_code == 401, r.text[:200]


def test_template_mutation_viewer_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "junior@truckprovider.com")  # viewer in ws1 — read-only tier
    r = client.post("/api/templates", json={"name": "x", "body": "x", "workspace_id": 1})
    assert r.status_code == 403, r.text[:200]


# ---- sequence mutations: legacy shared assets enforce workspace-1 recruiter ----

def test_sequence_create_by_ws2_recruiter_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "ops@cyber.example.com")  # no ws1 membership
    r = client.post("/api/sequences", json={"name": "evil seq", "steps": []})
    assert r.status_code == 403, r.text[:200]


def test_sequence_create_by_ws1_owner_allowed(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "stan@truckprovider.com")
    r = client.post("/api/sequences", json={"name": "legit seq", "steps": [{"channel": "email", "delay_days": 0}]})
    assert r.status_code == 200, r.text[:300]


def test_sequence_delete_unauthenticated_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "")
    r = client.delete("/api/sequences/1")
    assert r.status_code == 401, r.text[:200]


# ---- reply send path ----

def test_reply_send_unauthenticated_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "")
    r = client.post("/api/ses/reply", json={"reply_id": 1, "body": "hi"})
    assert r.status_code == 401, r.text[:200]


def test_reply_send_cross_workspace_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "ops@cyber.example.com")  # reply mailbox legacy-attributed to ws1
    r = client.post("/api/ses/reply", json={"reply_id": 1, "body": "hi"})
    assert r.status_code == 403, r.text[:200]


def test_reply_send_missing_reply_404(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "stan@truckprovider.com")
    r = client.post("/api/ses/reply", json={"reply_id": 9999, "body": "hi"})
    assert r.status_code in (404, 400, 422), r.text[:200]


# ---- AI draft ----

def test_draft_unauthenticated_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "")
    r = client.post("/api/ses/replies/1/draft", json={})
    assert r.status_code == 401, r.text[:200]


def test_draft_cross_workspace_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "ops@cyber.example.com")
    r = client.post("/api/ses/replies/1/draft", json={})
    assert r.status_code == 403, r.text[:200]


# ---- shared send-path triggers: auth floor ----

def test_send_test_unauthenticated_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "")
    r = client.post("/api/ses/test", json={"recipient": "stan@truckprovider.com"})
    assert r.status_code == 401, r.text[:200]


def test_send_test_viewer_everywhere_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "junior@truckprovider.com")  # viewer only — below recruiter floor
    r = client.post("/api/ses/test", json={"recipient": "stan@truckprovider.com"})
    assert r.status_code == 403, r.text[:200]


def test_send_now_unauthenticated_denied(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "")
    r = client.post("/api/ses/send-now", json={"dot_numbers": ["DOT1"], "template_id": 1, "dry_run": True})
    assert r.status_code == 401, r.text[:200]


def test_send_now_viewer_denied_before_any_send_logic(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, "junior@truckprovider.com")
    r = client.post("/api/ses/send-now", json={"dot_numbers": ["DOT1"], "template_id": 1, "dry_run": True})
    assert r.status_code in (401, 403), r.text[:200]


# ---- require_any_workspace_role unit proofs ----

def test_any_workspace_role_hierarchy():
    import app.workspaces as ws
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE workspace_memberships(workspace_id INTEGER, user_email TEXT, role TEXT, created_at TEXT)")
    conn.execute("INSERT INTO workspace_memberships(workspace_id, user_email, role) VALUES(1, 'a@x.com', 'viewer')")
    conn.execute("INSERT INTO workspace_memberships(workspace_id, user_email, role) VALUES(2, 'a@x.com', 'recruiter')")
    conn.commit()
    assert ws.require_any_workspace_role(conn, "a@x.com", "recruiter") == "recruiter"
    with pytest.raises(PermissionError):
        ws.require_any_workspace_role(conn, "a@x.com", "owner")
    with pytest.raises(PermissionError):
        ws.require_any_workspace_role(conn, "nobody@x.com", "viewer")
    with pytest.raises(PermissionError):
        ws.require_any_workspace_role(conn, "", "viewer")
    conn.close()
