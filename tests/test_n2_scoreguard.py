import json
import os
import sqlite3
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.fleetscore.routes as routes
import app.fleetscore.policy as policy

ORIGIN = "https://score.example.com"
HOST = "score.example.com"
CONSENT = routes.CONSENT
DOMAIN_A = "alpha-check.com"
DOMAIN_B = "bravo-check.com"


def _settings(tmp_path):
    return routes.Settings(
        origin=ORIGIN,
        site_key="site_key_1234567890",
        secret="secret_1234567890",
        salt="salt_1234567890_salt_1234567890__",
        database=str(tmp_path / "score.db"),
    )


def _make_env(tmp_path, monkeypatch, *, verify_result=True, score_result=None):
    cfg = _settings(tmp_path)
    monkeypatch.setattr(routes, "load_settings", lambda: cfg)

    async def fake_verified(*a, **k):
        return verify_result

    async def fake_score(domain):
        if score_result is not None:
            return score_result
        return {"domain": domain, "score": 50, "all": []}

    monkeypatch.setattr(routes, "verified", fake_verified)
    monkeypatch.setattr(policy, "score", fake_score)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app, base_url=ORIGIN)
    return client, cfg


def _post(client, path, body, origin=ORIGIN, host=HOST, content_type="application/json", cookies=None):
    headers = {"Origin": origin, "Host": host, "Content-Type": content_type}
    kwargs = {"content": json.dumps(body), "headers": headers}
    if cookies is not None:
        # explicit cookie set (including empty dict) - isolate from client jar
        old = dict(client.cookies)
        client.cookies.clear()
        for k, v in cookies.items():
            client.cookies.set(k, v)
        try:
            return client.post(path, **kwargs)
        finally:
            client.cookies.clear()
            for k, v in old.items():
                client.cookies.set(k, v)
    return client.post(path, **kwargs)


def _prepare(client, domain=DOMAIN_A, consent=True, version=CONSENT):
    return _post(client, "/score/api/prepare", {"domain": domain, "consent": consent, "consentVersion": version})


def _check(client, domain, token, ref, cookies, consent=True, version=CONSENT):
    body = {"domain": domain, "consent": consent, "consentVersion": version, "token": token, "ref": ref}
    return _post(client, "/score/api/check", body, cookies=cookies)


def _issue_challenge(client, domain=DOMAIN_A):
    r = _prepare(client, domain)
    assert r.status_code == 200, r.text
    data = r.json()
    cookie = client.cookies.get(routes.COOKIE)
    assert cookie
    return data["ref"], cookie, data


def _valid_token(n=40):
    return "A" * n


# --- challenge issuance basics ---

def test_prepare_issues_challenge_and_sets_cookie(tmp_path, monkeypatch):
    client, cfg = _make_env(tmp_path, monkeypatch)
    r = _prepare(client, DOMAIN_A)
    assert r.status_code == 200
    j = r.json()
    assert j["action"] == routes.ACTION
    assert j["siteKey"] == "site_key_1234567890"
    assert len(j["ref"]) == 32
    assert routes.COOKIE in r.cookies
    conn = sqlite3.connect(cfg.database)
    row = conn.execute("SELECT ref, binding, expires FROM challenge WHERE ref=?", (j["ref"],)).fetchone()
    conn.close()
    assert row is not None
    assert row[2] > int(time.time())


def test_prepare_requires_exact_origin_wrong_origin_rejected(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    r = _post(client, "/score/api/prepare", {"domain": DOMAIN_A, "consent": True, "consentVersion": CONSENT}, origin="https://evil.com")
    assert r.status_code == 403
    # missing origin
    headers = {"Host": HOST, "Content-Type": "application/json"}
    r = client.post("/score/api/prepare", content=json.dumps({"domain": DOMAIN_A, "consent": True, "consentVersion": CONSENT}), headers=headers)
    assert r.status_code == 403


def test_get_score_page_enforces_exact_host(tmp_path, monkeypatch):
    """_host_ok is applied on GET /score page (per-route), not on /prepare POST."""
    client, _ = _make_env(tmp_path, monkeypatch)
    r = client.get("/score", headers={"Host": HOST})
    assert r.status_code == 200
    r = client.get("/score", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


def test_prepare_rejects_bad_content_type_and_shape(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    r = _post(client, "/score/api/prepare", {"domain": DOMAIN_A, "consent": True, "consentVersion": CONSENT}, content_type="text/plain")
    assert r.status_code == 415
    body = {"domain": DOMAIN_A, "consent": True, "consentVersion": CONSENT, "x": 1}
    r = _post(client, "/score/api/prepare", body)
    assert r.status_code == 400
    r = _post(client, "/score/api/prepare", {"domain": DOMAIN_A, "consent": True})
    assert r.status_code == 400
    r = client.post("/score/api/prepare", content=json.dumps([1, 2]), headers={"Origin": ORIGIN, "Host": HOST, "Content-Type": "application/json"})
    assert r.status_code == 400


# --- consent binding ---

def test_prepare_rejects_consent_false_wrong_version_or_wrong_type(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    r = _prepare(client, DOMAIN_A, consent=False, version=CONSENT)
    assert r.status_code == 403
    r = _prepare(client, DOMAIN_A, consent=True, version="domain-policy-1.0")
    assert r.status_code == 403
    r = _prepare(client, DOMAIN_A, consent="true", version=CONSENT)
    assert r.status_code == 403
    r = _prepare(client, DOMAIN_A, consent=1, version=CONSENT)
    assert r.status_code == 403


def test_check_rejects_consent_version_drift_even_with_valid_challenge(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    # drifted consent version rejected by _validated before consume
    r = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie}, consent=True, version="domain-policy-9.9")
    assert r.status_code == 403
    # challenge must remain usable because drift was rejected before consume
    r2 = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie}, consent=True, version=CONSENT)
    assert r2.status_code == 200


# --- one-shot / reuse ---

def test_challenge_is_one_shot_reuse_rejected(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    r1 = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r1.status_code == 200
    r2 = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r2.status_code == 403
    assert r2.json()["detail"] == routes.DENIED


def test_same_turnstile_token_reuse_rejected_even_with_new_challenge(tmp_path, monkeypatch):
    """used table keyed by token digest globally; token replay blocked across challenges."""
    client, _ = _make_env(tmp_path, monkeypatch)
    tok = _valid_token(50)
    ref1, cookie1, _ = _issue_challenge(client, DOMAIN_A)
    r1 = _check(client, DOMAIN_A, tok, ref1, {routes.COOKIE: cookie1})
    assert r1.status_code == 200
    client.cookies.clear()
    ref2, cookie2, _ = _issue_challenge(client, DOMAIN_B)
    r2 = _check(client, DOMAIN_B, tok, ref2, {routes.COOKIE: cookie2})
    assert r2.status_code == 403
    assert r2.json()["detail"] == routes.DENIED


# --- domain binding (challenge for A used for B) ---

def test_challenge_bound_to_domain_cannot_check_other_domain(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    r = _check(client, DOMAIN_B, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r.status_code == 403
    assert r.json()["detail"] == routes.DENIED
    # original domain still works (binding mismatch rejected before consume)
    r2 = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r2.status_code == 200


# --- malformed / oversized ---

def test_malformed_token_or_ref_shape_rejected(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    r = _check(client, DOMAIN_A, "bad token with space", ref, {routes.COOKIE: cookie})
    assert r.status_code == 403
    r = _check(client, DOMAIN_A, "A" * 2049, ref, {routes.COOKIE: cookie})
    assert r.status_code == 403
    r = _check(client, DOMAIN_A, _valid_token(), "short", {routes.COOKIE: cookie})
    assert r.status_code == 403
    r = _check(client, DOMAIN_A, _valid_token(), "!" * 32, {routes.COOKIE: cookie})
    assert r.status_code == 403
    body = {"domain": DOMAIN_A, "consent": True, "consentVersion": CONSENT, "token": 123, "ref": ref}
    r = _post(client, "/score/api/check", body, cookies={routes.COOKIE: cookie})
    assert r.status_code == 403
    # challenge should still be consumable after shape rejections (consume not reached)
    r_ok = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r_ok.status_code == 200


def test_oversized_body_rejected(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    big = "A" * 5000
    body = {"domain": DOMAIN_A, "consent": True, "consentVersion": CONSENT, "pad": big}
    r = _post(client, "/score/api/prepare", body)
    assert r.status_code == 413


def test_malformed_json_and_types_rejected(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    headers = {"Origin": ORIGIN, "Host": HOST, "Content-Type": "application/json"}
    r = client.post("/score/api/prepare", content=b"{not json", headers=headers)
    assert r.status_code == 400
    r = client.post("/score/api/prepare", content=json.dumps({"domain": ["x.com"], "consent": True, "consentVersion": CONSENT}), headers=headers)
    assert r.status_code == 400
    r = client.post("/score/api/prepare", content=b"null", headers=headers)
    assert r.status_code == 400


# --- expired challenge / bucket ---

def test_expired_challenge_rejected(tmp_path, monkeypatch):
    client, cfg = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    conn = sqlite3.connect(cfg.database)
    conn.execute("UPDATE challenge SET expires=?", (int(time.time()) - 5,))
    conn.commit()
    conn.close()
    r = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r.status_code == 403
    assert r.json()["detail"] == routes.DENIED


def test_expired_limit_bucket_does_not_block(tmp_path, monkeypatch):
    """Expired limit buckets are purged on throttle(); they must not cause false 429."""
    client, cfg = _make_env(tmp_path, monkeypatch)
    conn = sqlite3.connect(cfg.database)
    conn.execute("CREATE TABLE IF NOT EXISTS limits(bucket TEXT PRIMARY KEY, hits INTEGER NOT NULL, expires INTEGER NOT NULL)")
    conn.execute("INSERT OR REPLACE INTO limits(bucket,hits,expires) VALUES(?,?,?)", ("stale", 999, int(time.time()) - 10))
    conn.commit()
    conn.close()
    r = _prepare(client, DOMAIN_A)
    assert r.status_code == 200


# --- rate limit buckets ---

def test_prepare_rate_limited_per_client(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    codes = []
    # 10 challenge creations per 600s per client; 11th should be 429
    for i in range(12):
        codes.append(_prepare(client, f"rate{i}-ok.com").status_code)
    assert codes.count(200) == 10
    assert codes.count(429) == 2


# --- race: concurrent use of one challenge ---

def test_concurrent_single_use_challenge_race(tmp_path, monkeypatch):
    """Two concurrent check attempts for the same challenge must yield at most one success."""
    client, _ = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    results = []

    def worker(tok):
        r = _check(client, DOMAIN_A, tok, ref, {routes.COOKIE: cookie})
        results.append(r.status_code)

    t1 = threading.Thread(target=worker, args=("T" * 40,))
    t2 = threading.Thread(target=worker, args=("U" * 40,))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sorted(results) in ([200, 403], [403, 403])
    assert results.count(200) <= 1


# --- no enumeration oracle ---

def test_no_domain_enumeration_oracle_on_check_errors(tmp_path, monkeypatch):
    """Bad ref / wrong domain / wrong cookie return same generic DENIED (no assessed-vs-not oracle)."""
    client, _ = _make_env(tmp_path, monkeypatch)
    r1 = _check(client, "never-assessed.com", _valid_token(), "A" * 32, {routes.COOKIE: "bogus"})
    ref, cookie, _ = _issue_challenge(client, "assessed.com")
    r2 = _check(client, "never-assessed.com", _valid_token(), ref, {routes.COOKIE: cookie})
    r3 = _check(client, "assessed.com", _valid_token(), ref, {routes.COOKIE: "wrongcookievalue"})
    assert r1.status_code == 403
    assert r2.status_code == 403
    assert r3.status_code == 403
    assert r1.json()["detail"] == routes.DENIED
    assert r2.json()["detail"] == routes.DENIED
    assert r3.json()["detail"] == routes.DENIED


def test_check_missing_cookie_denied(tmp_path, monkeypatch):
    client, _ = _make_env(tmp_path, monkeypatch)
    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    r = _check(client, DOMAIN_A, _valid_token(), ref, cookies={})
    assert r.status_code == 403
    assert r.json()["detail"] == routes.DENIED


def test_verified_false_rejects_and_consumes_challenge(tmp_path, monkeypatch):
    """Turnstile verify failure returns 403 DENIED. Challenge is consumed before verify (anti-replay),
    so the same ref cannot be retried even with a valid token."""
    cfg = _settings(tmp_path)
    monkeypatch.setattr(routes, "load_settings", lambda: cfg)

    async def fake_verified(*a, **k):
        return False

    async def fake_score(domain):
        return {"domain": domain, "score": 50, "all": []}

    monkeypatch.setattr(routes, "verified", fake_verified)
    monkeypatch.setattr(policy, "score", fake_score)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app, base_url=ORIGIN)

    ref, cookie, _ = _issue_challenge(client, DOMAIN_A)
    r = _check(client, DOMAIN_A, _valid_token(), ref, {routes.COOKIE: cookie})
    assert r.status_code == 403
    assert r.json()["detail"] == routes.DENIED
    # challenge consumed already - cannot retry with same ref
    r2 = _check(client, DOMAIN_A, _valid_token(41), ref, {routes.COOKIE: cookie})
    assert r2.status_code == 403
    assert r2.json()["detail"] == routes.DENIED
