"""Regression: /score and /book are PUBLIC surfaces for anonymous prospects — the
deployment auth gate must never redirect them to login, while the operator app
stays protected. Found in production deploy #39 (302 -> /auth/login)."""
import os
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def gated_client(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_SESSION_SECRET", "test-session-secret-key-material-32b")
    for k in ("SCORE_ORIGIN", "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET", "SCORE_LIMIT_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    import app.main as main  # middleware reads auth_configured() per-request — env monkeypatch suffices
    return TestClient(main.app, base_url="https://testserver", follow_redirects=False)


def test_score_landing_public_when_auth_enabled(gated_client):
    r = gated_client.get("/score")
    assert r.status_code == 200, f"score must be public, got {r.status_code}"
    assert "text/html" in r.headers["content-type"]


def test_book_landing_public_when_auth_enabled(gated_client):
    r = gated_client.get("/book")
    assert r.status_code == 200, f"book must be public, got {r.status_code}"


def test_score_api_not_login_gated(gated_client):
    """API must reach its own logic (503 unconfigured), never a login wall."""
    r = gated_client.post("/score/api/prepare", json={"domain": "x.com", "consent": True, "consentVersion": "domain-policy-2.0"})
    assert r.status_code == 503, f"expected honest 503, got {r.status_code} — login gate or worse"


def test_book_api_not_login_gated(gated_client):
    r = gated_client.post("/book/api/session", json={})
    assert r.status_code in (200, 503), f"expected session or honest 503, got {r.status_code}"


def test_operator_app_still_gated(gated_client):
    r = gated_client.get("/")
    assert r.status_code == 302 and "/auth/login" in r.headers["location"], "operator surface must stay protected"
    r2 = gated_client.get("/api/outreach/campaigns")
    assert r2.status_code in (401, 302), "operator API must stay protected"


def test_score_assets_public(gated_client):
    r = gated_client.get("/score/assets/score.js")
    assert r.status_code == 200
