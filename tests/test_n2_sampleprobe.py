"""n2-10 / OC-10: /score/api/sample-report probe (verify-only).

Probes: caching/regeneration CPU cost, HEAD vs GET consistency, rate limiting
presence/absence, watermark presence in metadata, operator branding leak
(intentional?) vs no user-controlled input, cache-control/noindex headers.
"""
from __future__ import annotations

import os
import asyncio
import io

import pymupdf
import pytest
from fastapi.testclient import TestClient

import app.fleetscore.routes as routes
from app.fleetscore.pdfreport import engine as pdf_engine
from app.fleetscore.pdfreport import snapshots as pdf_snapshots
from app.main import app


@pytest.fixture(autouse=True)
def _reset_sample_cache():
    # integrator adaptation: n2-06 replaced the legacy global with a per-template cache
    old = routes._SAMPLE_CACHE
    routes._SAMPLE_CACHE = None
    from app.fleetscore.routes import sample_report as _sr
    old_cache = getattr(_sr, "_cache", None)
    _sr._cache = {}
    yield
    routes._SAMPLE_CACHE = old
    if old_cache is not None:
        _sr._cache = old_cache


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    # keep branding deterministic/empty unless a test sets it
    for k in list(os.environ):
        if k.startswith("PDF_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    monkeypatch.setattr(pdf_snapshots, "load_operator_settings", lambda: {})
    return TestClient(app)


def _pdf_meta(pdf_bytes: bytes) -> dict:
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        return dict(doc.metadata or {})
    finally:
        doc.close()


def _pdf_text(pdf_bytes: bytes) -> str:
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


def test_sample_report_get_returns_pdf_and_caches_bytes(client, monkeypatch):
    calls = {"n": 0}
    real = pdf_engine.build_report

    def counted(snapshot, branding, **kw):  # integrator: template kwarg added by n2-06
        calls["n"] += 1
        return real(snapshot, branding)

    monkeypatch.setattr(pdf_engine, "build_report", counted)

    r1 = client.get("/score/api/sample-report")
    assert r1.status_code == 200
    assert r1.headers["content-type"].startswith("application/pdf")
    assert r1.content.startswith(b"%PDF")
    assert calls["n"] == 1
    from app.fleetscore.routes import sample_report as _sr
    assert _sr._cache.get("standard") == r1.content  # per-template cache post n2-06

    r2 = client.get("/score/api/sample-report")
    assert r2.status_code == 200
    assert r2.content == r1.content
    # second request served from the per-template cache: no regeneration/CPU
    assert calls["n"] == 1


def test_sample_report_head_vs_get_consistency(client):
    head = client.head("/score/api/sample-report")
    get = client.get("/score/api/sample-report")

    assert head.status_code == 200
    assert get.status_code == 200

    # HEAD is handled as an early return before cache/generation and is NOT wrapped
    # by _strict() (app/fleetscore/routes.py:441-444). GET is wrapped by _strict().
    # Inconsistencies: cache-control differs, and GET carries endpoint/body metadata
    # that HEAD does not. Some security headers are also injected by global/app middleware
    # (seen on HEAD too), but _strict-only headers (CSP, nosniff, full referrer policy,
    # permissions policy set by _strict) are present/stronger on GET.
    assert head.headers.get("cache-control") == "no-store"
    assert get.headers.get("cache-control") == "no-store, private"

    # _strict headers present on GET
    assert get.headers.get("content-security-policy") is not None
    assert get.headers.get("x-content-type-options") == "nosniff"
    assert get.headers.get("x-frame-options") == "DENY"
    assert get.headers.get("referrer-policy") == "no-referrer"
    # permissions-policy value differs by source: _strict sets camera/mic/geo order;
    # global middleware may also set it. Assert presence/meaningful value on GET.
    assert "camera=()" in (get.headers.get("permissions-policy") or "")
    assert "microphone=()" in (get.headers.get("permissions-policy") or "")
    assert "geolocation=()" in (get.headers.get("permissions-policy") or "")

    # HEAD early return bypasses _strict() so it lacks endpoint-set CSP/X-Robots-Tag and
    # uses endpoint's plain "no-store" (not _strict's "no-store, private").
    assert head.headers.get("content-security-policy") is None
    assert head.headers.get("x-robots-tag") is None
    assert head.headers.get("cache-control") == "no-store"
    assert get.headers.get("cache-control") == "no-store, private"
    # X-Robots-Tag differs by path as well (cached/uncached GET differ; HEAD missing).

    # HEAD has no content-type/content-disposition body metadata.
    assert head.headers.get("content-type") is None
    assert head.headers.get("content-disposition") is None
    assert get.headers.get("content-type", "").startswith("application/pdf")
    assert "filename=" in (get.headers.get("content-disposition") or "")


def test_sample_report_cached_vs_uncached_header_inconsistency(client, monkeypatch):
    calls = {"n": 0}
    real = pdf_engine.build_report

    def counted(snapshot, branding, **kw):  # integrator: template kwarg added by n2-06
        calls["n"] += 1
        return real(snapshot, branding)

    monkeypatch.setattr(pdf_engine, "build_report", counted)

    # uncached generation path
    r_uncached = client.get("/score/api/sample-report")
    # cached path
    r_cached = client.get("/score/api/sample-report")
    assert calls["n"] == 1

    # Both are no-store (effective via _strict -> no-store, private) and noindex.
    assert r_uncached.headers.get("cache-control") == "no-store, private"
    assert r_cached.headers.get("cache-control") == "no-store, private"

    # Inconsistency: uncached sets X-Robots-Tag "noindex, nofollow" and filename
    # SAMPLE_Cybersecurity_Assessment.pdf; cached sets "noindex" and
    # Sample_Cybersecurity_Assessment.pdf (routes.py:449-452 vs 476-479).
    assert r_uncached.headers.get("x-robots-tag") == "noindex, nofollow"
    assert r_cached.headers.get("x-robots-tag") == "noindex"

    assert r_uncached.headers.get("content-disposition") == 'inline; filename="SAMPLE_Cybersecurity_Assessment.pdf"'
    assert r_cached.headers.get("content-disposition") == 'inline; filename="Sample_Cybersecurity_Assessment.pdf"'


def test_sample_report_watermark_presence_in_metadata(client):
    r = client.get("/score/api/sample-report")
    assert r.status_code == 200
    meta = _pdf_meta(r.content)
    # Watermark/signal is present in PDF metadata title/subject/author via report_title.
    title = meta.get("title") or meta.get("format") or ""
    # reportlab stores title in metadata['title']
    assert "SAMPLE" in (meta.get("title") or "")
    assert "sample-greatlakes-hauling.example.com" in (meta.get("title") or "")
    # Also visible in rendered cover text.
    text = _pdf_text(r.content)
    assert "SAMPLE" in text
    assert "sample-greatlakes-hauling.example.com" in text


def test_operator_branding_leaks_into_sample_but_title_overridden(client, monkeypatch):
    # Operator branding is loaded (env/operator settings). Route overrides report_title
    # to a SAMPLE title but does not scrub other branding fields.
    monkeypatch.setenv("PDF_BRAND_LINE", "Acme Security")
    monkeypatch.setenv("PDF_ADVISOR_NAME", "Jane Advisor")
    monkeypatch.setenv("PDF_ADVISOR_TITLE", "CISO")
    monkeypatch.setenv("PDF_PHONE", "555-000-1111")
    monkeypatch.setenv("PDF_EMAIL", "jane@example.com")
    monkeypatch.setenv("PDF_WEBSITE", "https://example.com")
    monkeypatch.setenv("PDF_REPORT_TITLE", "REAL CUSTOMER REPORT")

    captured = {}

    real = pdf_engine.build_report

    def capture(snapshot, branding, **kw):  # integrator: template kwarg added by n2-06
        captured["snapshot"] = snapshot
        captured["branding"] = dict(branding)
        return real(snapshot, branding)

    monkeypatch.setattr(pdf_engine, "build_report", capture)
    # force regeneration
    routes._SAMPLE_CACHE = None

    r = client.get("/score/api/sample-report")
    assert r.status_code == 200
    assert "branding" in captured

    branding = captured["branding"]
    # Intentional/observed: operator branding leaks into sample...
    assert branding.get("brand_line") == "Acme Security"
    assert branding.get("advisor_name") == "Jane Advisor"
    assert branding.get("phone") == "555-000-1111"
    assert branding.get("email") == "jane@example.com"
    # ...except report_title is explicitly forced to SAMPLE.
    assert branding.get("report_title") == "SAMPLE - Cybersecurity Assessment Report"
    assert branding.get("report_title") != "REAL CUSTOMER REPORT"

    text = _pdf_text(r.content)
    assert "SAMPLE" in text
    assert "Acme Security" in text  # branding leak visible in output
    assert "REAL CUSTOMER REPORT" not in text


def test_no_user_controlled_input_reaches_generation(client, monkeypatch):
    captured = {}
    real = pdf_engine.build_report

    def capture(snapshot, branding, **kw):  # integrator: template kwarg added by n2-06
        captured["snapshot"] = dict(snapshot)
        captured["branding_keys"] = sorted((branding or {}).keys())
        return real(snapshot, branding)

    monkeypatch.setattr(pdf_engine, "build_report", capture)
    routes._SAMPLE_CACHE = None

    # Attempt to inject via query params, headers, body (GET ignores body but probe anyway).
    r = client.get(
        "/score/api/sample-report?domain=evil.com&report_title=HACKED&receipt=PWNED",
        headers={"X-Domain": "evil.com", "X-Report-Title": "HACKED"},
    )
    assert r.status_code == 200
    snap = captured["snapshot"]
    assert snap["domain"] == "sample-greatlakes-hauling.example.com"
    assert snap["receipt"] == "SAMPLE"
    assert snap["rows"] == routes.SAMPLE_ROWS
    assert snap["score"] == sum(r["value"] for r in routes.SAMPLE_ROWS)
    # no user-controlled fields present
    assert "evil.com" not in str(snap).lower()
    assert "hacked" not in str(snap).lower()
    assert "pwned" not in str(snap).lower()


def test_sample_report_rate_limiting_is_global_middleware_only(client):
    # Evidence probe: no endpoint-specific rate limiter/decorator in route source; rate
    # limiting is global app middleware (app/main.py rate_limit). The endpoint itself
    # does not check request count/rate. We confirm by making several requests that all
    # succeed (within global GET budget) and by asserting route has no local guard.
    for _ in range(5):
        r = client.get("/score/api/sample-report")
        assert r.status_code == 200

    # Structural evidence: route function has no endpoint-specific rate limit / throttle call.
    # (string 'throttle' appears in a comment mentioning DoS vector, so check calls/guards not words)
    import inspect
    src = inspect.getsource(routes.sample_report)
    assert "guard.throttle" not in src.lower()
    assert "rate_limit(" not in src.lower()
    assert "_limiter" not in src.lower()
    assert "429" not in src
    # but global middleware exists
    import app.main as main_mod
    assert hasattr(main_mod, "rate_limit")
    assert main_mod.RATE_LIMIT_GET_PER_MIN == 600


def test_sample_report_noindex_cache_control_effective_headers(client):
    r = client.get("/score/api/sample-report")
    assert r.status_code == 200
    # Effective headers after _strict() overwrite.
    assert r.headers.get("cache-control") == "no-store, private"
    # noindex is present (robots nofollow differs cached/uncached; see other test)
    assert "noindex" in (r.headers.get("x-robots-tag") or "")
    # security headers from _strict
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("referrer-policy") == "no-referrer"
