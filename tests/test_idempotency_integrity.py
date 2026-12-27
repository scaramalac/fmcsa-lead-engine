"""QWEN-085: idempotency-key proofs (synthetic, no network).

Pins ACTUAL idempotency behavior (app.outreach.idempotent_create / idempotency_keys):
- replayed request_id returns stored response without double-insert (same endpoint)
- keys expire correctly (7-day cutoff via clockts / clock_override)
- cross-endpoint key collision: endpoint-scoped lookup prevents wrong-response replay;
  PK is request_id-only so a different endpoint with same request_id cannot persist its own key
  (INSERT OR IGNORE loses) and therefore is not idempotency-protected on replay (actual behavior).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.outreach as outreach


@pytest.fixture()
def pinned_clock(monkeypatch):
    import app.clock as clock

    old = clock.clock_override
    clock.clock_override = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    try:
        yield clock
    finally:
        clock.clock_override = old


@pytest.fixture()
def conn(tmp_path, monkeypatch, pinned_clock):
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    c = outreach.connect()
    outreach.init_outreach_db()
    yield c
    c.close()


def test_replayed_request_id_returns_stored_response_without_double_insert(conn, pinned_clock):
    calls = {"n": 0}

    def insert():
        calls["n"] += 1
        cur = conn.execute(
            "INSERT INTO tasks(dot_number,due_date,note,created_at) VALUES(?,?,?,?)",
            ("D1", "2026-06-20", "call back", outreach.now_iso()),
        )
        return {"ok": True, "id": cur.lastrowid}

    r1 = outreach.idempotent_create(conn, "create_task", "req-123", insert)
    r2 = outreach.idempotent_create(conn, "create_task", "req-123", insert)
    r3 = outreach.idempotent_create(conn, "create_task", "req-123", insert)

    assert calls["n"] == 1
    assert r1 == {"ok": True, "id": 1}
    assert r2 == {"ok": True, "id": 1, "deduplicated": True}
    assert r3 == {"ok": True, "id": 1, "deduplicated": True}

    rows = conn.execute("SELECT id, dot_number, note FROM tasks").fetchall()
    assert len(rows) == 1
    assert dict(rows[0]) == {"id": 1, "dot_number": "D1", "note": "call back"}

    keys = conn.execute(
        "SELECT request_id, endpoint, response, created_at FROM idempotency_keys"
    ).fetchall()
    assert len(keys) == 1
    key = dict(keys[0])
    assert key["request_id"] == "req-123"
    assert key["endpoint"] == "create_task"
    assert '"id": 1' in key["response"]
    assert key["created_at"] == "2026-06-15T12:00:00Z"

    # no request_id => not idempotent (actual behavior)
    r4 = outreach.idempotent_create(conn, "create_task", "", insert)
    r5 = outreach.idempotent_create(conn, "create_task", "", insert)
    assert calls["n"] == 3
    assert r4["ok"] is True and r5["ok"] is True
    assert r4["id"] != r5["id"]
    assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 3


def test_keys_expire_correctly(conn, pinned_clock):
    calls = {"n": 0}

    def insert():
        calls["n"] += 1
        return {"ok": True, "id": calls["n"]}

    pinned_clock.clock_override = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    r1 = outreach.idempotent_create(conn, "create_task", "old-key", insert)
    assert r1 == {"ok": True, "id": 1}
    assert conn.execute("SELECT created_at FROM idempotency_keys WHERE request_id='old-key'").fetchone()["created_at"] == "2026-01-01T00:00:00Z"

    # still within 7-day window => replay
    pinned_clock.clock_override = datetime(2026, 1, 7, 23, 59, 59, tzinfo=timezone.utc)
    r2 = outreach.idempotent_create(conn, "create_task", "old-key", insert)
    assert r2["deduplicated"] is True
    assert calls["n"] == 1

    # advance beyond 7 days and trigger cleanup via a new key insert
    pinned_clock.clock_override = datetime(2026, 1, 8, 0, 0, 1, tzinfo=timezone.utc)
    r3 = outreach.idempotent_create(conn, "create_task", "new-key", insert)
    assert r3 == {"ok": True, "id": 2}
    rows = conn.execute("SELECT request_id FROM idempotency_keys ORDER BY request_id").fetchall()
    assert [r["request_id"] for r in rows] == ["new-key"]

    # expired key is gone => next use executes again (no stale replay)
    r4 = outreach.idempotent_create(conn, "create_task", "old-key", insert)
    assert r4 == {"ok": True, "id": 3}
    assert "deduplicated" not in r4
    assert calls["n"] == 3


def test_cross_endpoint_key_collision_impossible_for_response_replay(conn, pinned_clock):
    """Same request_id on different endpoints must not replay the wrong endpoint's response.

    Actual storage behavior: idempotency_keys PK is request_id only, lookup is (request_id, endpoint).
    So endpoint B with same request_id as A does not replay A's response (no cross-endpoint replay collision),
    but B's key cannot be persisted (INSERT OR IGNORE on PK) and B is not idempotency-protected thereafter.
    """
    calls_a = {"n": 0}
    calls_b = {"n": 0}

    def insert_a():
        calls_a["n"] += 1
        return {"ok": True, "source": "A", "id": calls_a["n"]}

    def insert_b():
        calls_b["n"] += 1
        return {"ok": True, "source": "B", "id": calls_b["n"]}

    ra1 = outreach.idempotent_create(conn, "create_task", "shared-req", insert_a)
    assert ra1 == {"ok": True, "source": "A", "id": 1}
    assert calls_a["n"] == 1

    # different endpoint, same request_id: must NOT return A's stored response
    rb1 = outreach.idempotent_create(conn, "log_call", "shared-req", insert_b)
    assert rb1 == {"ok": True, "source": "B", "id": 1}
    assert "deduplicated" not in rb1
    assert rb1["source"] != "A"
    assert calls_b["n"] == 1

    # only A's row is persisted (PK collision prevents storing B's row)
    keys = conn.execute("SELECT request_id, endpoint, response FROM idempotency_keys").fetchall()
    assert len(keys) == 1
    assert dict(keys[0])["endpoint"] == "create_task"
    assert '"source": "A"' in dict(keys[0])["response"]

    # replay on original endpoint still returns A's response
    ra2 = outreach.idempotent_create(conn, "create_task", "shared-req", insert_a)
    assert ra2 == {"ok": True, "source": "A", "id": 1, "deduplicated": True}
    assert calls_a["n"] == 1

    # endpoint B cannot be idempotency-protected because its key was not stored (actual PK limitation)
    rb2 = outreach.idempotent_create(conn, "log_call", "shared-req", insert_b)
    assert rb2 == {"ok": True, "source": "B", "id": 2}
    assert "deduplicated" not in rb2
    assert calls_b["n"] == 2


def test_create_task_endpoint_idempotency_real_path(tmp_path, monkeypatch, pinned_clock):
    db = tmp_path / "outreach_api.db"
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setenv("DISABLE_GOOGLE_AUTH", "1")
    outreach.init_outreach_db()

    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")

    from app.main import app
    client = TestClient(app)

    payload = {"dot_number": "D99", "due_date": "2026-06-20", "note": "follow up", "request_id": "rid-endpoint-1"}
    r1 = client.post("/api/outreach/tasks", json=payload)
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["ok"] is True
    assert "id" in b1

    r2 = client.post("/api/outreach/tasks", json=payload)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["ok"] is True
    assert b2["id"] == b1["id"]
    assert b2["deduplicated"] is True

    conn = outreach.connect()
    try:
        n = conn.execute("SELECT count(*) FROM tasks WHERE dot_number='D99' AND note='follow up'").fetchone()[0]
        assert n == 1
    finally:
        conn.close()
