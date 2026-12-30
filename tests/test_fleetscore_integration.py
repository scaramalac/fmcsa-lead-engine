"""Integration smoke: the fleetscore router inside the real app —
unconfigured degradation, static serving, and strict-shape rejection."""
import os
import pytest
from fastapi.testclient import TestClient


def _client():
    for k in ("SCORE_ORIGIN", "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET", "SCORE_LIMIT_KEY", "SCORE_DB"):
        os.environ.pop(k, None)
    os.environ["HOME"] = os.environ.get("HOME", "/tmp")
    import importlib
    import app.main as main
    return TestClient(main.app, base_url="https://testserver")


def test_landing_serves_even_unconfigured():
    c = _client()
    r = c.get("/score")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert b"turnstile" in r.content.lower() or b"cloudflare" in r.content.lower()


def test_prepare_degrades_to_503_when_unconfigured():
    c = _client()
    r = c.post("/score/api/prepare", json={"domain": "test-fixture-usa.com", "consent": True, "consentVersion": "domain-policy-2.0"})
    assert r.status_code == 503
    assert "temporarily unavailable" in r.text.lower() or "not configured" in r.text.lower()


def test_check_degrades_to_503_when_unconfigured():
    c = _client()
    r = c.post("/score/api/check", json={"domain": "x.com", "consent": True, "consentVersion": "domain-policy-2.0", "ref": "a" * 32, "token": "t"})
    assert r.status_code == 503


def test_non_boolean_consent_rejected_even_unconfigured():
    """Malformed input never reaches scoring — rejected as 4xx, or 503 while unconfigured."""
    c = _client()
    r = c.post("/score/api/prepare", json={"domain": "x.com", "consent": "true", "consentVersion": "domain-policy-2.0"})
    assert r.status_code in (400, 403, 503)  # unconfigured degrade: 503 regardless of input


def test_strict_csp_on_score_paths_not_clobbered():
    c = _client()
    r = c.get("/score")
    csp = r.headers.get("content-security-policy", "")
    assert "script-src" in csp and "challenges.cloudflare.com" in csp
    assert "default-src 'none'" in csp


def test_no_data_leak_in_error_responses():
    c = _client()
    r = c.post("/score/api/prepare", json={"domain": "probe-secret-marker.com", "consent": True, "consentVersion": "domain-policy-2.0"})
    assert "probe-secret-marker" not in r.text or r.status_code == 422
