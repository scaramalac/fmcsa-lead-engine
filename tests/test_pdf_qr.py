import io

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


def _build(branding=None):
    from app.fleetscore.pdfreport.engine import build_report

    return build_report(_snap(), branding or {})


def _all_text(pdf_bytes):
    r = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join((p.extract_text() or "") for p in r.pages)


def _annots(pdf_bytes):
    r = PdfReader(io.BytesIO(pdf_bytes))
    out = []
    for page in r.pages:
        for a in (page.get("/Annots") or []):
            try:
                obj = a.get_object()
            except Exception:
                continue
            uri = None
            action = obj.get("/A")
            if action:
                uri = action.get("/URI")
            out.append({"uri": str(uri) if uri else None, "subtype": str(obj.get("/Subtype"))})
    return out


def test_qr_present_when_enabled_and_valid_https_booking_url():
    branding = {
        "booking_url": "https://example.test/book",
        "qr_enabled": True,
        "advisor_name": "Test Advisor",
    }
    pdf = _build(branding)
    assert pdf[:5] == b"%PDF-"
    text = _all_text(pdf)
    assert "Scan to book" in text
    annots = _annots(pdf)
    assert any(a["uri"] == "https://example.test/book" for a in annots)


def test_qr_absent_when_disabled():
    branding = {
        "booking_url": "https://example.test/book",
        "qr_enabled": False,
    }
    pdf = _build(branding)
    assert pdf[:5] == b"%PDF-"
    text = _all_text(pdf)
    assert "Scan to book" not in text


def test_qr_absent_when_missing_or_non_boolean_flag():
    for branding in [
        {"booking_url": "https://example.test/book"},
        {"booking_url": "https://example.test/book", "qr_enabled": "true"},
        {"booking_url": "https://example.test/book", "qr_enabled": 1},
    ]:
        pdf = _build(branding)
        assert pdf[:5] == b"%PDF-"
        assert "Scan to book" not in _all_text(pdf)


def test_qr_absent_when_booking_url_missing_or_not_https():
    for branding in [
        {"qr_enabled": True},
        {"qr_enabled": True, "booking_url": ""},
        {"qr_enabled": True, "booking_url": "http://example.test/book"},
        {"qr_enabled": True, "booking_url": "mailto:test@example.test"},
        {"qr_enabled": True, "booking_url": "javascript:alert(1)"},
        {"qr_enabled": True, "booking_url": "https://user@example.test/book"},
    ]:
        pdf = _build(branding)
        assert pdf[:5] == b"%PDF-"
        assert "Scan to book" not in _all_text(pdf)


def test_pdf_still_valid_with_qr_enabled():
    branding = {
        "booking_url": "https://example.test/book",
        "qr_enabled": True,
        "score_url": "https://example.test/score",
        "phone": "555-0100",
        "email": "advisor@example.test",
        "website": "https://example.test",
    }
    pdf = _build(branding)
    r = PdfReader(io.BytesIO(pdf))
    assert len(r.pages) >= 5
    for page in r.pages:
        assert page.mediabox.width == 612 and page.mediabox.height == 792


def test_qr_failure_never_breaks_report():
    """n2-02 F3: an unexpected QR-path exception must degrade to no-QR, never 500."""
    import app.fleetscore.pdfreport.qr as qrmod
    import app.fleetscore.pdfreport.engine as eng
    orig = qrmod.qr_for_branding
    def boom(*a, **k):
        raise RuntimeError("synthetic qr failure")
    # engine imports the symbol inside the function — patch the module attribute
    qrmod.qr_for_branding = boom
    try:
        pdf = eng.build_report({"domain": "example.test", "rows": [], "generated": "x", "report_id": "t"},
                               {"booking_url": "https://x.test/book", "qr_enabled": True})
        assert pdf[:5] == b"%PDF-"
    finally:
        qrmod.qr_for_branding = orig
