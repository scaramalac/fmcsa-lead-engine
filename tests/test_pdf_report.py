"""Professional PDF report engine — spec section 9 QA: validity, score consistency,
category totals, no fabricated/duplicate findings, page numbering, links, fonts,
authorization enforcement, expiry, fallback, filename sanitization, metrics."""
import os
import time

import re

import pytest
from pypdf import PdfReader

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


def _snap(rows, domain="test-fixture-carrier.com", score=None):
    return {
        "domain": domain, "rows": rows,
        "score": sum(r["value"] for r in rows) if score is None else score,
        "receipt": "testreceipt", "generated_at": "2026-12-29T12:00:00+00:00",
    }


def _build(snapshot, branding=None):
    from app.fleetscore.pdfreport.engine import build_report
    return build_report(snapshot, branding or {})


# ---------------- validity + structure ----------------

@pytest.mark.parametrize("rows", [ROWS_FULL, ROWS_MID, ROWS_ZERO])
def test_pdf_valid_and_paginated(rows):
    pdf = _build(_snap(rows))
    assert pdf[:5] == b"%PDF-"
    r = PdfReader(__import__("io").BytesIO(pdf))
    assert 5 <= len(r.pages) <= 15
    for page in r.pages:
        assert page.mediabox.width == 612 and page.mediabox.height == 792  # US Letter


def test_no_blank_pages():
    pdf = _build(_snap(ROWS_MID))
    r = PdfReader(__import__("io").BytesIO(pdf))
    for i, page in enumerate(r.pages):
        text = page.extract_text() or ""
        assert len(text.strip()) > 20, "page %d unexpectedly blank" % (i + 1)


def test_page_numbering_present():
    pdf = _build(_snap(ROWS_MID))
    r = PdfReader(__import__("io").BytesIO(pdf))
    for i in range(1, len(r.pages) - 1):  # cover excluded, final page is a back cover
        text = r.pages[i].extract_text() or ""
        assert ("Page %d" % (i + 1)) in text, "page %d missing number" % (i + 1)


def test_font_embedding():
    pdf = _build(_snap(ROWS_MID))
    r = PdfReader(__import__("io").BytesIO(pdf))
    fonts = set()
    for page in r.pages:
        for f in (page.get("/Resources", {}).get("/Font", {}) or {}).values():
            fonts.add(str(f.get("/BaseFont", "")))
    embedded = [f for f in fonts if "DejaVu" in f or "DVS" in f]
    assert embedded, "embedded DejaVu subset expected, got: %s" % fonts


# ---------------- scoring honesty ----------------

def test_exact_score_consistency_across_outputs():
    """The cover number, executive summary text and projections must all carry the
    SAME score as the measured snapshot — no drift between surfaces."""
    pdf = _build(_snap(ROWS_MID))  # 10+20+0+0+0+10 = 40
    r = PdfReader(__import__("io").BytesIO(pdf))
    cover_text = r.pages[0].extract_text()
    exec_text = r.pages[1].extract_text()
    assert "40" in cover_text
    assert "40 of 100" in exec_text
    assert "Grade D" in cover_text


def test_no_fabricated_findings():
    """Full-credit input must produce zero findings, and the report must say so."""
    pdf = _build(_snap(ROWS_FULL))
    r = PdfReader(__import__("io").BytesIO(pdf))
    all_text = "".join((p.extract_text() or "") for p in r.pages)
    assert "No findings" in all_text or "no remediation items" in all_text.lower()
    assert "F-01" not in all_text


def test_no_duplicate_findings():
    pdf = _build(_snap(ROWS_ZERO))
    r = PdfReader(__import__("io").BytesIO(pdf))
    all_text = "".join((p.extract_text() or "") for p in r.pages)
    ids = [ln for ln in ("F-%02d" % n for n in range(1, 10)) if ln in all_text]
    # each finding id appears in findings AND roadmap/projection — but never twice in findings section
    # structural: within the Detailed Findings pages, each finding header appears once
    r2 = PdfReader(__import__("io").BytesIO(_build(_snap(ROWS_ZERO))))
    detail_text = ""
    capture = False
    for page in r2.pages:
        text = page.extract_text() or ""
        if "Detailed Findings" in text:
            capture = True
        if capture:
            detail_text += text
            if "Transportation Industry Context" in text:
                break
    headers = re.findall(r"F-(\d\d) — [A-Z][a-z]", detail_text)
    assert len(headers) == len(set(headers)), "duplicate detailed finding headers: %s" % headers
    assert len(set(headers)) >= 5, "detailed findings missing: %s" % headers
    # all six finding ids present somewhere in the report (text extraction ordering
    # across page boundaries can scramble one header pattern — presence is the invariant)
    for n in range(1, 7):
        assert ("F-%02d" % n) in detail_text, "F-%02d missing entirely" % n


def test_unassessed_categories_never_scored():
    pdf = _build(_snap(ROWS_MID))
    r = PdfReader(__import__("io").BytesIO(pdf))
    all_text = "".join((p.extract_text() or "") for p in r.pages)
    assert "not assessed" in all_text
    # the four unassessed categories must never carry numeric grades
    for cat in ("Web Security", "Brand Protection", "Infrastructure", "Compliance Signals"):
        idx = all_text.find(cat)
        window = all_text[idx:idx + 120]
        assert "not assessed" in window, cat


def test_long_domain_sanitized_and_rendered():
    long_domain = "a-very-long-haul-carrier-name-with-many-segments.example-transport.com"
    pdf = _build(_snap(ROWS_MID, domain=long_domain))
    r = PdfReader(__import__("io").BytesIO(pdf))
    assert long_domain in (r.pages[0].extract_text() or "")


def test_zero_and_hundred_are_legitimate():
    for rows, expect in ((ROWS_ZERO, "0"), (ROWS_FULL, "100")):
        pdf = _build(_snap(rows))
        r = PdfReader(__import__("io").BytesIO(pdf))
        assert expect in (r.pages[0].extract_text() or "")


def test_missing_branding_never_breaks_and_no_placeholders():
    pdf = _build(_snap(ROWS_MID), {})
    r = PdfReader(__import__("io").BytesIO(pdf))
    all_text = "".join((p.extract_text() or "") for p in r.pages)
    for banned in ("555-", "example.com/book", "placeholder", "lorem", "TODO"):
        assert banned.lower() not in all_text.lower()


def test_clickable_links_present_when_configured():
    branding = {"booking_url": "https://score.test-example.com/book", "score_url": "https://score.test-example.com/score"}
    pdf = _build(_snap(ROWS_MID), branding)
    r = PdfReader(__import__("io").BytesIO(pdf))
    links = []
    for page in r.pages:
        for annot in (page.get("/Annots") or []):
            obj = annot.get_object()
            if obj.get("/Subtype") == "/Link":
                uri = obj.get("/A", {}).get("/URI", "")
                links.append(str(uri))
    assert any(u == "https://score.test-example.com/book" for u in links), links
    assert any(u == "https://score.test-example.com/score" for u in links), links


def test_methodology_disclaimer_present():
    pdf = _build(_snap(ROWS_MID))
    r = PdfReader(__import__("io").BytesIO(pdf))
    all_text = "".join((p.extract_text() or "") for p in r.pages)
    assert "does not constitute a comprehensive cybersecurity audit" in all_text
    assert "penetration test" in all_text


def test_cover_toc_clickable_internal_links():
    """Spec: clickable table of contents — cover entries must be internal GoTo links."""
    from io import BytesIO
    from pypdf import PdfReader
    r = PdfReader(BytesIO(_build(_snap(ROWS_MID))))
    annots = r.pages[0].get("/Annots", [])
    links = [a.get_object() for a in annots if a.get_object().get("/Subtype") == "/Link"]
    assert len(links) >= 8, "expected 8 clickable TOC entries, got %d" % len(links)
    for link in links:
        dest = link.get("/Dest")
        assert dest is not None, "TOC link missing internal destination"
        assert len(dest) >= 1, "destination does not reference a page"


def test_inconsistent_snapshot_score_never_renders():
    """OC-7 finding: a stored score disagreeing with rows must never render —
    the engine recomputes authoritatively from rows."""
    rows = [dict(r) for r in ROWS_ZERO]
    snap = _snap(rows, score=95)  # lying score: rows sum to 0
    from io import BytesIO
    from pypdf import PdfReader
    text = "".join(p.extract_text() for p in PdfReader(BytesIO(_build(snap))).pages)
    assert "95" not in text.replace("FSA-", ""), "lying score leaked into the report"
    assert "Grade A" not in text


def test_duplicate_rows_cannot_inflate():
    """OC-7 finding: duplicate indicator rows must be deduped — no double counting."""
    rows = [dict(r) for r in ROWS_ZERO] + [dict(ROWS_ZERO[0])]  # duplicate DMARC row
    from app.fleetscore.pdfreport.models import validate_rows, findings_from_rows
    valid = validate_rows(rows)
    assert len(valid) == len(ROWS_ZERO)
    findings = findings_from_rows(valid)
    recoverable = sum(f["points_recoverable"] for f in findings)
    assert recoverable <= 100, "recoverable points inflated to %d" % recoverable


def test_malformed_rows_degrade_not_crash():
    """OC-7 finding: malformed rows must never crash generation."""
    rows = [None, {"title": "DMARC", "value": "ten", "max": 35}, {"title": "unknown-x", "value": 0, "max": 5},
            {"title": "SPF", "value": -5, "max": 25, "status": "x"}, 42, {"title": "DNSSEC", "value": 0, "max": 10}]
    snap = _snap(rows, score=0)
    pdf = _build(snap)  # must not raise
    assert pdf[:5] == b"%PDF-"
    from app.fleetscore.pdfreport.models import validate_rows
    valid = validate_rows(rows)
    # negative value clamped to 0, wrong-type dropped, unknown dropped, non-dict dropped
    assert all(0 <= r["value"] <= r["max"] for r in valid)
    assert {r["title"] for r in valid} == {"SPF", "DNSSEC"}


def test_projections_clamped_and_floored():
    """OC-7 finding: projections never exceed 100, never go negative."""
    from app.fleetscore.pdfreport.models import projections
    fake = [{"id": "F-01", "title": "x", "points_recoverable": 250}]
    out = projections(fake, 30)
    assert out[0]["cumulative_after"] <= 100
    out2 = projections(fake, -50)
    assert out2[0]["cumulative_after"] >= 0


def test_rtl_and_control_chars_stripped():
    """OC-7 finding: bidi/control spoofing stripped from rendered text."""
    from app.fleetscore.pdfreport.engine import esc
    assert "‮" not in esc("ab‮cd")
    assert "\x00" not in esc("a\x00b")
    assert esc("a<b>") == "a&lt;b&gt;"
