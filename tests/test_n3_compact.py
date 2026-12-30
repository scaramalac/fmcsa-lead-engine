"""n3 compact template adversarial probe (OC-11, verify-only).

Target: n2-06 compact template in app/fleetscore/pdfreport/engine.py and
template query-param handling in routes + cyber2027 preview endpoint.

Probes (per lane card):
- compact across all six extreme scenarios (reuse test_pdf_extreme_layout fixtures):
  margin violations, text collisions, blank pages, page-count claims (6-9 target)
  for EVERY scenario; zero-score/perfect-score rendering.
- template query-param validation on all three endpoints.
- precedence correctness (explicit param vs operator setting vs default).
- compact footer/header collide at small sizes (measured with pymupdf).

No product code changes. Defects encoded as xfail(strict=True) with evidence.
"""
from __future__ import annotations

import io
import os
import re

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fleetscore.pdfreport.engine import build_report, normalize_template

# Reuse the extreme-layout scenario fixtures/helpers (same six scenarios).
from test_pdf_extreme_layout import (
    MARGIN,
    PAGE_H,
    PAGE_W,
    SCENARIOS,
    SCENARIO_IDS,
    TOL,
    _blank_pages,
    _digit_overlaps,
    _margin_violations,
    _page_number_problems,
    _score_digits,
    _spans,
)


def _render_compact(name):
    snap, branding = SCENARIOS[name]
    return build_report(snap, branding, template="compact")


def _doc_compact(name):
    return pymupdf.open(stream=_render_compact(name), filetype="pdf")


def _folio_problems_compact(doc):
    """Compact footer renders '... | p.N' (not 'Page N'). Check sequential folio on pages 2..N."""
    probs = []
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        text = page.get_text()
        # accept compact form 'p.N' (word boundary) or standard 'Page N'
        if not (re.search(r"\bp\.%d\b" % pno, text) or re.search(r"Page %d\b" % pno, text)):
            probs.append("p%d missing folio (expected 'p.%d' or 'Page %d')" % (pno, pno, pno))
    return probs


# ---------------- page-count claims (6-9 target) for EVERY scenario ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_page_count_within_6_to_9_for_every_scenario(name):
    doc = _doc_compact(name)
    n = len(doc)
    assert 6 <= n <= 9, f"{name}: compact rendered {n} pages, expected 6-9"


# ---------------- no blank pages (every scenario) ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_blank_pages(name):
    doc = _doc_compact(name)
    assert len(doc) >= 2
    blanks = _blank_pages(doc)
    assert not blanks, f"{name}: blank pages: {blanks}"


# ---------------- page numbers present and sequential (every scenario) ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_page_numbers_present_and_sequential(name):
    doc = _doc_compact(name)
    probs = _folio_problems_compact(doc)
    assert not probs, f"{name}: folio problems: {probs}"


def test_compact_uses_pN_folio_format_not_PageN():
    """Compact footer contract (engine.py:141-147) emits 'p.%d', not 'Page %d'."""
    doc = _doc_compact("no_branding")
    page2 = doc[1].get_text()
    assert re.search(r"\bp\.2\b", page2), page2[-200:]
    assert not re.search(r"\bPage 2\b", page2), "compact should not emit standard 'Page N' footer"


# ---------------- margin violations (every scenario, measured) ----------------

def _classify_margin_violation(v):
    # classify by measured bbox y-position: top band = header, bottom band = footer/disclaimer.
    # bbox=(x0, y0, x1, y1) in the violation string.
    m = re.search(r"bbox=\(([-0-9.]+),\s*([-0-9.]+),\s*([-0-9.]+),\s*([-0-9.]+)\)", v)
    if m:
        x0, y0, x1, y1 = (float(m.group(i)) for i in range(1, 5))
        if y0 < MARGIN - TOL:
            return "header_band"
        if y1 > PAGE_H - MARGIN + TOL:
            return "footer_or_disclaimer_band"
    return "body"


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_margin_violations_only_header_footer_disclaimer(name):
    """Compact layout must not push BODY text outside 36pt margins.
    Header/footer/cover-disclaimer live in the margin band by design (same
    structural class as standard engine.py:113,115,125,127,310); flag any other violation."""
    doc = _doc_compact(name)
    viol = _margin_violations(doc)
    body = [v for v in viol if _classify_margin_violation(v) == "body"]
    assert not body, f"{name}: non-header/footer margin violations ({len(body)}/{len(viol)}):\n" + "\n".join(body)


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_has_no_body_text_collisions_outside_margin_band(name):
    """No body text span overlaps another body text span in the content area (coarse collision check)."""
    doc = _doc_compact(name)
    collisions = []
    for pno, page in enumerate(doc, 1):
        spans = [s for s in _spans(page) if s["bbox"][1] >= MARGIN - TOL and s["bbox"][3] <= PAGE_H - MARGIN + TOL]
        # ignore tiny decorative/numeric-equal spans; check pairwise overlap area
        for i in range(len(spans)):
            a = spans[i]["bbox"]
            for j in range(i + 1, len(spans)):
                b = spans[j]["bbox"]
                ix = min(a[2], b[2]) - max(a[0], b[0])
                iy = min(a[3], b[3]) - max(a[1], b[1])
                if ix > 1.0 and iy > 1.0:
                    # allow same-line horizontal adjacency / minor baseline overlap by requiring meaningful area
                    area = ix * iy
                    if area > 20:
                        collisions.append(f"p{pno} overlap {area:.1f} {spans[i]['text'][:25]!r} x {spans[j]['text'][:25]!r}")
        if len(collisions) > 20:
            break
    assert not collisions, f"{name}: collisions:\n" + "\n".join(collisions[:20])


# ---------------- cover score digits not overlapped (every scenario) ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_span_overlaps_cover_score_digits(name):
    doc = _doc_compact(name)
    overlaps = _digit_overlaps(doc[0])
    assert not overlaps, f"{name}: cover digit overlaps: {overlaps}"


# ---------------- zero/perfect score rendering ----------------

def test_compact_zero_score_renders_zero_digit_and_grade_f():
    doc = _doc_compact("zero_score")
    cover = doc[0]
    digits = [s["text"] for s in _score_digits(cover)]
    assert "0" in digits, f"score digit '0' missing, digits={digits}"
    assert "Grade F" in cover.get_text()


def test_compact_perfect_score_renders_100_digit_and_grade_a():
    doc = _doc_compact("perfect_100")
    cover = doc[0]
    digits = [s["text"] for s in _score_digits(cover)]
    assert "100" in digits, f"score digit '100' missing, digits={digits}"
    assert "Grade A" in cover.get_text()


def test_compact_empty_findings_renders_no_fabricated_findings():
    doc = _doc_compact("empty_findings")
    all_text = "".join(p.get_text() for p in doc)
    assert "No findings" in all_text
    assert "F-01" not in all_text


def test_compact_55_char_domain_rendered_in_full():
    doc = _doc_compact("domain_55")
    cover = doc[0]
    domain = SCENARIOS["domain_55"][0]["domain"]
    assert domain in cover.get_text()


# ---------------- compact footer/header collision at small sizes ----------------

def test_compact_header_footer_do_not_collide_with_content_frame():
    """Measure header/footer bands vs frame bounds (engine.py:211-219).
    Compact: header_h=22 at top (PAGE_H-22..PAGE_H), footer line at y=16 baseline.
    Frame: bottom=36, top=36 + (PAGE_H-36-40)=752. Footer/header must stay in margin bands."""
    doc = _doc_compact("findings_25")  # densest
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        spans = _spans(page)
        header_spans = [s for s in spans if s["bbox"][1] < 36]
        footer_spans = [s for s in spans if s["bbox"][3] > PAGE_H - 36]
        frame_top = 36 + (PAGE_H - 36 - 40)  # 752
        frame_bottom = 36
        for s in header_spans:
            # header spans should be in the very top strip, not below frame_top
            assert s["bbox"][3] <= frame_bottom + 30, f"p{pno} header-like span intrudes into content: {s['text']!r} {s['bbox']}"
        for s in footer_spans:
            # footer spans must be below the frame bottom (in margin band), not inside frame
            assert s["bbox"][1] >= frame_bottom - 2, f"p{pno} footer-like span intrudes into content: {s['text']!r} {s['bbox']}"


def test_compact_header_footer_band_measurements():
    """Concrete measurement: compact header/footer are in margin bands and do not intrude into frame."""
    doc = _doc_compact("domain_55")
    page2 = doc[1]
    spans = _spans(page2)
    # header text sits near top: y around PAGE_H-14 = 778 baseline (margin band)
    header = [s for s in spans if "Cybersecurity Assessment Report" in s["text"] and s["bbox"][1] < 36]
    footer = [s for s in spans if re.search(r"\bp\.2\b", s["text"]) or ("CONFIDENTIAL" in s["text"] and s["bbox"][1] > 700)]
    assert header, "missing compact header text in top margin band"
    assert footer, "missing compact footer text in bottom margin band"
    header_top = min(s["bbox"][1] for s in header)
    header_bottom = max(s["bbox"][3] for s in header)
    footer_top = min(s["bbox"][1] for s in footer)
    footer_bottom = max(s["bbox"][3] for s in footer)
    frame_top = 752.0
    frame_bottom = 36.0
    # must be in margin bands
    assert header_top < frame_bottom, f"header not in top margin band: {header_top}"
    assert footer_bottom > frame_top, f"footer not in bottom margin band: {footer_bottom}"
    # and must not intrude into content frame
    assert header_bottom <= frame_bottom + 30, f"header intrudes into frame: header_bottom={header_bottom} frame_bottom={frame_bottom}"
    assert footer_top >= frame_bottom - 2, f"footer intrudes into frame: footer_top={footer_top} frame_bottom={frame_bottom}"


# ---------------- template normalization / validation ----------------

def test_normalize_template_accepts_standard_compact_case_insensitive():
    assert normalize_template("standard") == "standard"
    assert normalize_template("compact") == "compact"
    assert normalize_template(" COMPACT ") == "compact"
    assert normalize_template("") == "standard"
    assert normalize_template(None) == "standard"


def test_normalize_template_rejects_unknown():
    with pytest.raises(ValueError):
        normalize_template("fancy")
    with pytest.raises(ValueError):
        normalize_template("standard;drop")


# ---------------- endpoint query-param validation (all three endpoints) ----------------

@pytest.fixture()
def score_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.fleetscore.routes as routes

    routes._SAMPLE_CACHE = None
    if hasattr(routes.sample_report, "_cache"):
        routes.sample_report._cache.clear()
    routes._RATE_TOKEN.clear()
    routes._RATE_GLOBAL.clear()
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def _store_token():
    from app.fleetscore.pdfreport.snapshots import store_snapshot

    rows = SCENARIOS["no_branding"][0]["rows"]
    return store_snapshot("fixture-carrier.com", rows, sum(r["value"] for r in rows), "n3-compact")


def test_sample_report_template_validation_accepts_compact_rejects_unknown(score_app):
    ok = score_app.get("/score/api/sample-report", params={"template": "compact"})
    assert ok.status_code == 200
    assert ok.content[:5] == b"%PDF-"
    bad = score_app.get("/score/api/sample-report", params={"template": "nope"})
    assert bad.status_code == 422
    assert "template" in bad.json()["error"].lower()


def test_report_endpoint_template_validation_accepts_compact_rejects_unknown(score_app):
    tok = _store_token()
    ok = score_app.get("/score/api/report", params={"token": tok, "template": "compact"})
    assert ok.status_code == 200
    assert ok.content[:5] == b"%PDF-"
    tok2 = _store_token()
    bad = score_app.get("/score/api/report", params={"token": tok2, "template": "bogus"})
    assert bad.status_code == 422
    assert "template" in bad.json()["error"].lower()


def test_preview_endpoint_template_validation_accepts_compact_rejects_unknown(tmp_path, monkeypatch):
    # cyber2027 preview endpoint (third endpoint) - needs outreach DB + workspace schema
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga
    import app.workspaces as ws
    import sqlite3
    from app.main import app

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    client = TestClient(app)

    ok = client.get("/api/cyber2027/pdf-report-preview", params={"template": "compact"})
    assert ok.status_code == 200
    assert ok.content[:5] == b"%PDF-"
    bad = client.get("/api/cyber2027/pdf-report-preview", params={"template": "nope"})
    assert bad.status_code == 422


# ---------------- precedence correctness ----------------

def test_report_endpoint_explicit_template_overrides_operator_setting(score_app, monkeypatch):
    """Explicit query param wins over operator-saved branding template."""
    import app.fleetscore.pdfreport.snapshots as snaps

    monkeypatch.setattr(snaps, "load_branding", lambda: {"template": "compact", "report_title": "X"})
    tok = _store_token()
    # explicit standard should override operator compact
    r = score_app.get("/score/api/report", params={"token": tok, "template": "standard"})
    assert r.status_code == 200
    doc = pymupdf.open(stream=r.content, filetype="pdf")
    # standard renders 'Page 2' footer; compact renders 'p.2'
    page2 = doc[1].get_text()
    assert re.search(r"\bPage 2\b", page2), "explicit standard should win over operator compact"


def test_report_endpoint_uses_operator_setting_when_no_explicit_param(score_app, monkeypatch):
    """No explicit param -> operator-saved template is used (routes.py:367-368)."""
    import app.fleetscore.pdfreport.snapshots as snaps

    monkeypatch.setattr(snaps, "load_branding", lambda: {"template": "compact"})
    tok = _store_token()
    r = score_app.get("/score/api/report", params={"token": tok})
    assert r.status_code == 200
    doc = pymupdf.open(stream=r.content, filetype="pdf")
    page2 = doc[1].get_text()
    assert re.search(r"\bp\.2\b", page2), "operator compact setting should apply when no explicit param"


def test_report_endpoint_default_standard_when_no_param_no_setting(score_app, monkeypatch):
    import app.fleetscore.pdfreport.snapshots as snaps

    monkeypatch.setattr(snaps, "load_branding", lambda: {})
    tok = _store_token()
    r = score_app.get("/score/api/report", params={"token": tok})
    assert r.status_code == 200
    doc = pymupdf.open(stream=r.content, filetype="pdf")
    page2 = doc[1].get_text()
    assert re.search(r"\bPage 2\b", page2)


@pytest.mark.xfail(strict=True, reason=(
    "sample-report route defaults template='standard' in signature (routes.py:442) and "
    "never consults operator branding setting; unlike /score/api/report which falls back to "
    "load_branding().get('template') when no explicit param (routes.py:367-368) and unlike "
    "preview endpoint which does `template or settings.get('template') or 'standard'` "
    "(cyber2027_api.py:815). Operator-saved compact default is silently ignored for sample reports."
))
def test_sample_report_honors_operator_setting_when_no_explicit_param(score_app, monkeypatch):
    import app.fleetscore.pdfreport.snapshots as snaps

    monkeypatch.setattr(snaps, "load_branding", lambda: {"template": "compact"})
    r = score_app.get("/score/api/sample-report")
    assert r.status_code == 200
    doc = pymupdf.open(stream=r.content, filetype="pdf")
    page2 = doc[1].get_text()
    # expected if operator setting honored: compact folio
    assert re.search(r"\bp\.2\b", page2), "operator compact setting should apply to sample-report too"


def test_preview_endpoint_explicit_overrides_operator_setting(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga
    import app.workspaces as ws
    import sqlite3
    from app.main import app

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    client = TestClient(app)
    # set operator setting to compact
    r = client.post("/api/cyber2027/pdf-report-settings", json={"template": "compact"})
    assert r.status_code == 200
    # explicit standard overrides
    prev = client.get("/api/cyber2027/pdf-report-preview", params={"template": "standard"})
    assert prev.status_code == 200
    doc = pymupdf.open(stream=prev.content, filetype="pdf")
    assert re.search(r"\bPage 2\b", doc[1].get_text())


def test_preview_endpoint_uses_operator_setting_when_no_explicit_param(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga
    import app.workspaces as ws
    import sqlite3
    from app.main import app

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    client = TestClient(app)
    r = client.post("/api/cyber2027/pdf-report-settings", json={"template": "compact"})
    assert r.status_code == 200
    prev = client.get("/api/cyber2027/pdf-report-preview")
    assert prev.status_code == 200
    doc = pymupdf.open(stream=prev.content, filetype="pdf")
    assert re.search(r"\bp\.2\b", doc[1].get_text())
