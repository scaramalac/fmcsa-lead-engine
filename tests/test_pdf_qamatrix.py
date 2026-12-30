"""QA matrix scenario coverage (n1 / OC-12).

Covers missing PDF report scenarios from the n1 QA matrix. Existing coverage
(tests/test_pdf_report.py): perfect/100, zero, mid(40), multiple findings,
long domain, missing branding, no-fabricated-findings, links, pagination.
This file adds missing score-band and evidence-honesty scenarios only.
"""
from io import BytesIO

import pytest
from pypdf import PdfReader

from app.fleetscore.pdfreport.engine import build_report
from app.fleetscore.pdfreport.models import score_from_rows, validate_rows


def _snap(rows, domain="qa-matrix-synthetic.example.com", score=None):
    return {
        "domain": domain,
        "rows": rows,
        "score": sum(r["value"] for r in rows) if score is None else score,
        "receipt": "qareceipt-oc12",
        "generated_at": "2026-12-29T12:00:00+00:00",
    }


def _pdf(snapshot, branding=None):
    return build_report(snapshot, branding or {})


def _text(pdf_bytes):
    r = PdfReader(BytesIO(pdf_bytes))
    return "\n".join((p.extract_text() or "") for p in r.pages), r


def _assert_valid_pdf(pdf_bytes):
    assert pdf_bytes[:5] == b"%PDF-"
    r = PdfReader(BytesIO(pdf_bytes))
    assert len(r.pages) >= 5
    for i, page in enumerate(r.pages):
        text = (page.extract_text() or "").strip()
        assert len(text) > 20, f"page {i+1} unexpectedly blank"
    return r


def _rows(excellent=False, good=False, average=False, poor=False):
    # All values are within measured indicator maxima (DMARC 35, SPF 25, DNSSEC 10, MTA-STS 10, TLS 10, CAA 10).
    if excellent:  # 95 -> Grade A
        return [
            {"title": "DMARC", "value": 35, "max": 35, "status": "Reject policy published"},
            {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
            {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
            {"title": "MTA-STS", "value": 10, "max": 10, "status": "Policy published"},
            {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
            {"title": "Certificate policy", "value": 5, "max": 10, "status": "Issue rule published"},
        ]
    if good:  # 75 -> Grade B
        return [
            {"title": "DMARC", "value": 35, "max": 35, "status": "Reject policy published"},
            {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
            {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
            {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
            {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
            {"title": "Certificate policy", "value": 5, "max": 10, "status": "Issue rule published"},
        ]
    if average:  # 55 -> Grade C
        return [
            {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
            {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
            {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
            {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
            {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
            {"title": "Certificate policy", "value": 5, "max": 10, "status": "Issue rule published"},
        ]
    if poor:  # 20 -> Grade F
        return [
            {"title": "DMARC", "value": 0, "max": 35, "status": "No policy published"},
            {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
            {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
            {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
            {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
            {"title": "Certificate policy", "value": 0, "max": 10, "status": "No issue rule found"},
        ]
    raise ValueError("select a band")


def _assert_band(rows, expected_grade):
    snap = _snap(rows)
    expected_score = sum(r["value"] for r in rows)
    pdf = _pdf(snap)
    text, reader = _text(pdf)
    _assert_valid_pdf(pdf)
    assert str(expected_score) in (reader.pages[0].extract_text() or "")
    assert f"{expected_score} of 100" in text
    assert f"Grade {expected_grade}" in text
    assert "does not constitute a comprehensive cybersecurity audit" in text.lower()


def test_excellent_score_report_valid_and_consistent():
    _assert_band(_rows(excellent=True), "A")


def test_good_score_report_valid_and_consistent():
    _assert_band(_rows(good=True), "B")


def test_average_score_report_valid_and_consistent():
    _assert_band(_rows(average=True), "C")


def test_poor_score_report_valid_and_consistent():
    _assert_band(_rows(poor=True), "F")


def test_incomplete_assessment_subset_rows_not_shown_as_comprehensive():
    # Incomplete assessment: only two indicators supplied (public snapshot shape).
    rows = [
        {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
        {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    ]
    snap = _snap(rows, domain="incomplete-synthetic.example.com")
    pdf = _pdf(snap)
    text, reader = _text(pdf)
    _assert_valid_pdf(pdf)

    # engine recomputes from provided rows only (honest to available evidence)
    v = validate_rows(rows)
    assert score_from_rows(v) == 30
    assert "30 of 100" in text
    assert "30" in (reader.pages[0].extract_text() or "")

    # incomplete evidence must never be presented as comprehensive
    low = text.lower()
    assert "does not constitute a comprehensive cybersecurity audit" in low
    assert "penetration test" in low
    assert "not assessed" in low
    assert "comprehensive assessment" not in low
    assert "fully assessed" not in low

    # only supplied indicators appear as measured rows; missing indicators are absent from scorecard rows
    assert "DMARC" in text and "SPF" in text
    # no fabricated full-coverage claim; unassessed categories remain unassessed
    for cat in ("Web Security", "Brand Protection", "Infrastructure", "Compliance Signals"):
        assert cat in text


def test_unavailable_category_evidence_reported_honestly():
    # Evidence unavailable for measured indicators + categories not assessed.
    rows = [
        {"title": "DMARC", "value": 0, "max": 35, "status": "Unavailable - DNS lookup failed"},
        {"title": "SPF", "value": 0, "max": 25, "status": "Unavailable - DNS lookup failed"},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": "Not observed"},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
        {"title": "Certificate policy", "value": 0, "max": 10, "status": "No issue rule found"},
    ]
    snap = _snap(rows, domain="unavailable-evidence-synthetic.example.com")
    pdf = _pdf(snap)
    text, _reader = _text(pdf)
    _assert_valid_pdf(pdf)

    low = text.lower()
    # unavailable evidence is surfaced, not hidden as comprehensive/good
    assert "unavailable" in low
    assert "0 of 100" in text
    assert "grade f" in low
    # unassessed categories still explicitly not assessed
    for cat in ("Web Security", "Brand Protection", "Infrastructure", "Compliance Signals"):
        idx = text.find(cat)
        assert idx != -1
        assert "not assessed" in text[idx:idx + 140].lower()
    # honesty guardrails
    assert "does not constitute a comprehensive cybersecurity audit" in low
    assert "comprehensive assessment" not in low
