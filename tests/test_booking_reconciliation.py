"""P0 uncertain-booking reconciliation — operator endpoints. Invariants: operator auth
enforced, resolution only FROM uncertain, audit trail recorded, terminal states final."""
import os
import sqlite3
import time
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _seed_score_db(path):
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE booking_attempt(
        id TEXT PRIMARY KEY, email TEXT NOT NULL, slot_start TEXT NOT NULL, timezone TEXT NOT NULL,
        status TEXT NOT NULL, provider_event_uri TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
        created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(email, slot_start))""")
    now = time.time()
    conn.execute("INSERT INTO booking_attempt VALUES('att-unc','a@b.co','2027-01-05T15:00:00Z','America/Chicago','uncertain','','timeout',?,?)", (now, now))
    conn.execute("INSERT INTO booking_attempt VALUES('att-conf','c@d.co','2027-01-05T16:00:00Z','America/Chicago','confirmed','uri://x','',?,?)", (now, now))
    conn.commit()
    conn.close()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    score_db = str(tmp_path / "score.db")
    _seed_score_db(score_db)
    monkeypatch.setenv("SCORE_DB", score_db)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.cyber2027_api as api
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    # bypass operator enforcement deterministically by monkeypatching the enforcement internals
    monkeypatch.setattr(api, "_enforce", lambda conn, request, minimum="recruiter": ("op@test.com", 1))
    return c, api


def test_list_surfaces_uncertain_first(client):
    c, _ = client
    data = c.get("/api/cyber2027/bookings").json()
    assert data["attempts"][0]["id"] == "att-unc"
    assert data["counts"]["uncertain"] == 1
    assert data["counts"]["confirmed"] == 1


def test_list_status_filter(client):
    c, _ = client
    data = c.get("/api/cyber2027/bookings?status=confirmed").json()
    assert len(data["attempts"]) == 1
    assert data["attempts"][0]["status"] == "confirmed"
    assert c.get("/api/cyber2027/bookings?status=bogus").status_code == 400


def test_resolve_uncertain_to_confirmed(client):
    c, api = client
    r = c.post("/api/cyber2027/bookings/att-unc/resolve", json={"resolution": "confirmed", "note": "verified in calendly ui"})
    assert r.status_code == 200
    # audit trail present
    data = c.get("/api/cyber2027/bookings?status=confirmed").json()
    rec = [a for a in data["attempts"] if a["id"] == "att-unc"][0]
    assert rec["resolved_by"] == "op@test.com"
    assert rec["resolution_note"] == "verified in calendly ui"
    assert rec["resolved_at"]


def test_cannot_resolve_non_uncertain(client):
    c, _ = client
    r = c.post("/api/cyber2027/bookings/att-conf/resolve", json={"resolution": "failed"})
    assert r.status_code == 409


def test_resolution_is_terminal(client):
    c, _ = client
    assert c.post("/api/cyber2027/bookings/att-unc/resolve", json={"resolution": "failed"}).status_code == 200
    # second resolution attempt rejected — already resolved to failed (not uncertain)
    assert c.post("/api/cyber2027/bookings/att-unc/resolve", json={"resolution": "confirmed"}).status_code == 409


def test_invalid_resolution_rejected(client):
    c, _ = client
    assert c.post("/api/cyber2027/bookings/att-unc/resolve", json={"resolution": "maybe"}).status_code == 400


def test_missing_attempt_404(client):
    c, _ = client
    assert c.post("/api/cyber2027/bookings/nope/resolve", json={"resolution": "confirmed"}).status_code == 404


def test_unauthenticated_enforced(tmp_path, monkeypatch):
    """Without the enforcement bypass the real auth path must run — 401 unauthenticated."""
    score_db = str(tmp_path / "score.db")
    _seed_score_db(score_db)
    monkeypatch.setenv("SCORE_DB", score_db)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.cyber2027_api as api
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    r = c.get("/api/cyber2027/bookings")
    assert r.status_code in (401, 403)
