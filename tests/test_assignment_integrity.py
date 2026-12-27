"""QWEN-082: inbox assignment correctness proofs (synthetic, no network).

Pins ACTUAL thread-assignment behavior (app/assignments.py + workspace surfaces):
- workspace-scoped: cross-tenant assignment invisible/denied
- reassign/unassign transitions exact
- assigned-to-me filter returns exactly the operator's threads
- assignment survives reply threading
Clock pinned in time-sensitive fixtures.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.assignments import (
    assign_thread,
    assignments_map,
    ensure_assignments_schema,
    my_assignments,
    unassign_thread,
)


@pytest.fixture()
def pinned_clock(monkeypatch):
    import app.clock as clock

    old = clock.clock_override
    clock.clock_override = datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc)
    try:
        yield clock.clock_override
    finally:
        clock.clock_override = old


@pytest.fixture()
def conn(pinned_clock):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    ensure_assignments_schema(c)
    yield c
    c.close()


@pytest.fixture()
def api_env(tmp_path, monkeypatch, pinned_clock):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    sqlite3.connect(str(fdb)).execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY)")
    sqlite3.connect(str(fdb)).close()

    import app.workspace_api as wapi
    import app.workspaces as ws

    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))
    monkeypatch.setenv("DISABLE_GOOGLE_AUTH", "1")

    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute(
        "CREATE TABLE IF NOT EXISTS sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40, workspace_id INTEGER)"
    )
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    ws.ensure_workspace_schema(seed)
    ids = ws.bootstrap_base_workspaces(seed, operator_email="owner@example.test")
    seed.execute(
        "INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'owner@example.test', 'owner', '2026-01-01')",
        (ids["truck-provider"],),
    )
    seed.execute(
        "INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'viewer@example.test', 'viewer', '2026-01-01')",
        (ids["truck-provider"],),
    )
    seed.execute(
        "INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'other@example.test', 'owner', '2026-01-01')",
        (ids["cybersecurity"],),
    )
    seed.commit()
    seed.close()

    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: (req.headers.get("X-Test-User") or "owner@example.test").lower())

    from app.main import app

    client = TestClient(app)
    return {"client": client, "out": str(out), "ws_a": ids["truck-provider"], "ws_b": ids["cybersecurity"]}


def test_workspace_scoped_cross_tenant_invisible_and_denied(conn, api_env):
    assign_thread(conn, 1, "lead@carrier.test", "alice@example.test", "owner@example.test")
    assign_thread(conn, 2, "lead@carrier.test", "bob@example.test", "other@example.test")

    ws1 = assignments_map(conn, 1)
    ws2 = assignments_map(conn, 2)
    assert list(ws1.keys()) == ["lead@carrier.test"]
    assert ws1["lead@carrier.test"]["assignee_email"] == "alice@example.test"
    assert ws1["lead@carrier.test"]["workspace_id"] == 1
    assert list(ws2.keys()) == ["lead@carrier.test"]
    assert ws2["lead@carrier.test"]["assignee_email"] == "bob@example.test"
    assert ws2["lead@carrier.test"]["workspace_id"] == 2
    assert assignments_map(conn, 999) == {}

    client = api_env["client"]
    ws_a = api_env["ws_a"]
    ws_b = api_env["ws_b"]

    r = client.post(
        f"/api/workspaces/{ws_a}/assignments",
        json={"thread_key": "Lead@Carrier.test", "assignee": "alice@example.test"},
        headers={"X-Test-User": "owner@example.test"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True

    r = client.get(f"/api/workspaces/{ws_a}/assignments", headers={"X-Test-User": "owner@example.test"})
    assert r.status_code == 200
    m = r.json()["assignments"]
    assert m["lead@carrier.test"]["assignee_email"] == "alice@example.test"
    assert m["lead@carrier.test"]["workspace_id"] == ws_a

    r = client.get(f"/api/workspaces/{ws_a}/assignments", headers={"X-Test-User": "other@example.test"})
    assert r.status_code == 403
    r = client.post(
        f"/api/workspaces/{ws_a}/assignments",
        json={"thread_key": "lead@carrier.test", "assignee": "other@example.test"},
        headers={"X-Test-User": "other@example.test"},
    )
    assert r.status_code == 403
    r = client.delete(
        f"/api/workspaces/{ws_a}/assignments",
        params={"thread_key": "lead@carrier.test"},
        headers={"X-Test-User": "other@example.test"},
    )
    assert r.status_code == 403

    r = client.get(f"/api/workspaces/{ws_b}/assignments", headers={"X-Test-User": "other@example.test"})
    assert r.status_code == 200
    assert r.json()["assignments"] == {}


def test_reassign_unassign_transitions_exact(conn, api_env):
    assign_thread(conn, 1, "driver@fleet.test", "alice@example.test", "owner@example.test")
    m = assignments_map(conn, 1)
    assert m["driver@fleet.test"]["assignee_email"] == "alice@example.test"
    assert m["driver@fleet.test"]["assigned_by"] == "owner@example.test"
    assert m["driver@fleet.test"]["status"] == "open"

    assign_thread(conn, 1, "driver@fleet.test", "bob@example.test", "manager@example.test")
    m2 = assignments_map(conn, 1)
    assert len(m2) == 1
    assert m2["driver@fleet.test"]["assignee_email"] == "bob@example.test"
    assert m2["driver@fleet.test"]["assigned_by"] == "manager@example.test"
    assert m2["driver@fleet.test"]["status"] == "open"
    assert m2["driver@fleet.test"]["thread_key"] == "driver@fleet.test"

    unassign_thread(conn, 1, "driver@fleet.test")
    assert assignments_map(conn, 1) == {}
    unassign_thread(conn, 1, "driver@fleet.test")
    assert assignments_map(conn, 1) == {}

    client = api_env["client"]
    ws_a = api_env["ws_a"]
    hdr = {"X-Test-User": "owner@example.test"}
    r = client.post(f"/api/workspaces/{ws_a}/assignments", json={"thread_key": "Driver@Fleet.test", "assignee": "Alice@example.test"}, headers=hdr)
    assert r.status_code == 200
    r = client.post(f"/api/workspaces/{ws_a}/assignments", json={"thread_key": "driver@fleet.test", "assignee": "bob@example.test"}, headers=hdr)
    assert r.status_code == 200
    listed = client.get(f"/api/workspaces/{ws_a}/assignments", headers=hdr).json()["assignments"]
    assert len(listed) == 1
    assert listed["driver@fleet.test"]["assignee_email"] == "bob@example.test"
    r = client.delete(f"/api/workspaces/{ws_a}/assignments", params={"thread_key": "DRIVER@FLEET.TEST"}, headers=hdr)
    assert r.status_code == 200
    listed2 = client.get(f"/api/workspaces/{ws_a}/assignments", headers=hdr).json()["assignments"]
    assert listed2 == {}


def test_assigned_to_me_filter_returns_exactly_operators_threads(conn, api_env):
    assign_thread(conn, 1, "a@x.test", "alice@example.test", "owner@example.test")
    assign_thread(conn, 1, "b@x.test", "bob@example.test", "owner@example.test")
    assign_thread(conn, 1, "c@x.test", "alice@example.test", "owner@example.test")
    assign_thread(conn, 1, "d@x.test", "ALICE@EXAMPLE.TEST", "owner@example.test")
    assign_thread(conn, 2, "a@x.test", "alice@example.test", "owner@example.test")  # other workspace, same person

    mine_alice = my_assignments(conn, 1, "alice@example.test")
    assert [r["thread_key"] for r in mine_alice] == sorted(["a@x.test", "c@x.test", "d@x.test"])
    assert all(r["assignee_email"] == "alice@example.test" for r in mine_alice)
    assert all(r["workspace_id"] == 1 for r in mine_alice)

    mine_bob = my_assignments(conn, 1, "bob@example.test")
    assert [r["thread_key"] for r in mine_bob] == ["b@x.test"]

    assert my_assignments(conn, 1, "nobody@example.test") == []
    assert [r["thread_key"] for r in my_assignments(conn, 2, "alice@example.test")] == ["a@x.test"]

    client = api_env["client"]
    ws_a = api_env["ws_a"]
    hdr = {"X-Test-User": "owner@example.test"}
    for tk, who in [("t1@x.test", "viewer@example.test"), ("t2@x.test", "owner@example.test"), ("t3@x.test", "viewer@example.test")]:
        rr = client.post(f"/api/workspaces/{ws_a}/assignments", json={"thread_key": tk, "assignee": who}, headers=hdr)
        assert rr.status_code == 200
    r = client.get(f"/api/workspaces/{ws_a}/assignments", params={"mine": "true"}, headers={"X-Test-User": "viewer@example.test"})
    assert r.status_code == 200
    mine = r.json()["assignments"]
    keys = sorted([row["thread_key"] for row in mine])
    assert keys == ["t1@x.test", "t3@x.test"]
    assert all(row["assignee_email"] == "viewer@example.test" for row in mine)

    r = client.get(f"/api/workspaces/{ws_a}/assignments", params={"mine": "true"}, headers={"X-Test-User": "other@example.test"})
    assert r.status_code == 403


def test_assignment_survives_reply_threading(tmp_path, monkeypatch, pinned_clock):
    """Thread key is contact email (lowercased); reply-thread activity does not mutate assignment rows."""
    db = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    fconn = sqlite3.connect(str(fdb))
    fconn.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, company_officer TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, phy_state TEXT, authority_grant_date TEXT)"""
    )
    fconn.execute("INSERT INTO leads(dot_number, legal_name) VALUES('DOT1','Fleet Co')")
    fconn.commit()
    fconn.close()

    import app.ses as ses
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    conn.row_factory = sqlite3.Row
    ses._ensure_schema(conn)
    ses.ensure_fmcsa_attached(conn)

    from app import workspaces as ws

    ws.ensure_workspace_schema(conn)
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    wsid = ids["truck-provider"]
    conn.execute("INSERT OR REPLACE INTO sender_accounts(id,label,sender_email,sender_name,workspace_id,enabled,daily_limit,created_at) VALUES(1,'s','ops@truck.test','Ops',?,1,50,'2026-01-01')", (wsid,))
    conn.execute(
        """INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,provider_message_id,sender_account_id)
           VALUES(1,'DOT1','driver@fleet.test','Hi','body','sent','2026-06-10T10:00:00Z','<m1@x>',1)"""
    )
    conn.execute(
        """INSERT INTO replies(id,dot_number,sender,subject,snippet,body,classification,created_at,account_email)
           VALUES(1,'DOT1','Driver@Fleet.test','Re: Hi','hello','hello','positive','2026-06-10T11:00:00Z','ops@truck.test')"""
    )
    conn.commit()

    ensure_assignments_schema(conn)
    assign_thread(conn, wsid, "driver@fleet.test", "alice@example.test", "owner@example.test")
    before = assignments_map(conn, wsid)["driver@fleet.test"].copy()

    conn.execute(
        """INSERT INTO replies(dot_number,sender,subject,snippet,body,classification,created_at,account_email)
           VALUES('DOT1','DRIVER@FLEET.TEST','Re: Hi again','second','second','positive','2026-06-11T11:00:00Z','ops@truck.test')"""
    )
    conn.execute(
        """INSERT INTO replies(dot_number,sender,subject,snippet,body,classification,created_at,account_email)
           VALUES('DOT1','driver@fleet.test','Re: third','third','third','neutral','2026-06-12T11:00:00Z','ops@truck.test')"""
    )
    conn.commit()

    from app.ses import list_replies

    got = list_replies(limit=10, workspace=str(wsid))
    rows = got["rows"]
    assert len(rows) >= 2
    assert all((r.get("sender") or "").lower() == "driver@fleet.test" for r in rows)

    after = assignments_map(conn, wsid)["driver@fleet.test"]
    assert after["assignee_email"] == before["assignee_email"] == "alice@example.test"
    assert after["thread_key"] == "driver@fleet.test"
    assert after["workspace_id"] == wsid
    assert after["status"] == "open"

    mine = my_assignments(conn, wsid, "alice@example.test")
    assert [r["thread_key"] for r in mine] == ["driver@fleet.test"]

    assert assignments_map(conn, ids["cybersecurity"]) == {}
    conn.close()
