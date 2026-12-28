"""Resolve-time tracking (P22 final gap): resolution events, endpoints, auto-resolve rules, SLA math."""
import sqlite3
import pytest
from fastapi.testclient import TestClient

from app.ses import connect, _ensure_schema


def test_resolve_columns_exist_and_idempotent():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, sender TEXT, created_at TEXT, classification TEXT)")
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY)")
    _ensure_schema(conn)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(replies)").fetchall()]
    for col in ["resolved_at", "resolved_by", "resolution_type", "resolution_note"]:
        assert col in cols
    _ensure_schema(conn)  # second run must not raise
    conn.close()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Empty db — the app's own bootstrap creates the full schema (sequences,
    replies, tasks, blocklist, outreach_events…) exactly as production has it;
    we only seed the one inbound reply row under test."""
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass  # run startup: full schema bootstrap incl. outreach init + ses _ensure_schema
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    conn = sqlite3.connect(str(out))
    conn.execute("INSERT INTO replies(id, dot_number, sender, subject, body, classification, created_at) VALUES(1, 'DOT1', 'carrier@example.com', 're: capacity', 'interested', '', '2026-12-27T10:00:00')")
    conn.commit()
    conn.close()
    yield TestClient(app), str(out)


def test_manual_resolve_sets_timestamps(env):
    client, db = env
    r = client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved", "note": "booked carrier"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["resolved_at"] is not None
    assert body["resolved_by"] == "stan@truckprovider.com"
    assert body["resolution_type"] == "resolved"
    assert body["resolution_note"] == "booked carrier"


def test_resolve_rejects_bad_type(env):
    client, _ = env
    r = client.post("/api/ses/replies/1/resolve", json={"resolution": "bogus"})
    assert r.status_code == 400


def test_resolve_404_missing_reply(env):
    client, _ = env
    r = client.post("/api/ses/replies/9999/resolve", json={"resolution": "resolved"})
    assert r.status_code == 404


def test_first_resolution_wins(env):
    """Repeated resolve must never move the original timestamp — SLA truth."""
    client, db = env
    r1 = client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved"}).json()
    # simulate time passing by doctoring the first timestamp
    conn = sqlite3.connect(db)
    conn.execute("UPDATE replies SET resolved_at='2026-12-27T11:00:00' WHERE id=1")
    conn.commit()
    conn.close()
    r2 = client.post("/api/ses/replies/1/resolve", json={"resolution": "no_action"}).json()
    assert r2["resolved_at"] == "2026-12-27T11:00:00"  # unchanged
    assert r2["resolution_type"] == "resolved"  # first type preserved


def test_reopen_clears_resolution(env):
    client, _ = env
    client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved"})
    r = client.post("/api/ses/replies/1/reopen")
    assert r.status_code == 200
    conn = sqlite3.connect(env[1])
    row = conn.execute("SELECT resolved_at, resolution_type FROM replies WHERE id=1").fetchone()
    conn.close()
    assert row[0] is None
    assert row[1] == ""


def test_classify_terminal_autoresolves(env):
    """not_interested/wrong_person auto-resolve; positive must NOT."""
    client, db = env
    r = client.post("/api/ses/replies/classify", json={"reply_id": 1, "classification": "not_interested"})
    assert r.status_code == 200, r.text[:300]
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT resolved_at, resolution_type FROM replies WHERE id=1").fetchone()
    conn.close()
    assert row[0] is not None
    assert row[1] == "not_interested"


def test_classify_positive_does_not_autoresolve(env):
    client, db = env
    conn0 = sqlite3.connect(db)
    conn0.execute("UPDATE outreach_leads SET status=NULL WHERE dot_number='DOT1'")
    conn0.commit()
    conn0.close()
    client.post("/api/ses/replies/classify", json={"reply_id": 1, "classification": "positive"})
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT resolved_at FROM replies WHERE id=1").fetchone()
    conn.close()
    assert row[0] is None  # positive conversation is ACTIVE — never auto-closed


def test_operations_kpi_resolution_fields(env):
    client, _ = env
    client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved"})
    r = client.get("/api/ses/operations")
    assert r.status_code == 200
    kpi = r.json().get("kpi", {})
    assert "unresolved_replies" in kpi
    assert kpi["unresolved_replies"] == 0  # the one reply is resolved
    # median resolution computed from the resolved row
    assert kpi.get("median_resolution_hours") is not None


def _seed_cyber_reply(db):
    """A reply owned by the cybersecurity workspace's mailbox — stan@ is NOT a member there."""
    conn = sqlite3.connect(db)
    wid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()[0]
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id, created_at) VALUES('ops@cyber.example.com', ?, '2026-01-01T00:00:00')", (wid,))
    conn.execute("INSERT INTO replies(id, dot_number, sender, subject, body, classification, account_email, created_at) VALUES(99, 'DOT99', 'c@example.com', 're', 'hi', '', 'ops@cyber.example.com', '2026-12-27T10:00:00')")
    conn.commit()
    conn.close()


def test_cross_tenant_resolve_denied(env):
    client, db = env
    _seed_cyber_reply(db)
    r = client.post("/api/ses/replies/99/resolve", json={"resolution": "resolved"})
    assert r.status_code == 403, r.text


def test_cross_tenant_reopen_denied(env):
    client, db = env
    _seed_cyber_reply(db)
    r = client.post("/api/ses/replies/99/reopen")
    assert r.status_code == 403, r.text


def test_cross_tenant_classify_denied(env):
    client, db = env
    _seed_cyber_reply(db)
    r = client.post("/api/ses/replies/classify", json={"reply_id": 99, "classification": "not_interested"})
    assert r.status_code == 403, r.text
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT classification, resolved_at FROM replies WHERE id=99").fetchone()
    conn.close()
    assert row[0] == "" and row[1] is None  # nothing mutated


def test_unauthenticated_classify_denied(env, monkeypatch):
    client, db = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    r = client.post("/api/ses/replies/classify", json={"reply_id": 1, "classification": "positive"})
    assert r.status_code == 401, r.text


def test_unauthenticated_resolve_denied(env, monkeypatch):
    client, db = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    r = client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved"})
    assert r.status_code == 401, r.text


def test_unattributable_mailbox_fails_closed(env):
    """A reply at a mailbox matching no sender account is never treatable as legacy."""
    client, db = env
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO replies(id, dot_number, sender, subject, body, classification, account_email, created_at) VALUES(98, 'DOT98', 'x@example.com', 're', 'hi', '', 'ghost@nowhere.example.com', '2026-12-27T10:00:00')")
    conn.commit()
    conn.close()
    r = client.post("/api/ses/replies/98/resolve", json={"resolution": "resolved"})
    assert r.status_code == 403, r.text


def test_autoresolve_records_real_actor(env):
    """OC-5 finding: auto-resolve must attribute the acting user, not literal 'operator'."""
    client, db = env
    r = client.post("/api/ses/replies/classify", json={"reply_id": 1, "classification": "not_interested"})
    assert r.status_code == 200, r.text
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT resolved_by FROM replies WHERE id=1").fetchone()
    conn.close()
    assert row[0] == "stan@truckprovider.com", row
