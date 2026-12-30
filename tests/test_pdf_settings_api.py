"""PDF Report Settings: workspace isolation, validation, versioning, preview."""
import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass
    import sqlite3
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    return TestClient(app), str(out)


@pytest.fixture()
def client(env):
    return env[0]


def test_unauthenticated_rejected(env, monkeypatch):
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: None)
    assert client.get("/api/cyber2027/pdf-report-settings").status_code == 401
    assert client.post("/api/cyber2027/pdf-report-settings", json={}).status_code == 401
    assert client.get("/api/cyber2027/pdf-report-preview").status_code == 401


def test_save_load_and_versioning(client):
    r = client.post("/api/cyber2027/pdf-report-settings", json={
        "advisor_name": "Stan C", "advisor_title": "Cybersecurity Advisor",
        "booking_url": "https://score.example.com/book", "phone": "+1 555 0100"})
    assert r.status_code == 200
    got = client.get("/api/cyber2027/pdf-report-settings").json()
    assert got["settings"]["advisor_name"] == "Stan C"
    assert got["version_count"] == 1
    client.post("/api/cyber2027/pdf-report-settings", json={"phone": "+1 555 0101"})
    got = client.get("/api/cyber2027/pdf-report-settings").json()
    assert got["version_count"] == 2
    assert got["settings"]["phone"] == "+1 555 0101"
    assert got["settings"]["advisor_name"] == "Stan C"  # merged, not clobbered


def test_url_validation(client):
    r = client.post("/api/cyber2027/pdf-report-settings", json={"booking_url": "http://insecure.example.com"})
    assert r.status_code == 422
    r = client.post("/api/cyber2027/pdf-report-settings", json={"booking_url": "javascript:alert(1)"})
    assert r.status_code == 422


def test_preview_renders_pdf(client):
    client.post("/api/cyber2027/pdf-report-settings", json={"advisor_name": "Preview Tester"})
    r = client.get("/api/cyber2027/pdf-report-preview?variant=high")
    assert r.status_code == 200
    assert r.content[:5] == b"%PDF-"
    assert "noindex" in r.headers.get("x-robots-tag", "")


def test_settings_do_not_leak_secrets(client):
    client.post("/api/cyber2027/pdf-report-settings", json={"advisor_name": "Leak Check"})
    got = client.get("/api/cyber2027/pdf-report-settings").json()
    import json
    blob = json.dumps(got)
    assert "password" not in blob.lower() and "secret" not in blob.lower()
