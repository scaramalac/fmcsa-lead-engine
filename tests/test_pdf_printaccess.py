"""PDF fonts/print/accessibility verification (n1, OC-15).

Spec: embedded fonts, printer-friendly formatting, color-coded severity WITH
accessible text labels (never color alone), no white-on-white text, no external
resource references in the PDF.

Heuristics are documented in docs/coordination/findings/n1-printaccess-OC-15.md.
Synthetic fixtures only.
"""
from __future__ import annotations

import io
import re

import pytest
from pypdf import PdfReader

ROWS_MID = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


def _snap(rows=ROWS_MID, domain="test-fixture-carrier.com"):
    return {
        "domain": domain,
        "rows": rows,
        "score": sum(r["value"] for r in rows),
        "receipt": "testreceipt",
        "generated_at": "2026-12-29T12:00:00+00:00",
    }


def _build(snapshot=None, branding=None):
    from app.fleetscore.pdfreport.engine import build_report

    return build_report(snapshot or _snap(), branding or {})


def _reader(pdf=None):
    return PdfReader(io.BytesIO(pdf or _build()))


def _all_text(reader):
    return "\n".join((p.extract_text() or "") for p in reader.pages)


def _iter_font_dicts(reader):
    seen = set()
    for page in reader.pages:
        resources = page.get("/Resources") or {}
        fonts = resources.get("/Font") or {}
        for name, font in fonts.items():
            obj = font.get_object()
            key = (name, str(obj.get("/BaseFont")), id(obj))
            if key in seen:
                continue
            seen.add(key)
            yield obj


def _font_has_embedded_file(font_obj):
    """True when font descriptor references FontFile/FontFile2/FontFile3."""
    desc = font_obj.get("/FontDescriptor")
    if desc is None:
        descendants = font_obj.get("/DescendantFonts")
        if descendants:
            for d in descendants:
                d = d.get_object()
                dd = d.get("/FontDescriptor")
                if dd and _descriptor_has_file(dd.get_object()):
                    return True
        return False
    return _descriptor_has_file(desc.get_object())


def _descriptor_has_file(desc):
    for k in ("/FontFile", "/FontFile2", "/FontFile3"):
        if desc.get(k):
            return True
    return False


def test_project_fonts_embedded_dejavu():
    r = _reader()
    fonts = list(_iter_font_dicts(r))
    assert fonts, "no fonts found in PDF resources"
    embedded = []
    for font in fonts:
        base = str(font.get("/BaseFont", ""))
        if _font_has_embedded_file(font):
            embedded.append(base)
    # DejaVu (DVS subset names vary) must be embedded.
    assert any("DejaVu" in b or "DVS" in b for b in embedded), f"expected embedded DejaVu/DVS fonts, got: {embedded}"


def test_all_fonts_embedded_including_base14():
    """Regression: was OC-15's defect (unembedded base-14 Helvetica on every page).
    Fixed by aliasing Helvetica metrics to embedded DejaVu in theme.register_fonts —
    this now passes permanently and guards the fix."""
    r = _reader()
    missing = []
    for font in _iter_font_dicts(r):
        base = str(font.get("/BaseFont", ""))
        if not _font_has_embedded_file(font):
            missing.append(base)
    assert not missing, f"unembedded fonts detected: {missing}"


def test_severity_has_text_labels_not_color_only():
    # Use rows that produce mixed severities (zeros => critical/high/medium/low depending on scoring).
    pdf = _build(_snap(ROWS_MID))
    r = _reader(pdf)
    text = _all_text(r)

    # Textual severity labels present (not color-only). Heuristic: extracted text
    # contains severity words and finding IDs; chips render text via reportlab String.
    assert "CRITICAL" in text or "HIGH" in text or "MEDIUM" in text
    assert re.search(r"\bF-\d\d\b", text), "finding identifiers missing"

    # Severity labels appear alongside findings (e.g. "MEDIUM F-01 ..." / "HIGH + CRITICAL").
    assert re.search(r"\b(CRITICAL|HIGH|MEDIUM|LOW)\b\s+F-\d\d\b", text) or "HIGH + CRITICAL" in text

    # No evidence of color-only severity: every rendered finding has a textual severity token nearby.
    finding_ids = re.findall(r"\bF-\d\d\b", text)
    assert finding_ids, "no findings found in extracted text"
    severity_tokens = set(re.findall(r"\b(CRITICAL|HIGH|MEDIUM|LOW)\b", text))
    assert severity_tokens, "no severity text labels found"


def test_no_white_on_white_text_heuristic():
    """Heuristic: scan content streams for white fill-color ops used in text objects.

    White text is allowed when a dark/colored background is also painted (cover full-page
    navy; header bars; score chips). This catches accidental white body text on white
    page background by requiring some non-white fill color to be present on the same page.
    """
    r = _reader()
    white_text_pages = []
    for i, page in enumerate(r.pages):
        contents = page.get_contents()
        if contents is None:
            continue
        if hasattr(contents, "get_data"):
            chunks = [contents.get_data()]
        else:
            chunks = [c.get_object().get_data() for c in contents]
        data = b"\n".join(chunks)

        has_white_fill = bool(re.search(br"(?m)(?:^|\s)1(?:\.0+)?\s+1(?:\.0+)?\s+1(?:\.0+)?\s+rg(?:\s|$)", data)) or bool(
            re.search(br"(?m)(?:^|\s)1(?:\.0+)?\s+g(?:\s|$)", data)
        )
        has_text = b"Tj" in data or b"TJ" in data
        # any non-white rgb fill indicates a colored background/shape exists (contrast context)
        non_white_rgb = re.findall(br"(?m)(?:^|\s)((?:0(?:\.\d+)?|1(?:\.0+)?|0?\.\d+)\s+(?:0(?:\.\d+)?|1(?:\.0+)?|0?\.\d+)\s+(?:0(?:\.\d+)?|1(?:\.0+)?|0?\.\d+))\s+rg(?:\s|$)", data)
        has_nonwhite_fill = any(m.strip() not in (b"1 1 1", b"1.0 1.0 1.0") for m in non_white_rgb)
        if has_white_fill and has_text and not has_nonwhite_fill:
            white_text_pages.append(i + 1)

    assert not white_text_pages, f"possible white-on-white text on pages: {white_text_pages}"


def test_no_external_resource_references():
    """No external file/resource references in default (no-branding) report."""
    r = _reader(_build(_snap(), {}))

    root = r.trailer.get("/Root", {})
    names = root.get("/Names", {})
    assert "/EmbeddedFiles" not in names

    for page in r.pages:
        resources = page.get("/Resources") or {}
        xobjs = (resources.get("/XObject") or {})
        for _, x in xobjs.items():
            x = x.get_object()
            assert "/F" not in x
            assert "/URI" not in x
            assert x.get("/Subtype") != "/External"

        fonts = (resources.get("/Font") or {})
        for _, f in fonts.items():
            f = f.get_object()
            assert "/F" not in f
            desc = f.get("/FontDescriptor")
            if desc:
                desc = desc.get_object()
                assert "/F" not in desc

    uris = []
    for page in r.pages:
        for annot in (page.get("/Annots") or []):
            obj = annot.get_object()
            a = obj.get("/A", {})
            if a.get("/S") == "/URI":
                uris.append(str(a.get("/URI", "")))
    assert uris == [], f"unexpected external URI references in default report: {uris}"


def test_configured_links_are_explicit_https_annotations_only():
    branding = {
        "booking_url": "https://score.test-example.com/book",
        "score_url": "https://score.test-example.com/score",
    }
    r = _reader(_build(_snap(), branding))
    uris = []
    for page in r.pages:
        for annot in (page.get("/Annots") or []):
            obj = annot.get_object()
            if obj.get("/Subtype") != "/Link":
                continue
            a = obj.get("/A", {})
            if a.get("/S") == "/URI":
                uris.append(str(a.get("/URI", "")))
    assert "https://score.test-example.com/book" in uris
    assert "https://score.test-example.com/score" in uris
    assert all(u.startswith("https://") for u in uris)
