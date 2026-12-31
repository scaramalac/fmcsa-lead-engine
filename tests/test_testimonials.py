"""P0 testimonials — never manufactured, approval-gated visibility. Invariants:
drafts never public, approval is a separate explicit action, XSS impossible by construction."""
import json
import os
import sqlite3
import time
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def pub(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    import app.fleetscore.routes as rt
    app = FastAPI()
    app.include_router(rt.router)
    return TestClient(app), str(tmp_path / "score.db")


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.cyber2027_api as api
    monkeypatch.setattr(api, "_enforce", lambda conn, request, minimum="recruiter": ("op@test.com", 1))
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app), str(tmp_path / "score.db")


def _seed(path, rows):
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE IF NOT EXISTS testimonial(
        id TEXT PRIMARY KEY, quote TEXT NOT NULL, author TEXT NOT NULL, role TEXT NOT NULL DEFAULT '',
        company TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
        created REAL NOT NULL, reviewed REAL, reviewed_by TEXT NOT NULL DEFAULT '')""")
    for r in rows:
        conn.execute("INSERT INTO testimonial VALUES(?,?,?,?,?,?,?,?,?)", r)
    conn.commit()
    conn.close()


def test_public_empty_when_no_approved(pub):
    c, path = pub
    _seed(path, [("t1", "Great service for our fleet.", "John D", "Owner", "Acme Trucking", "draft", time.time(), None, "")])
    data = c.get("/score/api/testimonials").json()
    assert data["testimonials"] == []  # draft never leaks


def test_public_returns_only_approved(pub):
    c, path = pub
    _seed(path, [
        ("t1", "Visible quote here.", "Jane P", "CEO", "Visible Co", "approved", time.time(), time.time(), "op"),
        ("t2", "Hidden draft quote.", "John D", "", "Hidden Co", "draft", time.time(), None, ""),
        ("t3", "Hidden rejected quote.", "Bob R", "", "Rej Co", "rejected", time.time(), time.time(), "op"),
    ])
    data = c.get("/score/api/testimonials").json()
    assert len(data["testimonials"]) == 1
    assert data["testimonials"][0]["author"] == "Jane P"
    assert "reviewed_by" not in data["testimonials"][0]  # internal fields stay internal


def test_create_makes_draft_never_published(ops):
    c, _ = ops
    r = c.post("/api/cyber2027/testimonials", json={
        "quote": "They found gaps we did not know about.", "author": "Sam T", "company": "Sam's Freight"})
    assert r.status_code == 200
    assert r.json()["status"] == "draft"  # creation alone never publishes


def test_approve_then_public(ops):
    c, path = ops
    tid = c.post("/api/cyber2027/testimonials", json={
        "quote": "They found gaps we did not know about.", "author": "Sam T", "company": "Sam's Freight"}).json()["id"]
    r = c.post(f"/api/cyber2027/testimonials/{tid}/review", json={"action": "approve"})
    assert r.status_code == 200
    # verify it would now be publicly visible
    conn = sqlite3.connect(path)
    row = conn.execute("SELECT status, reviewed_by FROM testimonial WHERE id=?", (tid,)).fetchone()
    conn.close()
    assert row[0] == "approved"
    assert row[1] == "op@test.com"  # audit trail


def test_unpublish_returns_to_draft(ops):
    c, _ = ops
    tid = c.post("/api/cyber2027/testimonials", json={
        "quote": "Solid honest work, recommend them.", "author": "Lee K", "company": "Lee Logistics"}).json()["id"]
    c.post(f"/api/cyber2027/testimonials/{tid}/review", json={"action": "approve"})
    r = c.post(f"/api/cyber2027/testimonials/{tid}/review", json={"action": "unpublish"})
    assert r.json()["status"] == "draft"


def test_angle_brackets_rejected(ops):
    """XSS-injection resistant at write time as well as render time."""
    c, _ = ops
    r = c.post("/api/cyber2027/testimonials", json={
        "quote": "Great <script>alert(1)</script> service indeed.", "author": "X", "company": "Y"})
    assert r.status_code == 400


def test_length_validation(ops):
    c, _ = ops
    assert c.post("/api/cyber2027/testimonials", json={"quote": "short", "author": "Jo", "company": "Co"}).status_code == 400
    assert c.post("/api/cyber2027/testimonials", json={"quote": "x" * 501, "author": "Jo", "company": "Co"}).status_code == 400
    assert c.post("/api/cyber2027/testimonials", json={"quote": "valid quote text here", "author": "", "company": "Co"}).status_code == 400


def test_invalid_review_action(ops):
    c, _ = ops
    tid = c.post("/api/cyber2027/testimonials", json={
        "quote": "Perfectly reasonable quote.", "author": "Jo A", "company": "Co Inc"}).json()["id"]
    assert c.post(f"/api/cyber2027/testimonials/{tid}/review", json={"action": "publish!"}).status_code == 400
    assert c.post("/api/cyber2027/testimonials/ghost/review", json={"action": "approve"}).status_code == 404
