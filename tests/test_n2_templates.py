"""n2 template selection: standard/compact variants, settings validation, routing."""
from __future__ import annotations

import io
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader


ROWS = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No ID"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


def _snap():
    return {
        "domain": "fixture-carrier.com",
        "rows": ROWS,
        "score": sum(r["value"] for r in ROWS),
        "receipt": "n2-template",
        "generated_at": "2026-12-29T12:00:00+00:00",
    }


def _page_count(pdf_bytes: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf_bytes)).pages)


def _text(pdf_bytes: bytes) -> str:
    return "".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_bytes)).pages)


def test_standard_template_renders_valid_pdf_default():
    from app.fleetscore.pdfreport.engine import build_report

    pdf = build_report(_snap(), {})
    assert pdf[:5] == b"%PDF-"
    assert _page_count(pdf) >= 5
    text = _text(pdf)
    assert "fixture-carrier.com" in text
    assert "Security Scorecard" in text


def test_compact_template_renders_valid_pdf_and_is_shorter():
    from app.fleetscore.pdfreport.engine import build_report

    standard = build_report(_snap(), {}, template="standard")
    compact = build_report(_snap(), {}, template="compact")
    assert standard[:5] == b"%PDF-"
    assert compact[:5] == b"%PDF-"
    std_pages = _page_count(standard)
    compact_pages = _page_count(compact)
    assert compact_pages < std_pages
    assert 6 <= compact_pages <= 9
    # same core sections present
    text = _text(compact)
    for marker in ["Executive Summary", "Security Scorecard", "Detailed Findings", "Methodology and Limitations"]:
        assert marker in text


def test_unknown_template_rejected_by_engine():
    from app.fleetscore.pdfreport.engine import build_report

    with pytest.raises(ValueError):
        build_report(_snap(), {}, template="fancy")


def test_default_template_unchanged_when_omitted():
    from app.fleetscore.pdfreport.engine import build_report

    explicit = build_report(_snap(), {}, template="standard")
    implicit = build_report(_snap(), {})
    # same structure/page count; bytes may differ by timestamps/ids but layout same
    assert _page_count(explicit) == _page_count(implicit)
    assert abs(len(explicit) - len(implicit)) < 4096


@pytest.fixture()
def score_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.fleetscore.routes as routes

    routes._SAMPLE_CACHE = None
    if hasattr(routes.sample_report, "_cache"):
        routes.sample_report._cache.clear()
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def test_sample_report_accepts_template_and_rejects_unknown(score_app):
    r = score_app.get("/score/api/sample-report", params={"template": "compact"})
    assert r.status_code == 200
    assert r.content[:5] == b"%PDF-"
    assert _page_count(r.content) <= 9

    bad = score_app.get("/score/api/sample-report", params={"template": "nope"})
    assert bad.status_code == 422


def test_report_route_accepts_template_and_rejects_unknown(score_app, tmp_path, monkeypatch):
    from app.fleetscore.pdfreport.snapshots import store_snapshot

    token = store_snapshot("fixture-carrier.com", ROWS, sum(r["value"] for r in ROWS), "rcpt")
    ok = score_app.get("/score/api/report", params={"token": token, "template": "compact"})
    assert ok.status_code == 200
    assert ok.content[:5] == b"%PDF-"

    token2 = store_snapshot("fixture-carrier.com", ROWS, sum(r["value"] for r in ROWS), "rcpt2")
    bad = score_app.get("/score/api/report", params={"token": token2, "template": "bogus"})
    assert bad.status_code == 422


def test_settings_api_accepts_template_and_rejects_unknown(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    import sqlite3
    import app.workspaces as ws

    with TestClient(app):
        pass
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
    client = TestClient(app)

    ok = client.post("/api/cyber2027/pdf-report-settings", json={"template": "compact"})
    assert ok.status_code == 200
    got = client.get("/api/cyber2027/pdf-report-settings").json()
    assert got["settings"]["template"] == "compact"

    bad = client.post("/api/cyber2027/pdf-report-settings", json={"template": "weird"})
    assert bad.status_code == 422

    # default/standard still accepted
    ok2 = client.post("/api/cyber2027/pdf-report-settings", json={"template": "standard"})
    assert ok2.status_code == 200
