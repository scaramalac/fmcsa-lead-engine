"""Opportunity API: membership enforcement, transition validation, tenant isolation."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute('''CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT NOT NULL, workspace_id INTEGER,
        warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '')''')
    import app.workspaces as ws
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    from app.opportunities import ensure_opportunities_schema
    ensure_opportunities_schema(seed)
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    yield TestClient(app), str(out)


def _ws1(env):
    conn = sqlite3.connect(env[1])
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT id FROM workspaces ORDER BY id LIMIT 1").fetchone()
    conn.close()
    return row["id"]


def test_create_and_list_opportunity(env):
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={
        "workspace_id": ws1, "dot_number": "12345", "value_cents": 50000, "notes": "positive reply"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["stage"] == "open" and body["dot_number"] == "12345"
    assert body["owner_email"] == "stan@truckprovider.com"

    r2 = client.get(f"/api/opportunities?workspace={ws1}")
    assert r2.status_code == 200
    assert len(r2.json()["opportunities"]) == 1
    assert r2.json()["summary"]["total_value_cents"] == 50000
    assert r2.json()["stages"] == ["open", "qualified", "proposal", "won", "lost"]


def test_duplicate_open_deal_conflict(env):
    client, _ = env
    ws1 = _ws1(env)
    client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"})
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"})
    assert r.status_code == 409
    assert "already exists" in r.json()["detail"]


def test_transition_forward_and_close(env):
    client, _ = env
    ws1 = _ws1(env)
    oid = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"}).json()["id"]
    r = client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "qualified"})
    assert r.status_code == 200 and r.json()["stage"] == "qualified"
    r = client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "won", "close_reason": "signed contract"})
    assert r.json()["closed_at"] is not None
    assert r.json()["close_reason"] == "signed contract"
    # terminal — no exits
    r = client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "open"})
    assert r.status_code == 400


def test_backward_transition_rejected(env):
    client, _ = env
    ws1 = _ws1(env)
    oid = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"}).json()["id"]
    client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "proposal"})
    r = client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "open"})
    assert r.status_code == 400
    assert "invalid transition" in r.json()["detail"]


def test_unknown_opportunity_404(env):
    client, _ = env
    r = client.post("/api/opportunities/9999/transition", json={"to_stage": "qualified"})
    assert r.status_code == 404


def test_cross_tenant_invisible(env):
    """A deal in workspace A must never appear in workspace B's listing, and a
    non-member must get 403 — regression anchor for the tenant-boundary class."""
    client, out = env
    ws1 = _ws1(env)
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
    conn.close()
    if not cy:
        pytest.skip("single-workspace bootstrap — cross-tenant case not applicable")
    ws2 = cy["id"]
    # stan is not a member of ws2 in this fixture
    client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"})
    r = client.get(f"/api/opportunities?workspace={ws2}")
    assert r.status_code == 403
    # and the ws1 deal never leaks through any listing of ws2 — proven by the 403 itself


def test_non_member_create_denied(env):
    client, out = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
    conn.close()
    if not cy:
        pytest.skip("single-workspace bootstrap")
    r = client.post("/api/opportunities", json={"workspace_id": cy["id"], "dot_number": "12345"})
    assert r.status_code == 403


def test_unauthenticated_rejected(env, monkeypatch):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: None)
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"})
    assert r.status_code == 401
    r = client.get(f"/api/opportunities?workspace={ws1}")
    assert r.status_code == 401


def test_update_value_and_notes(env):
    client, _ = env
    ws1 = _ws1(env)
    oid = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"}).json()["id"]
    r = client.patch(f"/api/opportunities/{oid}", json={"value_cents": 75000, "notes": "updated after call"})
    assert r.status_code == 200
    assert r.json()["value_cents"] == 75000 and r.json()["notes"] == "updated after call"


def test_negative_value_cents_rejected(env):
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "1", "value_cents": -500})
    assert r.status_code == 400


def test_nonnumeric_value_cents_not_500(env):
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "1", "value_cents": "abc"})
    assert r.status_code == 400
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "1", "reply_id": "xyz"})
    assert r.status_code == 400


def test_zero_value_cents_preserved(env):
    """0 is a real value (unknown-but-zero deal), distinct from unset."""
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "1", "value_cents": 0})
    assert r.status_code == 200
    assert r.json()["value_cents"] == 0


def test_db_level_uniqueness_backstop():
    """Even if the pre-check is bypassed (race), the unique partial index rejects
    the second open deal at the database layer."""
    import sqlite3 as s3
    from app.opportunities import ensure_opportunities_schema
    conn = s3.connect(":memory:")
    conn.row_factory = s3.Row
    ensure_opportunities_schema(conn)
    ts = "2026-01-01T00:00:00+00:00"
    conn.execute("INSERT INTO opportunities(workspace_id,dot_number,stage,opened_at,created_at,updated_at) VALUES(1,'5','open',?,?,?)", (ts,ts,ts))
    import pytest as _pt
    with _pt.raises(s3.IntegrityError):
        conn.execute("INSERT INTO opportunities(workspace_id,dot_number,stage,opened_at,created_at,updated_at) VALUES(1,'5','qualified',?,?,?)", (ts,ts,ts))
    # terminal stages don't collide — a lost deal plus a new open one is fine
    conn.execute("INSERT INTO opportunities(workspace_id,dot_number,stage,opened_at,created_at,updated_at) VALUES(1,'7','lost',?,?,?)", (ts,ts,ts))
    conn.execute("INSERT INTO opportunities(workspace_id,dot_number,stage,opened_at,created_at,updated_at) VALUES(1,'7','open',?,?,?)", (ts,ts,ts))


def test_detail_endpoint_includes_history_and_actor(env):
    client, _ = env
    ws1 = _ws1(env)
    oid = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"}).json()["id"]
    client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "qualified"})
    r = client.get(f"/api/opportunities/{oid}")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["dot_number"] == "12345"
    hist = body["history"]
    assert len(hist) == 2
    assert hist[0]["from_stage"] is None and hist[0]["to_stage"] == "open"
    assert hist[1]["from_stage"] == "open" and hist[1]["to_stage"] == "qualified"
    assert hist[1]["actor_email"] == "stan@truckprovider.com"


def test_detail_endpoint_404_for_missing(env):
    client, _ = env
    r = client.get("/api/opportunities/99999")
    assert r.status_code == 404


def test_detail_endpoint_cross_tenant_denied(env):
    client, db = env
    ws1 = _ws1(env)
    oid = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "12345"}).json()["id"]
    # move the deal into a workspace the operator is not a member of
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
    if not cy:
        conn.close()
        pytest.skip("single-workspace bootstrap — cross-tenant case not applicable")
    conn.execute("UPDATE opportunities SET workspace_id=? WHERE id=?", (cy["id"], oid))
    conn.commit()
    conn.close()
    r = client.get(f"/api/opportunities/{oid}")
    assert r.status_code == 403


def test_terminal_deal_immutable_server_side(env):
    """OC-5 adversarial finding: PATCH on won/lost deals must be rejected server-side —
    the UI guard alone can't enforce the terminal-state immutability contract."""
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={
        "workspace_id": ws1, "dot_number": "55501", "value_cents": 10000, "notes": "original"})
    assert r.status_code == 200
    opp_id = r.json()["id"]
    for st in ("qualified", "won"):
        r = client.post(f"/api/opportunities/{opp_id}/transition", json={"to_stage": st, "close_reason": "x" if st in ("won","lost") else None})
        assert r.status_code == 200, (st, r.text)
    r = client.patch(f"/api/opportunities/{opp_id}", json={"value_cents": 99999, "notes": "tampered"})
    assert r.status_code == 409, r.text
    detail = client.get(f"/api/opportunities/{opp_id}").json()
    assert detail["value_cents"] == 10000
    assert detail["notes"] == "original"
    # non-terminal deals still editable
    r = client.post("/api/opportunities", json={
        "workspace_id": ws1, "dot_number": "55502", "value_cents": 10000})
    opp2 = r.json()["id"]
    r = client.patch(f"/api/opportunities/{opp2}", json={"value_cents": 20000})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/opportunities/{opp2}").json()["value_cents"] == 20000


def test_viewer_cannot_mutate_but_can_read(env, monkeypatch):
    """OC-5 deferred finding: mutating opportunity endpoints enforced only viewer role.
    Create/transition/patch now require recruiter; reads stay viewer-accessible."""
    import sqlite3 as sql
    client, db = env
    ws1 = _ws1(env)
    conn = sql.connect(db)
    conn.execute(
        "INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
        (ws1, "viewer@example.com", "viewer", "2026-01-01T00:00:00"))
    conn.commit()
    conn.close()
    # owner seeds a deal first
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "77701", "value_cents": 5000})
    assert r.status_code == 200
    opp_id = r.json()["id"]
    # switch actor to viewer
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "viewer@example.com")
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "77702"})
    assert r.status_code == 403, r.text
    r = client.post(f"/api/opportunities/{opp_id}/transition", json={"to_stage": "qualified"})
    assert r.status_code == 403, r.text
    r = client.patch(f"/api/opportunities/{opp_id}", json={"value_cents": 1})
    assert r.status_code == 403, r.text
    # reads still work for viewer
    assert client.get(f"/api/opportunities/{opp_id}").status_code == 200
    assert client.get(f"/api/opportunities?workspace_id={ws1}").status_code == 200
