"""Extreme-input PDF layout verification — lane n1-01 (verify-only, OC-20).

Renders the six extreme scenarios named in the lane card through
`app.fleetscore.pdfreport.engine.build_report` and measures every rendered
text span with pymupdf:

  * all text spans within 36pt page margins
  * no blank pages
  * page numbers present and sequential (cover excluded — repo convention,
    see tests/test_pdf_report.py::test_page_numbering_present)
  * no span overlapping the cover score digits
  * the 25-finding report exceeds 20 pages

The engine is NOT modified (lane constraint) and assertions are never weakened:
every check demands the spec literally. The two clauses the engine currently
violates carry `@pytest.mark.xfail(strict=True, ...)` with file:line reasons in
the style of tests/test_r26_oc10_proofs.py — a future engine fix XPASSes and
forces the marker to be removed. Every violation is documented with page and
coordinates in docs/coordination/findings/n1-extreme-layout-OC-20.md.
"""
from functools import lru_cache
import re

import pymupdf
import pytest

from app.fleetscore.pdfreport.engine import build_report

MARGIN = 36.0
TOL = 0.5  # float tolerance — measured violations are >= 2.9pt, far beyond this
PAGE_W, PAGE_H = 612.0, 792.0  # US Letter, as rendered by the engine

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

DOMAIN_55 = "y" * 51 + ".com"  # exactly 55 characters — card scenario "55-char domain"


def _rows_25():
    """25 finding-bearing rows: the six known indicators cycled — the only
    titles the engine's finding model can ever turn into findings."""
    return [dict(ROWS_ZERO[i % 6]) for i in range(25)]


def _snap(rows, domain="test-fixture-carrier.com"):
    return {
        "domain": domain, "rows": rows,
        "score": sum(r["value"] for r in rows),
        "receipt": "n1-extreme-receipt", "generated_at": "2026-12-29T12:00:00+00:00",
    }


# card scenario name -> (snapshot, branding); branding {} = missing branding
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
def _render(name):
    snap, branding = SCENARIOS[name]
    return build_report(snap, branding)


def _doc(name):
    return pymupdf.open(stream=_render(name), filetype="pdf")


def _spans(page):
    """Non-whitespace text spans of one page: dicts with bbox/text/size."""
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                if span.get("text", "").strip():
                    out.append(span)
    return out


def _margin_violations(doc):
    """Every text span outside the 36pt safe area, with page and coordinates."""
    viol = []
    for pno, page in enumerate(doc, 1):
        W, H = page.rect.width, page.rect.height
        for s in _spans(page):
            x0, y0, x1, y1 = s["bbox"]
            if (x0 < MARGIN - TOL or y0 < MARGIN - TOL
                    or x1 > W - MARGIN + TOL or y1 > H - MARGIN + TOL):
                viol.append("p%d %r bbox=(%.2f, %.2f, %.2f, %.2f)"
                            % (pno, s["text"][:50], x0, y0, x1, y1))
    return viol


def _blank_pages(doc):
    """Pages with <= 20 characters of extracted text (repo convention from
    tests/test_pdf_report.py::test_no_blank_pages)."""
    return [pno for pno, page in enumerate(doc, 1)
            if len(page.get_text().strip()) <= 20]


def _page_number_problems(doc):
    """Pages 2..N must each carry their own folio 'Page N' (word-boundary
    matched so 'Page 1' never matches inside 'Page 10'). The cover carries no
    folio by repo convention and is skipped."""
    probs = []
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        if not re.search(r"Page %d\b" % pno, page.get_text()):
            probs.append("p%d missing 'Page %d'" % (pno, pno))
    return probs


def _digit_overlaps(page):
    """Spans intersecting the cover's score digits (the gauge draws the score
    as the only pure-numeric span larger than body text)."""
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
                overlaps.append("digits %r overlapped by %r (ix=%.2f iy=%.2f)"
                                % (d["text"], s["text"][:40], ix, iy))
    return overlaps


def _score_digits(page):
    return [s for s in _spans(page)
            if s["text"].strip().isdigit() and s["size"] > 40]


# ---------------- card check: no blank pages ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_no_blank_pages(name):
    doc = _doc(name)
    assert len(doc) >= 2, "report must have a cover plus content pages"
    blanks = _blank_pages(doc)
    assert not blanks, "blank pages: %s" % blanks


# ---------------- card check: page numbers present and sequential ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_page_numbers_present_and_sequential(name):
    doc = _doc(name)
    assert len(doc) >= 2, "report must have a cover plus content pages"
    probs = _page_number_problems(doc)
    assert not probs, "page-number problems: %s" % probs


# ---------------- card check: no span overlapping the cover score digits ----------------

@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_no_span_overlaps_cover_score_digits(name):
    doc = _doc(name)
    overlaps = _digit_overlaps(doc[0])
    assert not overlaps, "cover digit overlaps: %s" % overlaps


# ---------------- card check: every text span within 36pt margins ----------------

@pytest.mark.xfail(
    strict=True,
    reason="header/footer/disclaimer text sits inside the 36pt margin in every render: "
           "engine.py:113,115 header baseline PAGE_H-19 -> span y0~12.5; engine.py:125,127 "
           "footer baseline y=22 -> span y1~771.8; engine.py:310 cover disclaimer line 2 "
           "baseline y=35 -> span y1~758.9; page/coordinates in "
           "docs/coordination/findings/n1-extreme-layout-OC-20.md")
@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_every_text_span_within_36pt_margins(name):
    doc = _doc(name)
    viol = _margin_violations(doc)
    assert not viol, "36pt margin violations (%d):\n%s" % (len(viol), "\n".join(viol))


# ---------------- card check: 25 findings must exceed 20 pages ----------------

def test_findings_25_scenario_input_has_25_rows():
    """Fixture sanity, not the spec check: the scenario must really feed 25 rows."""
    assert len(SCENARIOS["findings_25"][0]["rows"]) == 25


@pytest.mark.xfail(
    strict=True,
    reason="engine caps findings at the six FINDING_TEXT keys (models.py:39-110); "
           "validate_rows drops unknown titles and dedupes (models.py:126-127) and "
           "findings_from_rows (models.py:147-184) can emit at most 6 findings, so the "
           "25-row input renders 10 pages, not >20; engine change out of lane scope; "
           "documented in docs/coordination/findings/n1-extreme-layout-OC-20.md")
def test_25_findings_report_exceeds_20_pages():
    doc = _doc("findings_25")
    assert len(doc) > 20, "25-finding report rendered %d pages; spec requires >20" % len(doc)


# ---------------- scenario-specific assertions ----------------

def test_55_char_domain_rendered_in_full_within_margins():
    assert len(DOMAIN_55) == 55
    doc = _doc("domain_55")
    cover = doc[0]
    assert DOMAIN_55 in cover.get_text(), "55-char domain missing or truncated on cover"
    spans = [s for s in _spans(cover) if DOMAIN_55 in s["text"]]
    assert spans, "domain span not found on cover"
    for s in spans:
        x0, y0, x1, y1 = s["bbox"]
        assert x0 >= MARGIN - TOL and x1 <= PAGE_W - MARGIN + TOL, \
            "domain span crosses horizontal margin: %s" % (s["bbox"],)
        assert y0 >= MARGIN - TOL and y1 <= PAGE_H - MARGIN + TOL, \
            "domain span crosses vertical margin: %s" % (s["bbox"],)


def test_missing_branding_renders_without_placeholders():
    doc = _doc("no_branding")
    all_text = "".join(p.get_text() for p in doc)
    for banned in ("555-", "example.com/book", "placeholder", "lorem", "TODO"):
        assert banned.lower() not in all_text.lower(), banned
    final = doc[len(doc) - 1].get_text()
    assert "Consultation booking available soon" in final, "booking fallback missing"
    assert "Book a Free Consultation" not in all_text, "booking CTA rendered without booking_url"
    assert "Review My Security Score" not in all_text, "score CTA rendered without score_url"


def test_zero_score_renders_zero_digit_and_grade_f():
    doc = _doc("zero_score")
    cover = doc[0]
    digits = [s["text"] for s in _score_digits(cover)]
    assert "0" in digits, "score digit '0' missing on cover, digits=%s" % digits
    assert "Grade F" in cover.get_text()


def test_perfect_score_renders_100_digit_and_grade_a():
    doc = _doc("perfect_100")
    cover = doc[0]
    digits = [s["text"] for s in _score_digits(cover)]
    assert "100" in digits, "score digit '100' missing on cover, digits=%s" % digits
    assert "Grade A" in cover.get_text()


def test_empty_findings_list_renders_no_fabricated_findings():
    doc = _doc("empty_findings")
    all_text = "".join(p.get_text() for p in doc)
    assert "No findings" in all_text, "empty-findings state missing"
    assert "F-01" not in all_text, "fabricated finding id in empty-findings report"
