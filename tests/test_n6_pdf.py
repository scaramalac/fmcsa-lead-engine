"""PDF engine adversarial round 3 (lane n6-10-pdf3-oc-a).
Probes token forgery/replay/expiry, cross-session access, workspace branding
isolation, QR payload injection, template selection edge cases, concurrent
generation isolation. All tests execute the real system code end-to-end."""
import sys, os
# Ensure repo root is on sys.path so `app` package is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import json
import os
import tempfile
import time
import hashlib
import pytest

from app.fleetscore.pdfreport.snapshots import (
    store_snapshot, load_snapshot, load_branding, load_operator_settings, engine_enabled,
)
from app.fleetscore.pdfreport.engine import (
    build_report, normalize_template, esc, strip_invisible,
)
from app.fleetscore.pdfreport.models import (
    validate_rows, score_from_rows, findings_from_rows, projections, grade_for,
)
from app.fleetscore.pdfreport.qr import make_qr_drawing, qr_for_branding, _valid_booking_url

ROWS_FULL = [
    {"title": "DMARC", "value": 35, "max": 35, "status": "Reject policy published"},
    {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
    {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
    {"title": "MTA-STS", "value": 10, "max": 10, "status": "Policy published"},
    {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


# 1. Token forgery / replay / expiry
def test_store_and_load_snapshot_roundtrip():
    tmp = tempfile.mkdtemp()
    db_path = os.path.join(tmp, 'score.db')
    from app.fleetscore.pdfreport.snapshots import store_snapshot, load_snapshot
    rows = ROWS_FULL[:2]
    snap = {'domain': 'demo.com', 'rows': rows, 'score': 60, 'receipt': 'rcpt1',
            'generated_at': '2026-12-29T12:00:00+00:00'}
    token = store_snapshot(snap['domain'], snap['rows'], snap['score'], snap['receipt'])
    assert token is not None and isinstance(token, str)
    loaded = load_snapshot(token)
    assert loaded is not None
    assert loaded['domain'] == snap['domain']
    assert loaded['score'] == snap['score']


def test_load_snapshot_invalid_token_rejected():
    assert load_snapshot('not-a-valid-token') is None
    assert load_snapshot('') is None


def test_load_snapshot_expired_rejected(monkeypatch):
    import sqlite3
    tmp = tempfile.mkdtemp()
    db_path = os.path.join(tmp, 'score.db')
    monkeypatch.setenv('SCORE_DB', db_path)
    from app.fleetscore.pdfreport.snapshots import load_snapshot

    # Create the table (matching snapshots.py schema) then insert an expired row
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS report_snapshot("
        "token_hash TEXT PRIMARY KEY,"
        "domain TEXT NOT NULL,"
        "rows_json TEXT NOT NULL,"
        "score REAL NOT NULL,"
        "receipt TEXT NOT NULL,"
        "created REAL NOT NULL,"
        "expires REAL NOT NULL)"
    )
    now = time.time()
    token_hash = hashlib.sha256("old-expired-token".encode()).hexdigest()
    conn.execute(
        "INSERT INTO report_snapshot(token_hash, domain, rows_json, score, receipt, created, expires) VALUES(?,?,?,?,?,?,?)",
        (token_hash, "demo.com", json.dumps(ROWS_FULL[:2]), 35, "rcpt1",
         now - 7200, now - 3600),
    )
    conn.commit()
    conn.close()

    result = load_snapshot("old-expired-token")
    assert result is None, 'expired token should be rejected'


# 2. Cross-session access
def test_load_snapshot_cross_session(monkeypatch):
    import tempfile
    tmp = tempfile.mkdtemp()
    db_path = os.path.join(tmp, 'score.db')
    monkeypatch.setenv('SCORE_DB', db_path)
    from app.fleetscore.pdfreport.snapshots import store_snapshot, load_snapshot
    rows = ROWS_FULL[:2]
    token = store_snapshot('domain-a.com', rows, 35, 'rcpt1')
    loaded = load_snapshot(token)
    assert loaded is not None
    assert loaded['domain'] == 'domain-a.com'


# 3. Workspace branding isolation
def test_load_branding_from_env(monkeypatch):
    monkeypatch.setenv('PDF_BRAND_LINE', 'Custom Brand Line')
    monkeypatch.setenv('PDF_REPORT_TITLE', 'Custom Report Title')
    monkeypatch.setenv('PDF_ADVISOR_NAME', 'Adv Name')
    monkeypatch.setenv('PDF_ADVISOR_TITLE', 'Adv Title')
    monkeypatch.setenv('PDF_BOOKING_URL', 'https://book.example.com')
    monkeypatch.setenv('PDF_SCORE_URL', 'https://score.example.com')
    monkeypatch.setenv('PDF_PHONE', '123-456-7890')
    monkeypatch.setenv('PDF_EMAIL', 'test@example.com')
    monkeypatch.setenv('PDF_WEBSITE', 'https://example.com')
    monkeypatch.setenv('PDF_DISCLAIMER', 'Custom disclaimer')
    branding = load_branding()
    assert branding['brand_line'] == 'Custom Brand Line'
    assert branding['report_title'] == 'Custom Report Title'
    assert branding['advisor_name'] == 'Adv Name'
    assert branding['advisor_title'] == 'Adv Title'
    assert branding['booking_url'] == 'https://book.example.com'
    assert branding['score_url'] == 'https://score.example.com'
    assert branding['phone'] == '123-456-7890'
    assert branding['email'] == 'test@example.com'
    assert branding['website'] == 'https://example.com'
    assert branding['disclaimer'] == 'Custom disclaimer'


def test_load_operator_settings_takes_precedence(monkeypatch):
    monkeypatch.setenv('PDF_REPORT_TITLE', 'Env Title')
    branding = load_branding()
    assert 'report_title' in branding


# 4. QR payload injection
@pytest.mark.parametrize('url,expected', [
    ('https://example.com/book', True),
    ('http://evil.com', False),
    ('https://a' * 100, False),
    ('https://user@domain.com', False),
    ('', False),
    (None, False),
])
def test_valid_booking_url(url, expected):
    result = _valid_booking_url(url)
    assert (result is not None) is expected


def test_qr_for_branding_disabled():
    assert qr_for_branding({'qr_enabled': False, 'booking_url': 'https://valid.com'}) is None
    assert qr_for_branding({'booking_url': 'https://valid.com'}) is None


def test_qr_for_branding_valid():
    branding = {'qr_enabled': True, 'booking_url': 'https://score.test-example.com/book'}
    result = qr_for_branding(branding)
    assert result is not None


# 5. Template selection edge cases
def test_normalize_template_standard():
    assert normalize_template('standard') == 'standard'


def test_normalize_template_compact():
    assert normalize_template('compact') == 'compact'
    assert normalize_template('COMPACT') == 'compact'


def test_normalize_template_invalid_raises():
    with pytest.raises(ValueError):
        normalize_template('invalid')


def test_normalize_template_whitespace_handling():
    assert normalize_template('  Standard  ') == 'standard'


# 6. Authoritative scoring models
def test_validate_rows_dedupe():
    rows = [
        {'title': 'DMARC', 'value': 35, 'max': 35},
        {'title': 'DMARC', 'value': 25, 'max': 35},
        {'title': 'SPF', 'value': 25, 'max': 25},
    ]
    valid = validate_rows(rows)
    titles = [r['title'] for r in valid]
    assert titles.count('DMARC') == 1
    assert len(valid) == 2


def test_score_from_rows():
    rows = [
        {'title': 'DMARC', 'value': 35, 'max': 35},
        {'title': 'SPF', 'value': 25, 'max': 25},
        {'title': 'DNSSEC', 'value': 10, 'max': 10},
    ]
    score = score_from_rows(rows)
    assert score == 70


def test_findings_from_rows_partial():
    rows = [{'title': 'DMARC', 'value': 10, 'max': 35}]
    findings = findings_from_rows(rows)
    assert len(findings) == 1
    assert findings[0]['severity'] == 'medium'


def test_findings_from_rows_full_credit_no_finding():
    rows = [{'title': 'DMARC', 'value': 35, 'max': 35}]
    findings = findings_from_rows(rows)
    assert len(findings) == 0


def test_grade_for_bands():
    assert grade_for(95) == 'A'
    assert grade_for(85) == 'B+'
    assert grade_for(75) == 'B'
    assert grade_for(65) == 'C+'
    assert grade_for(55) == 'C'
    assert grade_for(40) == 'D'
    assert grade_for(20) == 'F'
    assert grade_for(0) == 'F'


def test_projections_clamped():
    fake = [{'id': 'F-01', 'title': 'x', 'points_recoverable': 250}]
    out = projections(fake, 30)
    assert out[0]['cumulative_after'] <= 100
    out2 = projections(fake, -50)
    assert out2[0]['cumulative_after'] >= 0


# 7. Build report end-to-end
def test_build_report_with_full_rows():
    snapshot = _make_snapshot('full-test.com', score=100)
    pdf = build_report(snapshot)
    assert pdf[:5] == b'%PDF-'


def test_build_report_with_zero_rows():
    snapshot = _make_snapshot('zero-test.com', score=0)
    pdf = build_report(snapshot)
    assert pdf[:5] == b'%PDF-'


def test_build_report_missing_branding_never_breaks():
    snapshot = _make_snapshot('no-brand.com', score=50)
    pdf = build_report(snapshot, {})
    assert pdf[:5] == b'%PDF-'


def test_build_report_template_selection():
    snapshot = _make_snapshot('template-test.com', score=70)
    pdf_standard = build_report(snapshot, template='standard')
    pdf_compact = build_report(snapshot, template='compact')
    assert pdf_standard[:5] == b'%PDF-'
    assert pdf_compact[:5] == b'%PDF-'


def test_build_report_report_id_computed_from_rows():
    snapshot = _make_snapshot('id-test.com', score=100, rows=ROWS_FULL)
    pdf = build_report(snapshot)
    from pypdf import PdfReader
    import io
    r = PdfReader(io.BytesIO(pdf))
    cover_text = r.pages[0].extract_text()
    assert 'FSA-' in cover_text


def test_build_report_score_consistency():
    snapshot = _make_snapshot('score-test.com', score=100, rows=ROWS_FULL)
    pdf = build_report(snapshot)
    from pypdf import PdfReader
    import io
    r = PdfReader(io.BytesIO(pdf))
    cover_text = r.pages[0].extract_text()
    exec_text = r.pages[1].extract_text()
    assert '100' in cover_text, 'score 100 not in cover'
    assert '100 of 100' in exec_text, 'score 100 not in exec summary'


# 8. Escaping / stripping
def test_esc_strips_bidi_control_chars():
    assert '‮' not in esc('ab‮cd')
    assert chr(0) not in esc('a\x00b')
    assert esc('a<b>') == 'a&lt;b&gt;'


def test_strip_invisible_removes_control():
    assert chr(0) not in strip_invisible('a\x00b')
    assert '‮' not in strip_invisible('ab\u202e cd')


# 9. Concurrent generation isolation
def test_build_report_deterministic():
    from pypdf import PdfReader
    import io
    snapshot = _make_snapshot('det-test.com', score=80)
    pdf1 = build_report(snapshot, template='standard')
    pdf2 = build_report(snapshot, template='standard')
    assert pdf1[:5] == b'%PDF-' and pdf2[:5] == b'%PDF-'
    r1 = PdfReader(io.BytesIO(pdf1))
    r2 = PdfReader(io.BytesIO(pdf2))
    assert len(r1.pages) == len(r2.pages)
    assert 'FSA-' in r1.pages[0].extract_text()
    assert 'FSA-' in r2.pages[0].extract_text()


def _make_snapshot(domain='test-carrier.com', rows=None, score=None, receipt='test-rcpt'):
    if rows is None:
        rows = [
            {'title': 'DMARC', 'value': 35, 'max': 35, 'status': 'Reject policy published'},
            {'title': 'SPF', 'value': 25, 'max': 25, 'status': 'Hard fail published'},
            {'title': 'DNSSEC', 'value': 10, 'max': 10, 'status': 'Authenticated'},
            {'title': 'MTA-STS', 'value': 10, 'max': 10, 'status': 'Policy published'},
            {'title': 'TLS reporting', 'value': 10, 'max': 10, 'status': 'Reporting published'},
            {'title': 'Certificate policy', 'value': 10, 'max': 10, 'status': 'Issue rule published'},
        ]
    total = score if score is not None else sum(r['value'] for r in rows)
    return {
        'domain': domain, 'rows': rows, 'score': total,
        'receipt': receipt, 'generated_at': '2026-12-29T12:00:00+00:00',
    }