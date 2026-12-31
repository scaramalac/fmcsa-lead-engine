"""P0 funnel dashboard endpoint — workspace-enforced, correct aggregation,
honest empty states."""
import os
import sqlite3
import time
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    score = tmp_path / "score.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(score))
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    yield TestClient(app), str(score)


def _seed_events(path, rows):
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("""CREATE TABLE IF NOT EXISTS funnel_event(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, event TEXT NOT NULL,
        visitor TEXT NOT NULL DEFAULT '', variant TEXT NOT NULL DEFAULT '',
        src TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '')""")
    now = time.time()
    for ev, visitor, variant, src in rows:
        conn.execute("INSERT INTO funnel_event(ts, event, visitor, variant, src) VALUES(?,?,?,?,?)",
                     (now - 3600, ev, visitor, variant, src))
    conn.commit()
    conn.close()


def test_requires_auth(env, monkeypatch):
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    assert client.get("/api/cyber2027/funnel").status_code == 401


def test_honest_empty_state(env):
    client, score = env
    r = client.get("/api/cyber2027/funnel")
    assert r.status_code == 200
    assert r.json()["available"] is False
    assert r.json()["steps"] == []


def test_aggregation_and_segmentation(env):
    client, score = env
    _seed_events(score, [
        ("page_view", "v1", "A", "email-c1"),
        ("page_view", "v2", "B", "email-c1"),
        ("page_view", "v3", "A", "direct"),
        ("assessment_started", "v1", "A", "email-c1"),
        ("assessment_completed", "v1", "A", "email-c1"),
        ("assessment_completed", "v2", "B", "email-c1"),
        ("booking_cta_click", "v1", "A", "email-c1"),
    ])
    r = client.get("/api/cyber2027/funnel?days=7")
    assert r.status_code == 200
    data = r.json()
    assert data["available"] is True
    assert data["unique_visitors"] == 3
    steps = {s["event"]: s for s in data["steps"]}
    assert steps["page_view"]["unique_visitors"] == 3
    assert steps["assessment_completed"]["unique_visitors"] == 2
    assert data["by_variant"]["A"]["assessment_completed"] == 1
    assert data["by_variant"]["B"]["assessment_completed"] == 1
    assert data["by_src"]["email-c1"]["unique_visitors"] == 2


def test_old_events_excluded(env):
    client, score = env
    conn = sqlite3.connect(score, timeout=10)
    conn.execute("""CREATE TABLE IF NOT EXISTS funnel_event(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, event TEXT NOT NULL,
        visitor TEXT NOT NULL DEFAULT '', variant TEXT NOT NULL DEFAULT '',
        src TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '')""")
    conn.execute("INSERT INTO funnel_event(ts, event, visitor) VALUES(?, 'page_view', 'ancient')",
                 (time.time() - 40 * 86400,))
    conn.commit()
    conn.close()
    data = client.get("/api/cyber2027/funnel?days=7").json()
    assert data["unique_visitors"] == 0
