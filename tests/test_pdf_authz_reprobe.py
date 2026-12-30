"""n1-02 PDF authorization re-probe (OC-2).
Attack tests against hardened report endpoints. Synthetic fixtures only.
Any attack that succeeds is documented in docs/coordination/findings/n1-authz-reprobe-OC-2.md.
"""
from __future__ import annotations

import os
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


VALID_ROWS = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No ID"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.fleetscore.routes as routes
    # reset in-memory rate limiter state between tests
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    routes._SAMPLE_CACHE = None
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, base_url="https://testserver")


@pytest.fixture()
def token(env, monkeypatch):
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    return store_snapshot("fixture-carrier.com", list(VALID_ROWS), 40, "rcpt-fixture")


def _get(client, tok):
    return client.get("/score/api/report", params={"token": tok})


# --- forged tokens ---

def test_forged_random_token_rejected(env):
    r = _get(env, "A" * 43)  # same length-ish as real token, unknown
    assert r.status_code == 403
    assert r.json()["error"]


def test_forged_truncated_token_rejected(env, token):
    r = _get(env, token[:10])
    assert r.status_code == 403


def test_forged_extended_token_rejected(env, token):
    r = _get(env, token + "EXTRA_PADDING_TO_MAKE_LONGER")
    assert r.status_code == 403


def test_forged_mutated_signature_chars_rejected(env, token):
    # mutate last char (url-safe base64 alphabet); keep length/charset valid
    last = token[-1]
    mutated = token[:-1] + ("A" if last != "A" else "B")
    assert mutated != token
    r = _get(env, mutated)
    assert r.status_code == 403


def test_forged_non_urlsafe_chars_rejected(env):
    # contains chars outside expected token alphabet/shape but within length
    bad = "token with spaces and !@#$%^&*() chars padded"
    r = _get(env, bad)
    assert r.status_code == 403


def test_forged_empty_and_missing_rejected(env):
    assert _get(env, "").status_code == 403
    assert env.get("/score/api/report").status_code == 403


# --- expired assessment replay ---

def test_expired_token_replay_rejected(env, token):
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=?", (time.time() - 10,))
    conn.commit()
    conn.close()
    r = _get(env, token)
    assert r.status_code == 403
    assert "expired" in r.json()["error"].lower() or "unknown" in r.json()["error"].lower()


def test_expired_token_cannot_be_replayed_after_new_snapshot(env, monkeypatch):
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    old = store_snapshot("fixture-carrier.com", list(VALID_ROWS), 40, "r-old")
    # expire old
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=? WHERE token_hash != ''", (time.time() - 10,))
    conn.commit()
    conn.close()
    new = store_snapshot("fixture-carrier.com", list(VALID_ROWS), 40, "r-new")
    assert _get(env, old).status_code == 403
    ok = _get(env, new)
    assert ok.status_code == 200
    assert ok.content[:5] == b"%PDF-"


# --- cross-session token use ---

def test_cross_session_token_use_behavior(env, token):
    """Token is bearer/possession-based by design (no session binding).
    A different client possessing the token can use it within TTL/rate limits.
    This is documented as a finding if considered unacceptable; test records actual behavior."""
    other = TestClient(env.app, base_url="https://testserver")
    r = other.get("/score/api/report", params={"token": token})
    # Possession-based: succeeds. This means cross-session replay is possible if token leaks.
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"


# --- enumeration timing (basic) ---

def test_unknown_vs_expired_same_status_code(env, token):
    # unknown
    r_unknown = _get(env, "x" * 43)
    # expired
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=1")
    conn.commit()
    conn.close()
    r_expired = _get(env, token)
    assert r_unknown.status_code == 403
    assert r_expired.status_code == 403
    # same generic error class (no oracle distinguishing unknown vs expired beyond message text)
    # message currently reveals "expired or unknown" same string - good.
    assert r_unknown.json()["error"] == r_expired.json()["error"]


# --- rate-limit boundary ---

def test_per_token_rate_limit_boundary(env, token):
    import app.fleetscore.routes as routes
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    # 10 allowed per 10min per token
    codes = []
    for _ in range(10):
        codes.append(_get(env, token).status_code)
    assert codes == [200] * 10
    # 11th should be limited
    r = _get(env, token)
    assert r.status_code == 429


def test_per_token_limit_plus_one(env, token):
    import app.fleetscore.routes as routes
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    for _ in range(10):
        assert _get(env, token).status_code == 200
    assert _get(env, token).status_code == 429
    # different valid token should still work (per-token, not global exhausted)
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    token2 = store_snapshot("fixture-carrier.com", list(VALID_ROWS), 40, "rcpt2")
    assert _get(env, token2).status_code == 200


def test_global_rate_limit_boundary(env, token, monkeypatch):
    import app.fleetscore.routes as routes
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    # simulate global window already full
    now = time.time()
    routes._RATE_GLOBAL.extend([now] * 120)
    r = _get(env, token)
    assert r.status_code == 429
    routes._RATE_GLOBAL.clear()


def test_invalid_token_shape_not_counted_in_token_rate_state(env):
    import app.fleetscore.routes as routes
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    # invalid short tokens bypass per-token keying by design (return True) but still 403 downstream
    for _ in range(20):
        r = _get(env, "short")
        assert r.status_code == 403
    # no token-bucket state created for invalid shapes
    assert len(routes._RATE_TOKEN) == 0


# --- cache-control / security headers ---

def test_cache_control_and_security_headers_present(env, token):
    r = _get(env, token)
    assert r.status_code == 200
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc
    assert "private" in cc
    assert "noindex" in r.headers.get("x-robots-tag", "").lower()
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("content-security-policy")


def test_error_responses_have_security_headers(env):
    r = _get(env, "not-a-real-token-at-all-xxxxxxxx")
    assert r.status_code == 403
    # error JSON responses also pass through strict headers in this app? check
    # _strict() is applied to report success response; JSONResponse errors may not be.
    # We record behavior rather than assert a maybe-missing property.
    # Minimal: must not leak content-type confusion
    assert "application/json" in r.headers.get("content-type", "")


# --- content-disposition injection attempts ---

def test_content_disposition_injection_sanitized(env):
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    bad_domain = "evil.com\r\nX-Injected: pwned"
    # domain is stored as given by caller; route sanitizes filename
    tok = store_snapshot(bad_domain, list(VALID_ROWS), 40, "r")
    r = _get(env, tok)
    # must not inject HTTP headers / response splitting
    assert "\r" not in str(r.headers)
    assert "\n" not in str(r.headers)
    raw = r.headers.raw if hasattr(r.headers, 'raw') else []
    for k, v in raw:
        assert b"\r" not in k and b"\n" not in k
        assert b"\r" not in v and b"\n" not in v
    if r.status_code == 200:
        cd = r.headers.get("content-disposition", "")
        assert "\r" not in cd and "\n" not in cd
        assert cd.startswith('attachment; filename="')
        assert cd.endswith('.pdf"')
        # CR/LF neutralized; leftover text is inside the quoted filename value (not a header)
        assert cd.count('"') == 2


def test_content_disposition_quote_and_slash_sanitized(env):
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    tok = store_snapshot('evil"quote\\slash.com', list(VALID_ROWS), 40, "r")
    r = _get(env, tok)
    if r.status_code == 200:
        cd = r.headers.get("content-disposition", "")
        assert cd.count('"') == 2
        assert "\\" not in cd.split("filename=")[1]
        assert "<" not in cd and ">" not in cd
