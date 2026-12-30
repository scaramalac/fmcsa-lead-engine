"""n2-05: PDF cross-element overlap deep check (OC-15, verify-only).

Renders the six extreme-layout scenarios (reused from tests/test_pdf_extreme_layout.py)
plus a dense Section 9 contact case, and measures bbox intersections for every pair of
text spans on every page (pymupdf). Text-vs-text only; intentional text-over-drawing
(e.g. white text on navy bands) is not a text-span overlap and is excluded by design.
Any collision is reported with page and measured coordinates.
"""
from __future__ import annotations

import io
from dataclasses import dataclass

import pymupdf
import pytest

from app.fleetscore.pdfreport.engine import build_report
from tests.test_pdf_extreme_layout import SCENARIOS, _snap, ROWS_MID, ROWS_ZERO, DOMAIN_55

TOL = 0.5  # pt; real intersections must exceed this in both axes


@dataclass
class Span:
    page: int
    text: str
    bbox: tuple[float, float, float, float]
    size: float
    font: str


def _spans(doc: pymupdf.Document) -> list[Span]:
    out: list[Span] = []
    for pno, page in enumerate(doc, 1):
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "")
                    if not text.strip():
                        continue
                    x0, y0, x1, y1 = span["bbox"]
                    out.append(Span(pno, text, (x0, y0, x1, y1), float(span.get("size", 0)), str(span.get("font", ""))))
    return out


def _overlaps(spans: list[Span]) -> list[dict]:
    res = []
    for i in range(len(spans)):
        a = spans[i]
        ax0, ay0, ax1, ay1 = a.bbox
        for j in range(i + 1, len(spans)):
            b = spans[j]
            if a.page != b.page:
                continue
            bx0, by0, bx1, by1 = b.bbox
            ix = min(ax1, bx1) - max(ax0, bx0)
            iy = min(ay1, by1) - max(ay0, by0)
            if ix > TOL and iy > TOL:
                res.append({
                    "page": a.page,
                    "ix": ix,
                    "iy": iy,
                    "area": ix * iy,
                    "a_text": a.text,
                    "a_bbox": a.bbox,
                    "a_size": a.size,
                    "a_font": a.font,
                    "b_text": b.text,
                    "b_bbox": b.bbox,
                    "b_size": b.size,
                    "b_font": b.font,
                })
    res.sort(key=lambda r: (-r["area"], r["page"]))
    return res


def _render_doc(snapshot, branding):
    pdf = build_report(snapshot, branding)
    return pymupdf.open(stream=pdf, filetype="pdf")


def _format_collision(c: dict) -> str:
    return (
        f"p{c['page']} area={c['area']:.2f} ix={c['ix']:.2f} iy={c['iy']:.2f} | "
        f"A {c['a_text']!r} bbox={[round(x,2) for x in c['a_bbox']]} size={c['a_size']:.1f} font={c['a_font']} || "
        f"B {c['b_text']!r} bbox={[round(x,2) for x in c['b_bbox']]} size={c['b_size']:.1f} font={c['b_font']}"
    )


# ---- the 6 named scenarios (reused fixtures) ----

SCENARIO_NAMES = ["findings_25", "domain_55", "no_branding", "zero_score", "perfect_100", "empty_findings"]


@pytest.mark.parametrize("name", SCENARIO_NAMES)
def test_no_text_span_collisions_named_scenarios(name):
    snap, branding = SCENARIOS[name]
    doc = _render_doc(snap, branding)
    cols = _overlaps(_spans(doc))
    assert not cols, "text-span collisions:\n" + "\n".join(_format_collision(c) for c in cols[:30])


# ---- densest case: Section 9 final page with ALL contact fields set (phone+email+website+qr) ----

DENSE_BRANDING = {
    "advisor_name": "Jane Alexandra Longname-Smith",
    "advisor_title": "Principal Cybersecurity Advisor, Fleet Risk Practice",
    "booking_url": "https://score.test-example.com/book/very-long-token-abcdefghijklmnopqrstuvwx",
    "score_url": "https://score.test-example.com/score/receipt-very-long-token-abcdefghijklmnop",
    "phone": "+1 (555) 867-5309 ext 20455",
    "email": "very.long.address+dispatch-tagline@subdomain.very-long-example-carrier-company.com",
    "website": "https://www.very-long-example-carrier-company-name.com/security/assessment",
    "qr_url": "https://score.test-example.com/book/very-long-token-abcdefghijklmnopqrstuvwx",
    "brand_name": "FleetSecure Long-Name Security Partners LLC",
    "confidential_label": "CONFIDENTIAL - PREPARED FOR ACME TRANSPORTATION & LOGISTICS HOLDINGS INC.",
}


def test_no_text_span_collisions_section9_all_contact_fields():
    """Densest Section 9: all contact fields set including QR/booking link."""
    doc = _render_doc(_snap(ROWS_ZERO), DENSE_BRANDING)
    # sanity: confirm we actually rendered the contact fields
    all_text = "\n".join(page.get_text() for page in doc)
    for needle in ["+1 (555) 867-5309", "very.long.address+dispatch-tagline@", "very-long-example-carrier-company-name.com/security/assessment", "Book a Free Consultation"]:
        assert needle in all_text, f"expected dense contact content missing: {needle}"
    cols = _overlaps(_spans(doc))
    assert not cols, "text-span collisions:\n" + "\n".join(_format_collision(c) for c in cols[:30])


def test_no_text_span_collisions_long_domain_footer_near_page_number():
    """Long 55-char domain in footer near 'Page N of M' (all pages)."""
    snap, branding = SCENARIOS["domain_55"]
    doc = _render_doc(snap, branding)
    # footer appears on content pages (page >=2)
    footer_domain_cols = []
    for c in _overlaps(_spans(doc)):
        texts = (c["a_text"], c["b_text"])
        if any(DOMAIN_55[:20] in t for t in texts) or any("Page " in t for t in texts):
            footer_domain_cols.append(c)
    # report any collision involving domain/footer/page number specifically
    assert not footer_domain_cols, "footer/domain/page-number collisions:\n" + "\n".join(_format_collision(c) for c in footer_domain_cols)


def test_no_text_span_collisions_long_email_in_section9():
    """Explicit long-email contact block check (Section 9 page)."""
    branding = dict(DENSE_BRANDING)
    branding["email"] = "extremely.long.firstname.middlename.lastname+security-assessment-2026@regional-operations.very-long-example-carrier-company.com"
    branding["website"] = "https://operations.regional.very-long-example-carrier-company.com/security/email-dns-assessment"
    branding["phone"] = "+1 (800) 555-0199 extension 123456"
    doc = _render_doc(_snap(ROWS_MID, domain=DOMAIN_55), branding)
    all_text = "\n".join(page.get_text() for page in doc)
    assert "extremely.long.firstname.middlename.lastname+security-assessment-2026@" in all_text
    cols = _overlaps(_spans(doc))
    assert not cols, "text-span collisions:\n" + "\n".join(_format_collision(c) for c in cols[:30])


def test_section9_contact_render_image_evidence(tmp_path):
    """Render Section 9 (last page) of densest case to image for manual-inspection evidence.

    No text-vs-text collisions were found by bbox measurement; this test writes the
    rendered image so the finding can reference visual verification.
    """
    doc = _render_doc(_snap(ROWS_ZERO), DENSE_BRANDING)
    last = doc[-1]
    pix = last.get_pixmap(dpi=144)
    out = tmp_path / "section9_dense.png"
    pix.save(str(out))
    assert out.exists() and out.stat().st_size > 1000
    # Also assert no collisions (measurement is the real check)
    cols = _overlaps(_spans(doc))
    assert not cols, "text-span collisions:\n" + "\n".join(_format_collision(c) for c in cols[:30])
