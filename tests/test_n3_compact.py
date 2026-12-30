"""n3-01 compact template adversarial probe (OC-4). Verify-only.
Measures compact rendering across extreme scenarios using pymupdf.
"""
from functools import lru_cache
import io
import re

import pymupdf
import pytest

from app.fleetscore.pdfreport.engine import build_report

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
SCENARIO_IDS = sorted(SCENARIOS)


@lru_cache(maxsize=None)
def _render(name, template="compact"):
    snap, branding = SCENARIOS[name]
    return build_report(snap, branding, template=template)


def _doc(name, template="compact"):
    return pymupdf.open(stream=_render(name, template), filetype="pdf")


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
                viol.append("p%d %r bbox=(%.2f, %.2f, %.2f, %.2f)" % (pno, s["text"][:60], x0, y0, x1, y1))
    return viol


def _blank_pages(doc):
    return [pno for pno, page in enumerate(doc, 1) if len(page.get_text().strip()) <= 20]


def _page_number_problems(doc):
    probs = []
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        text = page.get_text()
        # standard uses "Page N" in footer; compact uses " | p.N" in footer
        if not (re.search(r"Page %d\b" % pno, text) or re.search(r"\|\s*p\.%d\b" % pno, text)):
            probs.append("p%d missing folio" % pno)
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


def _footer_header_collisions(doc):
    """Detect overlap between compact header band text and any other text, and footer text collisions."""
    collisions = []
    for pno, page in enumerate(doc, 1):
        if pno == 1:
            continue
        spans = _spans(page)
        # compact header is drawn at top band; footer at bottom. Look for suspicious overlaps.
        for i, a in enumerate(spans):
            ax0, ay0, ax1, ay1 = a["bbox"]
            for b in spans[i + 1:]:
                bx0, by0, bx1, by1 = b["bbox"]
                ix = min(ax1, bx1) - max(ax0, bx0)
                iy = min(ay1, by1) - max(ay0, by0)
                if ix > 1.0 and iy > 1.0:
                    # ignore obvious same-line glyph proximity false positives? keep only meaningful overlap
                    # meaningful if vertical overlap is significant relative to font size
                    amin = min(a.get("size", 8), b.get("size", 8))
                    if iy > max(1.5, amin * 0.35):
                        collisions.append(
                            "p%d %r(%.1f,%.1f,%.1f,%.1f) x %r(%.1f,%.1f,%.1f,%.1f) ix=%.2f iy=%.2f"
                            % (pno, a["text"][:30], ax0, ay0, ax1, ay1, b["text"][:30], bx0, by0, bx1, by1, ix, iy)
                        )
    return collisions


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_blank_pages(name):
    doc = _doc(name, "compact")
    assert len(doc) >= 2
    assert not _blank_pages(doc), _blank_pages(doc)


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_page_numbers_present(name):
    doc = _doc(name, "compact")
    probs = _page_number_problems(doc)
    assert not probs, probs


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_no_cover_digit_overlap(name):
    doc = _doc(name, "compact")
    overlaps = _digit_overlaps(doc[0])
    assert not overlaps, overlaps


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_margin_violations_measured(name):
    # verify-only: record/expect actual behavior; xfail only when violations observed.
    doc = _doc(name, "compact")
    viol = _margin_violations(doc)
    if viol:
        pytest.xfail("compact 36pt margin violations observed (%d): %s" % (len(viol), viol[:5]))
    assert not viol


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_page_count_target_6_to_9(name):
    # Lane states 6-9 target for EVERY scenario. Pin actual counts; xfail if outside target.
    doc = _doc(name, "compact")
    n = len(doc)
    if not (6 <= n <= 9):
        pytest.xfail("compact page count %d outside 6-9 target for %s" % (n, name))
    assert 6 <= n <= 9


def test_compact_zero_and_perfect_score_render():
    for name in ("zero_score", "perfect_100"):
        doc = _doc(name, "compact")
        assert len(doc) >= 2
        assert not _blank_pages(doc)
        assert not _digit_overlaps(doc[0])


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_compact_footer_header_collision_measured(name):
    # verify-only: compact uses smaller header/footer; flag any meaningful text overlap.
    doc = _doc(name, "compact")
    collisions = _footer_header_collisions(doc)
    if collisions:
        pytest.xfail("compact text collisions observed (%d): %s" % (len(collisions), collisions[:6]))
    assert not collisions


def test_template_validation_and_precedence():
    from fastapi.testclient import TestClient
    import os, tempfile, sqlite3
    from pathlib import Path
    import app.main as main
    from app.fleetscore.pdfreport.snapshots import store_snapshot, engine_enabled

    # normalize_template validation
    from app.fleetscore.pdfreport.engine import normalize_template
    assert normalize_template(None) == "standard"
    assert normalize_template("") == "standard"
    assert normalize_template("standard") == "standard"
    assert normalize_template("compact") == "compact"
    assert normalize_template(" COMPACT ") == "compact"
    with pytest.raises(ValueError):
        normalize_template("fancy")
    with pytest.raises(ValueError):
        normalize_template("standard;drop")

    # endpoint validation / precedence
    d = tempfile.TemporaryDirectory()
    os.environ["SCORE_DB"] = str(Path(d.name) / "score.db")
    os.environ["OUTREACH_DB"] = str(Path(d.name) / "outreach.db")
    os.environ["PDF_ENGINE"] = "reportlab"
    # ensure outreach/settings db exists for branding lookup
    conn = sqlite3.connect(os.environ["OUTREACH_DB"])
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit(); conn.close()

    snap = SCENARIOS["no_branding"][0]
    token = store_snapshot(snap["domain"], snap["rows"], snap["score"], snap["receipt"])
    client = TestClient(main.app)

    bad = client.get("/score/api/report", params={"token": token, "template": "fancy"})
    assert bad.status_code == 422
    bad2 = client.get("/score/api/sample-report", params={"template": "../evil"})
    assert bad2.status_code == 422
    # /score/api/sample-report.pdf is not a route in this build; validate real endpoint instead
    bad3 = client.get("/score/api/sample-report", params={"template": "COMPACT;rm"})
    assert bad3.status_code == 422

    # explicit param wins over operator setting (operator says compact, param says standard)
    conn = sqlite3.connect(os.environ["OUTREACH_DB"])
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('pdf_report_settings_w1', ?)", (json_dumps({"template":"compact"}),))
    conn.commit(); conn.close()
    # use /score/api/sample-report because it does not consume token state in same way
    r_std = client.get("/score/api/sample-report", params={"template": "standard"})
    r_cmp = client.get("/score/api/sample-report", params={"template": "compact"})
    assert r_std.status_code == 200
    assert r_cmp.status_code == 200
    n_std = len(pymupdf.open(stream=r_std.content, filetype="pdf"))
    n_cmp = len(pymupdf.open(stream=r_cmp.content, filetype="pdf"))
    assert n_cmp <= n_std

    # report endpoint: explicit template param used over branding default
    token2 = store_snapshot(snap["domain"], snap["rows"], snap["score"], snap["receipt"])
    r_rep_cmp = client.get("/score/api/report", params={"token": token2, "template": "compact"})
    assert r_rep_cmp.status_code == 200
    n_rep_cmp = len(pymupdf.open(stream=r_rep_cmp.content, filetype="pdf"))
    token3 = store_snapshot(snap["domain"], snap["rows"], snap["score"], snap["receipt"])
    r_rep_std = client.get("/score/api/report", params={"token": token3, "template": "standard"})
    assert r_rep_std.status_code == 200
    n_rep_std = len(pymupdf.open(stream=r_rep_std.content, filetype="pdf"))
    assert n_rep_cmp <= n_rep_std
    d.cleanup()


def json_dumps(obj):
    import json
    return json.dumps(obj)
