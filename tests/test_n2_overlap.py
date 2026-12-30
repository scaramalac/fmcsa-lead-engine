"""PDF cross-element text-overlap deep check (n2-05, OC-6, verify-only).

Renders the six extreme-layout scenarios (reused from test_pdf_extreme_layout.py)
plus a dense Section 9 case (all contact fields set + long email/domain) and
measures bbox intersections for EVERY pair of text spans on EVERY page using
pymupdf. Text-vs-text only. Any collision is reported with measured coordinates.

No engine fixes. No weakened assertions.
"""
from functools import lru_cache

import pymupdf
import pytest

from app.fleetscore.pdfreport.engine import build_report

# --- fixtures reused from tests/test_pdf_extreme_layout.py (n1-01) ---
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
DOMAIN_55 = "y" * 51 + ".com"  # 55 chars, reused from extreme-layout lane


def _rows_25():
    return [dict(ROWS_ZERO[i % 6]) for i in range(25)]


def _snap(rows, domain="test-fixture-carrier.com"):
    return {
        "domain": domain,
        "rows": rows,
        "score": sum(r["value"] for r in rows),
        "receipt": "n2-overlap-receipt",
        "generated_at": "2026-12-29T12:00:00+00:00",
    }


SCENARIOS = {
    "findings_25": (_snap(_rows_25()), None),
    "domain_55": (_snap(ROWS_MID, domain=DOMAIN_55), None),
    "no_branding": (_snap(ROWS_MID), {}),
    "zero_score": (_snap(ROWS_ZERO), None),
    "perfect_100": (_snap(ROWS_FULL), None),
    "empty_findings": (_snap([]), None),
}

# Dense Section 9: ALL contact fields set (phone+email+website) + booking_url => QR rendered.
# Also exercises long email and a long domain in the footer ("Page N" line) on every page.
LONG_EMAIL = "very.long.operations-contact+security-notifications@extremely-long-subdomain.carrier-example-operations.com"
LONG_DOMAIN = "a" * 45 + ".very-long-transport-carrier-domain-example.com"
DENSE_BRANDING = {
    "advisor_name": "Stanislaw \"Stan\" Scaramalaczkiewicz-Longname",
    "advisor_title": "Founder & Principal Cybersecurity Advisor, Fleet Security Practice",
    "booking_url": "https://example.test/book/consultation?source=pdf&campaign=n2-overlap-dense",
    "score_url": "https://example.test/score/report?domain=example&ref=n2",
    "phone": "+1 (555) 867-5309 ext. 2048",
    "email": LONG_EMAIL,
    "website": "https://www.extremely-long-subdomain.carrier-example-operations.com/security/consultation",
    "report_title": "Cybersecurity Assessment Report — Extended Carrier Operations Edition",
    "footer_text": "Confidential — prepared for " + LONG_DOMAIN,
    "prepared_by": "Truck CyberOps Security Assessment Division",
}
SCENARIOS["dense_sec9_all_contacts"] = (_snap(ROWS_MID, domain=LONG_DOMAIN), DENSE_BRANDING)

SCENARIO_IDS = sorted(SCENARIOS)


@lru_cache(maxsize=None)
def _render(name):
    snap, branding = SCENARIOS[name]
    return build_report(snap, branding)


def _doc(name):
    return pymupdf.open(stream=_render(name), filetype="pdf")


def _spans(page):
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "")
                if text.strip():
                    out.append(span)
    return out


def _text_collisions(doc, scenario):
    """Return text-vs-text bbox intersections with measured coordinates.

    Excludes only epsilon-touching edges (<=0.5pt overlap) to avoid float-noise
    false positives; real collisions are reported. Intentional layering is not
    auto-filtered (there is no text-on-text intentional layering in this PDF) -
    any hit is reported for inspection.
    """
    collisions = []
    for pno, page in enumerate(doc, 1):
        sp = _spans(page)
        for i in range(len(sp)):
            for j in range(i + 1, len(sp)):
                a, b = sp[i], sp[j]
                ax0, ay0, ax1, ay1 = a["bbox"]
                bx0, by0, bx1, by1 = b["bbox"]
                ix0, iy0 = max(ax0, bx0), max(ay0, by0)
                ix1, iy1 = min(ax1, bx1), min(ay1, by1)
                iw, ih = ix1 - ix0, iy1 - iy0
                if iw <= 0.5 or ih <= 0.5:
                    continue
                collisions.append({
                    "scenario": scenario,
                    "page": pno,
                    "a_text": a["text"],
                    "a_bbox": tuple(round(x, 3) for x in a["bbox"]),
                    "a_size": round(float(a["size"]), 3),
                    "a_font": a.get("font"),
                    "a_color": a.get("color"),
                    "b_text": b["text"],
                    "b_bbox": tuple(round(x, 3) for x in b["bbox"]),
                    "b_size": round(float(b["size"]), 3),
                    "b_font": b.get("font"),
                    "b_color": b.get("color"),
                    "intersect_bbox": (round(ix0, 3), round(iy0, 3), round(ix1, 3), round(iy1, 3)),
                    "intersect_w_h_area": (round(iw, 3), round(ih, 3), round(iw * ih, 3)),
                })
    return collisions


def _fmt(collisions):
    lines = []
    for c in collisions:
        lines.append(
            f"[{c['scenario']} p{c['page']}] area={c['intersect_w_h_area'][2]} "
            f"w={c['intersect_w_h_area'][0]} h={c['intersect_w_h_area'][1]} "
            f"A={c['a_text']!r} a_bbox={c['a_bbox']} size={c['a_size']} "
            f"B={c['b_text']!r} b_bbox={c['b_bbox']} size={c['b_size']}"
        )
    return "\n".join(lines)


# ---------------- six named scenarios ----------------

@pytest.mark.parametrize("name", [s for s in SCENARIO_IDS if s != "dense_sec9_all_contacts"])
def test_six_scenarios_no_text_text_collisions(name):
    doc = _doc(name)
    collisions = _text_collisions(doc, name)
    assert not collisions, f"text-vs-text collisions ({len(collisions)}):\n{_fmt(collisions)}"


# ---------------- dense Section 9 / long email / long footer domain ----------------

def test_dense_sec9_footer_has_no_text_collision_with_page_number():
    """Long domain in footer_text must not collide with the 'Page N' folio."""
    doc = _doc("dense_sec9_all_contacts")
    collisions = _text_collisions(doc, "dense_sec9_all_contacts")
    footer_page_collisions = [
        c for c in collisions
        if ("Page " in c["a_text"] or "Page " in c["b_text"])
        and (c["a_bbox"][1] > 740 or c["b_bbox"][1] > 740)
    ]
    assert not footer_page_collisions, (
        f"footer/page-number collisions ({len(footer_page_collisions)}):\n{_fmt(footer_page_collisions)}"
    )


def test_dense_sec9_contact_block_has_no_text_collision():
    """Section 9 with ALL contact fields (phone+email+website) + QR must not have
    text-vs-text collisions on the final page."""
    doc = _doc("dense_sec9_all_contacts")
    last = len(doc)
    collisions = [c for c in _text_collisions(doc, "dense_sec9_all_contacts") if c["page"] == last]
    assert not collisions, f"Section 9 text collisions ({len(collisions)}):\n{_fmt(collisions)}"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "dense long-domain cover: domain text span collides with score-digit '40' on cover p1. "
        "Measured: A='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.very-long-transport-carrier-domain-example.com' "
        "a_bbox=(54.0, 243.162, 526.581, 252.162) size=9.0 (white on navy) intersects "
        "B='40' b_bbox=(437.514, 223.902, 508.506, 274.902) size=51.0 (white on navy) "
        "intersect_bbox=(437.514, 243.162, 508.506, 252.162) intersect_w_h_area=(70.992, 9.0, 638.928). "
        "Text-vs-text overlap (not intentional layering). Engine change out of lane scope; "
        "see docs/coordination/findings/n2-overlap-OC-6.md."
    ),
)
def test_dense_long_domain_cover_has_no_text_collision():
    doc = _doc("dense_sec9_all_contacts")
    collisions = [c for c in _text_collisions(doc, "dense_sec9_all_contacts") if c["page"] == 1]
    assert not collisions, f"cover text collisions ({len(collisions)}):\n{_fmt(collisions)}"
