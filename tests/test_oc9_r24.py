"""Opportunity pipeline state-machine proofs (round 24, OC-9).

Pins real behavior: transition validity/terminal immutability, role enforcement,
and endpoint/state edge cases not covered by existing opportunity tests.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.opportunities import (
    create_opportunity,
    ensure_opportunities_schema,
    transition_opportunity_db,
    update_opportunity_fields,
    valid_transition,
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute(
        """CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT NOT NULL, workspace_id INTEGER,
        warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '')"""
    )
    import app.workspaces as ws

    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    from app.opportunities import ensure_opportunities_schema as ensure_opp

    ensure_opp(seed)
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


def _add_membership(db_path, workspace_id, email, role):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
        (workspace_id, email.lower(), role, "2026-01-01T00:00:00"),
    )
    conn.commit()
    conn.close()


def test_same_stage_and_unknown_stage_transitions_rejected():
    # real behavior: same-stage is not a transition; unknown/invalid stage names are rejected.
    assert valid_transition("open", "open") is False
    assert valid_transition("qualified", "qualified") is False
    assert valid_transition("open", "bogus") is False
    assert valid_transition("open", "OPEN") is False  # case-sensitive actual behavior

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_opportunities_schema(conn)
    oid = create_opportunity(conn, 1, "DOT1", "owner@example.com")
    with pytest.raises(ValueError, match="invalid transition open -> open"):
        transition_opportunity_db(conn, oid, "open")
    with pytest.raises(ValueError, match="invalid transition open -> bogus"):
        transition_opportunity_db(conn, oid, "bogus")
    row = conn.execute("SELECT stage FROM opportunities WHERE id=?", (oid,)).fetchone()
    assert row["stage"] == "open"


def test_lost_terminal_is_immutable_and_has_no_exits(env):
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "9001", "value_cents": 1234, "notes": "keep"})
    assert r.status_code == 200
    oid = r.json()["id"]

    r = client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "lost", "close_reason": "no budget"})
    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "lost"
    assert body["close_reason"] == "no budget"
    assert body["closed_at"] is not None

    # terminal exits rejected
    for target in ("open", "qualified", "proposal", "won", "lost"):
        rt = client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": target})
        assert rt.status_code == 400
        assert "invalid transition lost ->" in rt.json()["detail"]

    # terminal deal immutable server-side on PATCH (mirrors won behavior)
    rp = client.patch(f"/api/opportunities/{oid}", json={"value_cents": 9999, "notes": "tampered"})
    assert rp.status_code == 409
    detail = client.get(f"/api/opportunities/{oid}").json()
    assert detail["value_cents"] == 1234
    assert detail["notes"] == "keep"
    assert detail["stage"] == "lost"


def test_transition_close_reason_only_persists_for_terminal_stages(env):
    client, _ = env
    ws1 = _ws1(env)
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "9002"})
    oid = r.json()["id"]

    # non-terminal transition ignores close_reason (real behavior: close_reason if closed else None)
    r = client.post(
        f"/api/opportunities/{oid}/transition",
        json={"to_stage": "qualified", "close_reason": "should not persist"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "qualified"
    assert body["closed_at"] is None
    assert body["close_reason"] is None

    # terminal transition stores close_reason and closed_at
    r = client.post(
        f"/api/opportunities/{oid}/transition",
        json={"to_stage": "won", "close_reason": "signed contract"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "won"
    assert body["close_reason"] == "signed contract"
    assert body["closed_at"] is not None


def test_patch_missing_opportunity_returns_404(env):
    client, _ = env
    _ws1(env)
    r = client.patch("/api/opportunities/999999", json={"notes": "x"})
    assert r.status_code == 404
    assert r.json()["detail"] == "opportunity not found"


def test_forward_skip_transitions_allowed_but_backward_rejected():
    # real behavior from valid_transition: any forward move along open..won is allowed; backward is not.
    assert valid_transition("open", "proposal") is True
    assert valid_transition("open", "won") is True
    assert valid_transition("qualified", "won") is True
    assert valid_transition("proposal", "qualified") is False
    assert valid_transition("won", "qualified") is False  # terminal also blocked

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_opportunities_schema(conn)
    oid = create_opportunity(conn, 1, "DOT2", "owner@example.com")
    updated = transition_opportunity_db(conn, oid, "proposal")  # skip qualified
    assert updated["stage"] == "proposal"
    with pytest.raises(ValueError, match="invalid transition proposal -> qualified"):
        transition_opportunity_db(conn, oid, "qualified")


def test_analyst_role_denied_mutations_but_can_read(env, monkeypatch):
    # role enforcement: recruiter minimum for create/transition/patch; viewer+ can read.
    client, db = env
    ws1 = _ws1(env)
    # seed deal as owner
    r = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "AN-1", "value_cents": 100})
    assert r.status_code == 200
    oid = r.json()["id"]

    _add_membership(db, ws1, "analyst@example.com", "analyst")
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "analyst@example.com")

    assert client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "AN-2"}).status_code == 403
    assert client.post(f"/api/opportunities/{oid}/transition", json={"to_stage": "qualified"}).status_code == 403
    assert client.patch(f"/api/opportunities/{oid}", json={"value_cents": 200}).status_code == 403

    # reads allowed for analyst (>= viewer)
    r_list = client.get(f"/api/opportunities?workspace={ws1}")
    assert r_list.status_code == 200
    assert any(o["id"] == oid for o in r_list.json()["opportunities"])
    r_detail = client.get(f"/api/opportunities/{oid}")
    assert r_detail.status_code == 200
    assert r_detail.json()["id"] == oid


def test_same_dot_allowed_in_different_workspaces_for_authorized_member(env):
    # uniqueness is scoped to (workspace_id, dot_number) for open deals; different workspace is allowed.
    client, db = env
    ws1 = _ws1(env)
    # create a second workspace and authorize stan as owner there
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO workspaces(id,name,slug,created_at,updated_at) VALUES(99,'Other','other','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(99,'stan@truckprovider.com','owner','2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()

    r1 = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "SAME-DOT"})
    r2 = client.post("/api/opportunities", json={"workspace_id": 99, "dot_number": "SAME-DOT"})
    assert r1.status_code == 200, r1.text[:200]
    assert r2.status_code == 200, r2.text[:200]
    assert r1.json()["id"] != r2.json()["id"]

    # but same workspace + same dot still conflicts
    r3 = client.post("/api/opportunities", json={"workspace_id": ws1, "dot_number": "SAME-DOT"})
    assert r3.status_code == 409
