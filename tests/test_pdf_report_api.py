"""Report endpoint security: feature flag, snapshot binding, expiry, forgery
resistance, no client-supplied scores, metrics recording, noindex headers."""
import os
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.fleetscore.routes as routes
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, base_url="https://testserver")


@pytest.fixture()
def token(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", os.environ.get("SCORE_DB", str(tmp_path / "score.db")))
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    return store_snapshot("fixture-carrier.com", [
        {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
        {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail"},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": "No ID"},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
        {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
    ], 40, "rcpt-fixture")


def test_report_renders_from_stored_snapshot(env, token):
    r = env.get("/score/api/report", params={"token": token})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:5] == b"%PDF-"
    assert "noindex" in r.headers.get("x-robots-tag", "")
    assert "no-store" in r.headers.get("cache-control", "")
    cd = r.headers.get("content-disposition", "")
    assert "Cybersecurity_Assessment_fixture-carrier.com_" in cd and cd.endswith('.pdf"')


def test_forged_or_missing_token_rejected(env):
    assert env.get("/score/api/report", params={"token": "forged-never-issued-token-xx"}).status_code == 403
    assert env.get("/score/api/report").status_code == 403
    assert env.get("/score/api/report", params={"token": ""}).status_code == 403


def test_expired_token_rejected(env, token, monkeypatch):
    import sqlite3
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    conn.execute("UPDATE report_snapshot SET expires=1")
    conn.commit()
    conn.close()
    assert env.get("/score/api/report", params={"token": token}).status_code == 403


def test_feature_flag_off_hides_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "s.db"))
    monkeypatch.delenv("PDF_ENGINE", raising=False)
    import app.fleetscore.routes as routes
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app)
    assert c.get("/score/api/report", params={"token": "x" * 40}).status_code == 404
    assert c.get("/score/api/sample-report").status_code == 404


def test_sample_report_public_and_synthetic(env):
    r = env.get("/score/api/sample-report")
    assert r.status_code == 200 and r.content[:5] == b"%PDF-"
    assert b"%PDF-" in r.content
    from io import BytesIO
    from pypdf import PdfReader
    text = PdfReader(BytesIO(r.content)).pages[0].extract_text()
    assert "SAMPLE" in text
    assert "sample-greatlakes-hauling" in text


def test_metrics_recorded(env, token):
    env.get("/score/api/report", params={"token": token})
    import sqlite3
    conn = sqlite3.connect(os.environ["SCORE_DB"])
    rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    conn.close()
    assert rows.get("report_requests", 0) >= 1
    assert rows.get("reports_generated", 0) >= 1


def test_filename_sanitized(env, tmp_path, monkeypatch):
    from app.fleetscore.pdfreport.snapshots import store_snapshot
    tok = store_snapshot("evil domain!<script>.com", [
        {"title": "DMARC", "value": 0, "max": 35, "status": "x"},
        {"title": "SPF", "value": 0, "max": 25, "status": "x"},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": "x"},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": "x"},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": "x"},
        {"title": "Certificate policy", "value": 0, "max": 10, "status": "x"},
    ], 0, "r")
    r = env.get("/score/api/report", params={"token": tok})
    cd = r.headers.get("content-disposition", "")
    # injection vectors: angle brackets, quotes, backslashes, CR/LF must never survive
    for bad in ("<", ">", "\\", "\r", "\n"):
        assert bad not in cd
    assert "evil_domain" in cd
    assert cd.count('"') == 2  # exactly the quoting pair of the filename parameter


def test_client_can_never_supply_score(env):
    """There is no endpoint accepting score/findings input — verify the surface has
    no such route by attempting obvious forgery paths."""
    r = env.post("/score/api/report", json={"score": 100, "domain": "forged.com"})
    assert r.status_code in (404, 405, 422)


def test_per_token_rate_limit(env, token):
    import app.fleetscore.routes as routes
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    codes = [env.get("/score/api/report", params={"token": token}).status_code for _ in range(12)]
    assert 429 in codes, codes
    assert codes.count(200) <= 10


def test_global_rate_limit(env, token):
    import app.fleetscore.routes as routes
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    routes._RATE_GLOBAL.extend([__import__("time").time()] * 120)
    assert env.get("/score/api/report", params={"token": token}).status_code == 429
    routes._RATE_GLOBAL.clear()
