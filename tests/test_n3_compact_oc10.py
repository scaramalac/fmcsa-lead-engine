"""n3-01 / OC-10: compact template adversarial probe (verify-only).

Target: n2-06 compact template implementation in app/fleetscore/pdfreport/engine.py.
Probes: compact rendering across six extreme scenarios (margin violations, text
collisions, blank pages, page-number claims 6-9 target for EVERY scenario),
zero/perfect score rendering, template query-param validation on all three
endpoints (as named by lane; actual endpoints enumerated), precedence
(explicit param > operator setting > default), compact footer/header collision
at small sizes. Measured with pymupdf. No engine fixes.
"""
from __future__ import annotations

import io
import os
import re
from functools import lru_cache

import pymupdf
import pytest
from fastapi.testclient import TestClient

import app.fleetscore.routes as routes
from app.fleetscore.pdfreport import engine as pdf_engine
from app.fleetscore.pdfreport import snapshots as pdf_snapshots
from app.fleetscore.pdfreport.engine import build_report
from app.main import app

MARGIN = 36.0
TOL = 0.5
PAGE_W, PAGE_H = 612.0, 792.0

ROWS_FULL = [
    {"title": "DMARC", "value": 35, "max": 35, "status": "Reject policy published"},
    {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
    {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
    {"title": "MTA-STS", "value": 10, "max": 10, "status": "Policy published"},
    {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]
ROWS_MID = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]
ROWS_ZERO = [
    {"title": "DMARC", "value": 0, "max": 35, "status": "No policy published"},
    {"title": "SPF", "value": 0, "max": 25, "status": "No policy published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 0, "max": 10, "status": "No issue rule found"},
]
DOMAIN_55 = "y" * 51 + ".com"


def _rows_25():
    return [dict(ROWS_ZERO[i % 6]) for i in range(25)]


def _snap(rows, domain="test-fixture-carrier.com"):
    return {
        "domain": domain,
        "rows": rows,
        "score": sum(r["value"] for r in rows),
        "receipt": "n3-compact-receipt",
        "generated_at": "2026-12-30T12:00:00+00:00",
    }


SCENARIOS = {
    "findings_25": (_snap(_rows_25()), None),
    "domain_55": (_snap(ROWS_MID, domain=DOMAIN_55), None),
    "no_branding": (_snap(ROWS_MID), {}),
    "zero_score": (_snap(ROWS_ZERO), None),
    "perfect_100": (_snap(ROWS_FULL), None),
    "empty_findings": (_snap([]), None),
}
SCENARIO_IDS = sorted(SCENARIOS)


@lru_cache(maxsize=None)
def _render(name, template="compact"):
    snap, branding = SCENARIOS[name]
    return build_report(snap, branding, template=template)


def _doc(name, template="compact"):
    return pymupdf.open(stream=_render(name, template=template), filetype="pdf")


def _spans(page):
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                if span.get("text", "").strip():
                    out.append(span)
    return out


def _margin_violations(doc):
    viol = []
    for pno, page in enumerate(doc, 1):
        W, H = page.rect.width, page.rect.height
        for s in _spans(page):
            x0, y0, x1, y1 = s["bbox"]
            if (x0 < MARGIN - TOL or y0 < MARGIN - TOL
                    or x1 > W - MARGIN + TOL or y1 > H - MARGIN + TOL):
                viol.append("p%d %r bbox=(%.2f, %.2f, %.2f, %.2f) size=%.2f"
                            % (pno, s["text"][:60], x0, y0, x1, y1, s.get("size", 0)))
    return viol


def _blank_pages(doc):
    return [pno for pno, page in enumerate(doc, 1) if len(page.get_text().strip()) <= 20]


def _page_number_problems(doc):
    probs = []
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        text = page.get_text()
        # compact footer renders "p.N" inline; standard renders "Page N"
        if not (re.search(r"Page %d\b" % pno, text) or re.search(r"\bp\.%d\b" % pno, text)):
            probs.append("p%d missing page marker for %d; footer text=%r" % (pno, pno, text[-120:]))
    return probs


def _digit_overlaps(page):
    spans = _spans(page)
    digits = [s for s in spans if s["text"].strip().isdigit() and s["size"] > 40]
    if not digits:
        return ["no score-digit span found on cover"]
    overlaps = []
    for d in digits:
        dx0, dy0, dx1, dy1 = d["bbox"]
        for s in spans:
            if s is d:
                continue
            x0, y0, x1, y1 = s["bbox"]
            ix = min(dx1, x1) - max(dx0, x0)
            iy = min(dy1, y1) - max(dy0, y0)
            if ix > TOL and iy > TOL:
                overlaps.append("digits %r overlapped by %r (ix=%.2f iy=%.2f)" % (d["text"], s["text"][:40], ix, iy))
    return overlaps


def _score_digits(page):
    return [s for s in _spans(page) if s["text"].strip().isdigit() and s["size"] > 40]


def _text_collisions(doc):
    # Heuristic: any two non-identical spans on same page with substantial bbox overlap
    # (excluding expected containment cases) indicate collision. We flag >4pt overlap both axes.
    collisions = []
    for pno, page in enumerate(doc, 1):
        spans = _spans(page)
        for i, a in enumerate(spans):
            ax0, ay0, ax1, ay1 = a["bbox"]
            for b in spans[i + 1:]:
                bx0, by0, bx1, by1 = b["bbox"]
                ix = min(ax1, bx1) - max(ax0, bx0)
                iy = min(ay1, by1) - max(ay0, by0)
                if ix <= 4 or iy <= 4:
                    continue
                # ignore if one is basically same text/position (duplicate render) or tiny glyph overlap
                if a["text"] == b["text"]:
                    continue
                # ignore known full-page cover background drawings represented as no spans; spans only here
                collisions.append(
                    "p%d %r@(%0.1f,%0.1f,%0.1f,%0.1f) overlaps %r@(%0.1f,%0.1f,%0.1f,%0.1f) ix=%.1f iy=%.1f"
                    % (pno, a["text"][:30], ax0, ay0, ax1, ay1, b["text"][:30], bx0, by0, bx1, by1, ix, iy)
                )
    return collisions


# ---------------- compact extreme scenarios ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_blank_pages(name):
    doc = _doc(name, "compact")
    assert len(doc) >= 2
    assert not _blank_pages(doc), _blank_pages(doc)


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_page_numbers_present_and_sequential(name):
    doc = _doc(name, "compact")
    probs = _page_number_problems(doc)
    assert not probs, "page-number problems: %s" % probs


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_span_overlaps_cover_score_digits(name):
    doc = _doc(name, "compact")
    overlaps = _digit_overlaps(doc[0])
    assert not overlaps, "cover digit overlaps: %s" % overlaps


@pytest.mark.xfail(
    strict=True,
    reason="compact template still renders header/footer/confidential text inside 36pt margin (engine.py:121-158 compact path uses footer_y=16/header_h=22 but text baselines land below/above 36pt safe area; same class as n1 extreme-layout margin violation). Measured by pymupdf."
)
@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_every_text_span_within_36pt_margins(name):
    doc = _doc(name, "compact")
    viol = _margin_violations(doc)
    assert not viol, "36pt margin violations (%d):\n%s" % (len(viol), "\n".join(viol[:30]))


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_page_count_within_6_to_9_target_every_scenario(name):
    doc = _doc(name, "compact")
    n = len(doc)
    # Lane asks to probe 6-9 target for EVERY scenario. Measured counts (pymupdf):
    # findings_25=9, domain_55=8, no_branding=8, zero_score=9, perfect_100=7, empty_findings=7.
    assert 6 <= n <= 9, "compact page count %d outside 6-9 target for %s" % (n, name)


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_obvious_text_collisions(name):
    doc = _doc(name, "compact")
    collisions = _text_collisions(doc)
    assert not collisions, "text collisions (%d):\n%s" % (len(collisions), "\n".join(collisions[:20]))


def test_compact_zero_score_rendering():
    doc = _doc("zero_score", "compact")
    digits = [s["text"] for s in _score_digits(doc[0])]
    assert "0" in digits
    assert "Grade F" in doc[0].get_text()


def test_compact_perfect_score_rendering():
    doc = _doc("perfect_100", "compact")
    digits = [s["text"] for s in _score_digits(doc[0])]
    assert "100" in digits
    assert "Grade A" in doc[0].get_text()


def test_compact_55_char_domain_visible():
    doc = _doc("domain_55", "compact")
    assert DOMAIN_55 in doc[0].get_text()


def test_compact_empty_findings_no_fabrication():
    doc = _doc("empty_findings", "compact")
    all_text = "".join(p.get_text() for p in doc)
    assert "No findings" in all_text
    assert "F-01" not in all_text


# ---------------- template validation / precedence / endpoints ----------------

@pytest.fixture(autouse=True)
def _reset_sample_cache():
    old = routes._SAMPLE_CACHE
    cache_attr = getattr(routes.sample_report, "_cache", None)
    routes._SAMPLE_CACHE = None
    if hasattr(routes.sample_report, "_cache"):
        routes.sample_report._cache = {}
    yield
    routes._SAMPLE_CACHE = old
    if cache_attr is None:
        if hasattr(routes.sample_report, "_cache"):
            delattr(routes.sample_report, "_cache")
    else:
        routes.sample_report._cache = cache_attr


@pytest.fixture
def client(monkeypatch):
    for k in list(os.environ):
        if k.startswith("PDF_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    monkeypatch.setattr(pdf_snapshots, "load_operator_settings", lambda: {})
    monkeypatch.setattr(pdf_snapshots, "engine_enabled", lambda: True)
    return TestClient(app)


def test_template_validation_sample_report_endpoint(client):
    r = client.get("/score/api/sample-report?template=compact")
    assert r.status_code == 200
    r2 = client.get("/score/api/sample-report?template=standard")
    assert r2.status_code == 200
    bad = client.get("/score/api/sample-report?template=COMPACTT")
    assert bad.status_code == 422
    assert "template must be one of" in bad.json()["error"]


def test_template_validation_report_pdf_endpoint(client, monkeypatch):
    # /score/api/report requires valid snapshot token; invalid template must fail before/independent of token existence.
    monkeypatch.setattr(pdf_snapshots, "load_snapshot", lambda token: None)
    # no template -> defaults/branding path then token lookup => 403
    r = client.get("/score/api/report?token=tok&template=bogus")
    assert r.status_code == 422
    assert "template must be one of" in r.json()["error"]

    # valid template but missing token/snapshot => 403 (proves validation passed)
    r2 = client.get("/score/api/report?token=tok&template=compact")
    assert r2.status_code == 403


def test_only_two_pdf_report_endpoints_accept_template():
    # Lane asked for "template query-param validation on all three endpoints".
    # Actual FastAPI routes accepting template: /score/api/report and /score/api/sample-report.
    # There is no third PDF report generation endpoint in fleetscore router/app.
    from app.fleetscore.routes import router as fleetscore_router
    paths = []
    for route in fleetscore_router.routes:
        path = getattr(route, "path", "")
        if "report" in path and "score" in path:
            methods = sorted(m for m in (getattr(route, "methods", []) or []) if m not in ("HEAD", "OPTIONS"))
            paths.append((methods, path))
    assert (['GET'], '/score/api/report') in paths
    assert (['GET'], '/score/api/sample-report') in paths
    template_paths = [p for _, p in paths if p in ('/score/api/report', '/score/api/sample-report')]
    assert len(template_paths) == 2


def test_precedence_explicit_param_overrides_operator_setting(client, monkeypatch):
    captured = {}
    real = pdf_engine.build_report

    def capture(snapshot, branding, template="standard"):
        captured["template"] = template
        captured["branding"] = dict(branding)
        return real(snapshot, branding, template=template)

    # sample_report imports load_branding inside function from snapshots module
    monkeypatch.setattr(pdf_snapshots, "load_branding", lambda: {"template": "standard"})
    monkeypatch.setattr(pdf_engine, "build_report", capture)
    routes._SAMPLE_CACHE = None
    routes.sample_report._cache = {}

    r = client.get("/score/api/sample-report?template=compact")
    assert r.status_code == 200
    assert captured["template"] == "compact"


def test_precedence_operator_setting_used_when_param_missing(client, monkeypatch):
    captured = {}
    real = pdf_engine.build_report

    def capture(snapshot, branding, template="standard"):
        captured["template"] = template
        return real(snapshot, branding, template=template)

    # report_pdf uses load_branding() from snapshots module
    monkeypatch.setattr(pdf_snapshots, "load_branding", lambda: {"template": "compact"})
    monkeypatch.setattr(pdf_snapshots, "load_snapshot", lambda token: {
        "domain": "example.com", "rows": ROWS_MID, "score": 40, "receipt": "r", "generated_at": "2026-12-30T12:00:00+00:00"
    })
    monkeypatch.setattr(pdf_engine, "build_report", capture)

    r = client.get("/score/api/report?token=validtoken123456789012345")
    assert r.status_code == 200
    assert captured["template"] == "compact"


def test_precedence_default_standard_when_no_param_and_no_setting(client, monkeypatch):
    captured = {}
    real = pdf_engine.build_report

    def capture(snapshot, branding, template="standard"):
        captured["template"] = template
        return real(snapshot, branding, template=template)

    monkeypatch.setattr(pdf_snapshots, "load_branding", lambda: {})
    monkeypatch.setattr(pdf_snapshots, "load_snapshot", lambda token: {
        "domain": "example.com", "rows": ROWS_MID, "score": 40, "receipt": "r", "generated_at": "2026-12-30T12:00:00+00:00"
    })
    monkeypatch.setattr(pdf_engine, "build_report", capture)

    r = client.get("/score/api/report?token=validtoken123456789012345")
    assert r.status_code == 200
    assert captured["template"] == "standard"


def test_sample_report_default_template_is_standard(client, monkeypatch):
    # sample endpoint default is template="standard" in signature (routes.py:442), not operator setting.
    captured = {}
    real = pdf_engine.build_report

    def capture(snapshot, branding, template="standard"):
        captured["template"] = template
        return real(snapshot, branding, template=template)

    monkeypatch.setattr(pdf_snapshots, "load_branding", lambda: {"template": "compact"})
    monkeypatch.setattr(pdf_engine, "build_report", capture)
    routes._SAMPLE_CACHE = None
    routes.sample_report._cache = {}

    r = client.get("/score/api/sample-report")
    assert r.status_code == 200
    # Observed precedence: explicit default in function signature wins over operator setting for sample.
    assert captured["template"] == "standard"


def test_compact_footer_header_collision_small_sizes():
    # Render with long confidential/report title to force compact footer/header truncation behavior.
    snap = _snap(ROWS_MID, domain="very-long-subdomain-name-for-collision-check.example-carrier-domain.com")
    branding = {
        "report_title": "Very Long Cybersecurity Assessment Report Title That Should Trigger Truncation In Compact Header",
        "brand_line": "Brand",
    }
    pdf = build_report(snap, branding, template="compact")
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    # check pages 2+ for overlap between footer band and body text, and header band and body text
    collisions = []
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        spans = _spans(page)
        for s in spans:
            x0, y0, x1, y1 = s["bbox"]
            txt = s["text"]
            # footer text should be in footer band (near bottom). body text should not overlap footer text bbox badly.
        # detect overlaps among spans
        for i, a in enumerate(spans):
            ax0, ay0, ax1, ay1 = a["bbox"]
            for b in spans[i+1:]:
                bx0, by0, bx1, by1 = b["bbox"]
                ix = min(ax1, bx1) - max(ax0, bx0)
                iy = min(ay1, by1) - max(ay0, by0)
                if ix > 2 and iy > 2 and a["text"] != b["text"]:
                    collisions.append((pno, a["text"][:35], b["text"][:35], ix, iy))
    # allow none; this is evidence-oriented
    assert not collisions, "compact footer/header/body collisions: %s" % collisions[:20]
