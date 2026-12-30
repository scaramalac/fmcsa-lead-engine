import io
import os

from pypdf import PdfReader
from starlette.testclient import TestClient

import app.fleetscore.routes as routes
import app.main as main
from app.fleetscore.pdfreport import snapshots
from app.fleetscore.pdfreport.engine import build_report

os.environ.setdefault("DISABLE_SCHEDULER", "1")
os.environ.setdefault("SECRET_KEY", "test-secret-key")


def _pin(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.setattr(routes, "_SAMPLE_CACHE", None)


def _client(monkeypatch, db_path):
    _pin(monkeypatch)
    monkeypatch.setattr(main, "DB_PATH", str(db_path))
    monkeypatch.setenv("OUTREACH_DB_PATH", str(db_path))
    routes._SAMPLE_CACHE = {}
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    try:
        main.run_startup_migrations()
    except Exception:
        pass
    return TestClient(main.app, raise_server_exceptions=False)


def _page_count(pdf: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf)).pages)


def _text(pdf: bytes) -> str:
    return "\n".join((page.extract_text() or "") for page in PdfReader(io.BytesIO(pdf)).pages)


def _snap():
    rows = [
        {"title": "DMARC enforcement", "value": 35, "max": 35, "status": "reject policy"},
        {"title": "SPF", "value": 25, "max": 25, "status": "strict -all"},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": "no reporting endpoint"},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": "no MTA-STS policy"},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": "unsigned zone"},
        {"title": "HTTPS", "value": 10, "max": 10, "status": "HTTPS enforced"},
    ]
    return {
        "domain": "acme-fleet.example.com",
        "rows": rows,
        "score": sum(r["value"] for r in rows),
        "generated_at": "2026-01-15T12:00:00Z",
        "report_id": "TEMPLATE-TEST",
        "model_version": "rules-v1.0",
    }


def test_both_templates_render_valid_pdfs(tmp_path, monkeypatch):
    snap = _snap()
    std = build_report(snap, {}, template="standard")
    comp = build_report(snap, {}, template="compact")
    assert std.startswith(b"%PDF")
    assert comp.startswith(b"%PDF")
    assert _page_count(std) >= 4
    assert _page_count(comp) >= 4
    # same core content/sections present
    for label in ["DMARC enforcement", "SPF", "Projected Score Improvement", "METHODOLOGY", "CONFIDENTIAL"]:
        assert label.lower() in _text(std).lower()
        assert label.lower() in _text(comp).lower()


def test_compact_template_shorter_than_standard(tmp_path, monkeypatch):
    snap = _snap()
    std = build_report(snap, {}, template="standard")
    comp = build_report(snap, {}, template="compact")
    std_pages = _page_count(std)
    comp_pages = _page_count(comp)
    assert comp_pages <= std_pages
    assert comp_pages <= std_pages - 1 or len(comp) < len(std)
    # target 6-9 pages for compact sample
    assert 4 <= comp_pages <= 9


def test_default_template_unchanged(tmp_path, monkeypatch):
    snap = _snap()
    default = build_report(snap, {})
    std = build_report(dict(snap), {}, template="standard")
    assert _page_count(default) == _page_count(std)
    assert abs(len(default) - len(std)) < 4096


def test_unknown_template_rejected_server_side(tmp_path, monkeypatch):
    client = _client(monkeypatch, tmp_path / "app.db")
    r = client.get("/score/api/sample-report?template=wide")
    assert r.status_code == 422
    assert "template" in r.text.lower()

    # settings save validates template server-side (unknown => 422)
    import sqlite3
    from fastapi import HTTPException
    from app import cyber2027_api as c27api

    c = sqlite3.connect(str(tmp_path / "settings.db"))
    c.row_factory = sqlite3.Row
    try:
        c.execute("CREATE TABLE cyber_pdf_settings (workspace_id INTEGER, setting_key TEXT, setting_value TEXT, updated_at TEXT, updated_by TEXT, PRIMARY KEY(workspace_id, setting_key))")
        c.execute("CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER, actor TEXT, action TEXT, target_type TEXT, target_id TEXT, meta TEXT, created_at TEXT)")
        c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
        c.commit()
        try:
            c27api.save_pdf_settings(c, 2, {"template": "wide"}, "admin@test")
            raised = None
        except HTTPException as e:
            raised = e
        assert raised is not None
        assert raised.status_code == 422

        saved = c27api.save_pdf_settings(c, 2, {"template": "compact"}, "admin@test")
        assert saved["template"] == "compact"
        loaded = c27api.load_pdf_settings(c, 2)
        assert loaded["template"] == "compact"
    finally:
        c.close()


def test_report_route_rejects_unknown_template(monkeypatch):
    _pin(monkeypatch)
    monkeypatch.setattr(snapshots, "load_snapshot", lambda token: _snap() if token == "tok" else None)
    client = TestClient(main.app, raise_server_exceptions=False)
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    r = client.get("/score/api/report", params={"token": "tok", "template": "nope"})
    assert r.status_code == 422
