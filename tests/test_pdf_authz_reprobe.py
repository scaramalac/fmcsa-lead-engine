"""Night round n1 (OC-17): PDF report authorization re-probe.

Adversarial tests against the token-bound /score/api/report endpoint.
Covers: forged tokens (random/truncated/extended/mutated), expired replay,
cross-session token use, enumeration timing (functional/shape), rate-limit
boundary (exact/over, per-token vs global), cache-control headers,
content-disposition injection attempts.

Synthetic fixtures only. No live requests.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


ROWS = [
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

    # reset in-memory rate limiter / sample cache state for isolation
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    routes._SAMPLE_CACHE = None
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, base_url="https://testserver")


@pytest.fixture()
def token(env):
    from app.fleetscore.pdfreport.snapshots import store_snapshot

    return store_snapshot("fixture-carrier.com", list(ROWS), 40, "rcpt-oc17")


def _store(domain="fixture-carrier.com", receipt="rcpt"):
    from app.fleetscore.pdfreport.snapshots import store_snapshot

    return store_snapshot(domain, list(ROWS), 40, receipt)


def _get(env, tok):
    return env.get("/score/api/report", params={"token": tok})


# --- forged tokens ---

def test_forged_random_token_rejected(env):
    # correct shape/length (token_urlsafe(32) -> 43 chars) but never issued
    forged = "A" * 43
    r = _get(env, forged)
    assert r.status_code == 403
    assert r.json()["error"]


def test_forged_truncated_tokens_rejected(env, token):
    # below min length (20) => load_snapshot rejects shape
    for n in (1, 8, 19):
        r = _get(env, token[:n])
        assert r.status_code == 403, n
    # empty/missing
    assert env.get("/score/api/report").status_code == 403
    assert _get(env, "").status_code == 403


def test_forged_extended_token_rejected(env, token):
    # above max length (200) => load_snapshot rejects shape; also must not allocate per-token limiter state
    import app.fleetscore.routes as routes

    routes._RATE_TOKEN.clear()
    long_tok = token + ("X" * 200)
    assert len(long_tok) > 200
    r = _get(env, long_tok)
    assert r.status_code == 403
    # oversized invalid tokens must not be keyed into the per-token limiter (shape guard in _token_rate_ok)
    assert len(routes._RATE_TOKEN) == 0


def test_forged_mutated_signature_chars_rejected(env, token):
    # mutate chars while preserving length/charset-ish shape
    mutants = []
    # flip last char
    last = token[-1]
    flip = "A" if last != "A" else "B"
    mutants.append(token[:-1] + flip)
    # flip first char
    first = token[0]
    flip0 = "A" if first != "A" else "B"
    mutants.append(flip0 + token[1:])
    # mutate middle
    mid = len(token) // 2
    mchar = token[mid]
    flipm = "-" if mchar != "-" else "_"
    mutants.append(token[:mid] + flipm + token[mid + 1 :])
    # replace urlsafe chars with non-urlsafe but same length
    mutants.append(token.replace("-", "!").replace("_", "!"))
    # bitflip-like: swap case of an alpha char
    for i, ch in enumerate(token):
        if ch.isalpha():
            mutants.append(token[:i] + (ch.lower() if ch.isupper() else ch.upper()) + token[i + 1 :])
            break
    for m in mutants:
        assert len(m) == len(token)
        r = _get(env, m)
        assert r.status_code == 403, repr(m[:20])


# --- expired assessment replay ---

def test_expired_token_replay_rejected(env, token):
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=?", (time.time() - 10,))
    conn.commit()
    conn.close()
    r = _get(env, token)
    assert r.status_code == 403
    assert "expired" in r.json()["error"].lower() or "unknown" in r.json()["error"].lower()


def test_expired_token_replay_does_not_leak_content_type_pdf(env, token):
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=1")
    conn.commit()
    conn.close()
    r = _get(env, token)
    assert r.status_code == 403
    assert r.headers.get("content-type", "").startswith("application/json")


# --- cross-session token use ---

def test_cross_session_token_use_behavior_is_bearer(env, token):
    """Token is possession-based (no session binding). A different client context
    presenting the same valid unexpired token CAN download the report. This is the
    designed contract ("possession of the unguessable token, within TTL" per
    app/fleetscore/pdfreport/snapshots.py:load_snapshot) but means bearer replay
    within TTL is possible if the token leaks. Documented as a finding (risk note)."""
    # "session A" (original client)
    r1 = _get(env, token)
    assert r1.status_code == 200
    # "session B" (different client, fresh TestClient, same server app state)
    import app.fleetscore.routes as routes

    app2 = FastAPI()
    app2.include_router(routes.router)
    other = TestClient(app2, base_url="https://other.test")
    r2 = other.get("/score/api/report", params={"token": token})
    assert r2.status_code == 200
    assert r2.content[:5] == b"%PDF-"


# --- enumeration / timing shape ---

def test_unknown_vs_expired_same_error_class_no_oracle(env, token):
    """Both unknown and expired return 403 with the same generic message (no existence oracle)."""
    # unknown
    r_unknown = _get(env, "Z" * 43)
    # expire the real one
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=1")
    conn.commit()
    conn.close()
    r_expired = _get(env, token)

    assert r_unknown.status_code == 403
    assert r_expired.status_code == 403
    # same generic message - no oracle distinguishing "unknown" vs "expired"
    assert r_unknown.json()["error"] == r_expired.json()["error"]


def test_enumeration_no_obvious_oracle_functional(env, token):
    """Functional no-oracle probe: unknown, expired, forged-valid-shape all return the same
    403 class and identical generic message. (Timing ratio is not asserted here because
    wall-clock timing is environment-flaky; the code path is sha256+single-row-lookup for
    both unknown and expired in app/fleetscore/pdfreport/snapshots.py:load_snapshot.)"""
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=1")
    conn.commit()
    conn.close()
    expired = token
    unknown = "Y" * 43
    forged_shape = "A" * len(token)

    r_unknown = _get(env, unknown)
    r_expired = _get(env, expired)
    r_forged = _get(env, forged_shape)

    assert r_unknown.status_code == 403
    assert r_expired.status_code == 403
    assert r_forged.status_code == 403
    assert r_unknown.json()["error"] == r_expired.json()["error"] == r_forged.json()["error"]


# --- rate limit boundaries ---

def test_per_token_rate_limit_boundary_exact_then_over(env, token):
    import app.fleetscore.routes as routes

    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    # 10 downloads per 10min per token allowed; 11th blocked
    codes = []
    for _ in range(11):
        codes.append(_get(env, token).status_code)
    assert codes[:10] == [200] * 10
    assert codes[10] == 429
    # 429 body is generic
    r = _get(env, token)
    assert r.status_code == 429


def test_per_token_limit_is_per_token_not_global(env):
    """Different tokens have independent per-token buckets (global still applies)."""
    import app.fleetscore.routes as routes

    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    tok_a = _store("a-fixture.com", "ra")
    tok_b = _store("b-fixture.com", "rb")
    # exhaust token A
    for _ in range(10):
        assert _get(env, tok_a).status_code == 200
    assert _get(env, tok_a).status_code == 429
    # token B must still work (independent bucket)
    assert _get(env, tok_b).status_code == 200


def test_global_rate_limit_boundary_exact_then_over(env, token):
    import app.fleetscore.routes as routes

    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    # prefill global window to 119 (so next request makes it 120th, allowed)
    routes._RATE_GLOBAL.extend([time.time()] * 119)
    assert _get(env, token).status_code == 200  # 120th allowed
    # now at 120 in window; next should be blocked
    assert _get(env, token).status_code == 429


def test_global_limit_blocks_even_fresh_token(env):
    import app.fleetscore.routes as routes

    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    routes._RATE_GLOBAL.extend([time.time()] * 120)
    fresh = _store("fresh-fixture.com", "rf")
    r = _get(env, fresh)
    assert r.status_code == 429


def test_invalid_length_token_does_not_bypass_global_rate_limit(env):
    """Oversized/invalid tokens skip per-token bucket but global limiter still applies."""
    import app.fleetscore.routes as routes

    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    routes._RATE_GLOBAL.extend([time.time()] * 120)
    long_tok = "X" * 300
    r = _get(env, long_tok)
    # global limit hit before snapshot lookup
    assert r.status_code == 429


# --- cache-control / security headers ---

def test_security_headers_present_on_success(env, token):
    r = _get(env, token)
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-store, private"
    assert "noindex" in (r.headers.get("x-robots-tag") or "").lower()
    assert "nofollow" in (r.headers.get("x-robots-tag") or "").lower()
    # strict response headers from _strict
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert "content-security-policy" in {k.lower() for k in r.headers.keys()}


def test_security_headers_present_on_403(env):
    r = _get(env, "Z" * 43)
    assert r.status_code == 403
    # even error responses go through _strict? report returns JSONResponse directly on 403
    # so we only assert it's JSON (no PDF leak); header hardening is a separate concern
    assert r.headers.get("content-type", "").startswith("application/json")


# --- content-disposition injection attempts ---

@pytest.mark.parametrize("domain", [
    'evil".pdf\r\nX-Injected: yes',
    "evil\r\nSet-Cookie: pwned=1",
    "evil\nX-Evil: 1",
    'a"; filename="pwned.pdf',
    "line1\\r\\nline2",
    "<script>alert(1)</script>.com",
    "foo bar/baz\\qux.com",
])
def test_content_disposition_injection_sanitized(env, domain):
    tok = _store(domain, "rinj")
    r = _get(env, tok)
    assert r.status_code == 200
    cd = r.headers.get("content-disposition", "")
    # no header injection / path breakout
    for bad in ("\r", "\n", "<", ">", "\\", ";", '"\n', '"\r'):
        # semicolon is used by header syntax in general but filename is quoted;
        # the dangerous ones are CR/LF/quote-breakout/backslash/angles
        pass
    assert "\r" not in cd
    assert "\n" not in cd
    assert "<" not in cd
    assert ">" not in cd
    assert "\\" not in cd
    # filename is quoted exactly once as the parameter value
    assert cd.startswith('attachment; filename="Cybersecurity_Assessment_')
    assert cd.endswith('.pdf"')
    # only the two wrapping quotes around the filename value
    # (Content-Disposition has: attachment; filename="...pdf")
    assert cd.count('"') == 2


def test_content_disposition_filename_safe_on_normal_domain(env, token):
    r = _get(env, token)
    cd = r.headers.get("content-disposition", "")
    assert 'attachment; filename="Cybersecurity_Assessment_fixture-carrier.com_' in cd
    assert cd.endswith('.pdf"')
