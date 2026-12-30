"""
n2-03 / OC-3: booking-URL guard adversarial probe (verify-only).

Probes app.cyber2027_api.save_pdf_settings() booking_url /book-path enforcement:
- case manipulation, path tricks, wrong host, query/fragment confusion
- comparison with score_url/website (no path guard)
- env-fallback (load_branding) asymmetry

No fixes. Synthetic/in-memory only.
"""
import sqlite3

import pytest
from fastapi import HTTPException

from app.cyber2027_api import save_pdf_settings


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.commit()
    return conn


def _save(field, url):
    conn = _conn()
    res = save_pdf_settings(conn, 1, {field: url}, "tester")
    return res.get(field)


def _err(field, url):
    conn = _conn()
    with pytest.raises(HTTPException) as ei:
        save_pdf_settings(conn, 1, {field: url}, "tester")
    return ei.value.status_code, ei.value.detail


# 1) case manipulation
def test_booking_url_rejects_uppercase_BOOK():
    status, detail = _err("booking_url", "https://example.com/BOOK")
    assert status == 422
    assert "booking_url must point at the video-first /book page" in detail


def test_booking_url_rejects_mixed_case_Book():
    status, _ = _err("booking_url", "https://example.com/Book")
    assert status == 422


# 2) path tricks
def test_booking_url_rejects_double_slash_book():
    status, _ = _err("booking_url", "https://example.com//book")
    assert status == 422


def test_booking_url_rejects_dotdot_traversal():
    status, _ = _err("booking_url", "https://example.com/book/../admin")
    assert status == 422


def test_booking_url_rejects_percent_encoded_b():
    # urlparse does not decode %62 -> b for path comparison
    status, _ = _err("booking_url", "https://example.com/%62ook")
    assert status == 422


def test_booking_url_rejects_book_dot_evil_suffix():
    status, _ = _err("booking_url", "https://example.com/book.evil")
    assert status == 422


@pytest.mark.xfail(strict=True, reason="save_pdf_settings compares urlparse().path.rstrip('/') to '/book' but accepts '/book;x' (path params) — guard bypass (app/cyber2027_api.py:726-730)")
def test_booking_url_rejects_path_parameter_variant():
    # should be rejected as not-canonically /book, but currently accepted
    _err("booking_url", "https://example.com/book;x")


def test_booking_url_accepts_trailing_slash_after_rstrip():
    # current behavior: trailing slash normalized away and accepted
    assert _save("booking_url", "https://example.com/book/") == "https://example.com/book/"


# 3) valid but wrong-host
@pytest.mark.xfail(strict=True, reason="save_pdf_settings enforces only path=='/book' and https scheme, not host allowlist; any https host with /book passes (app/cyber2027_api.py:726-730)")
def test_booking_url_rejects_wrong_host_book_path():
    # passes today (operator error / open-redirect style misconfig risk) — no host pinning
    _err("booking_url", "https://evil.com/book")


# 4) query confusion
@pytest.mark.xfail(strict=True, reason="save_pdf_settings ignores query/fragment; https://host/book?next=javascript:... accepted even though guard intends video-first /book gate (app/cyber2027_api.py:726-730)")
def test_booking_url_rejects_query_string_smuggle():
    _err("booking_url", "https://example.com/book?next=javascript:alert(1)")


@pytest.mark.xfail(strict=True, reason="save_pdf_settings ignores fragment; https://host/book#fragment accepted (app/cyber2027_api.py:726-730)")
def test_booking_url_rejects_fragment():
    _err("booking_url", "https://example.com/book#fragment")


# 5) score_url / website - same class of abuse, no path guard
def test_score_url_has_no_book_path_guard_accepts_arbitrary_https():
    # documents asymmetry: score_url only requires https, no /book/path restriction
    assert _save("score_url", "https://evil.com/phish") == "https://evil.com/phish"


def test_website_has_no_book_path_guard_accepts_arbitrary_https():
    assert _save("website", "https://evil.com/phish?x=1") == "https://evil.com/phish?x=1"


def test_score_url_accepts_uppercase_BOOK_path_no_guard():
    # shows no normalization/guard applied at all
    assert _save("score_url", "https://example.com/BOOK") == "https://example.com/BOOK"


@pytest.mark.xfail(strict=True, reason="score_url/website accept arbitrary https URLs with no host/path policy; same operator-misconfig abuse class as booking_url but unguarded (app/cyber2027_api.py:720-730)")
def test_score_url_should_reject_non_score_host_or_path_policy_gap():
    # flags policy gap: no guard means any https target accepted
    _err("score_url", "https://evil.com/phish")


# 6) env-fallback asymmetry (load_branding)
def test_env_fallback_load_branding_enforces_no_booking_path_guard(monkeypatch):
    # load_branding reads env and only validates https/length/no-@; it does NOT enforce /book path.
    from app.fleetscore.pdfreport import snapshots

    monkeypatch.setenv("PDF_BOOKING_URL", "https://evil.com/not-book")
    monkeypatch.setenv("PDF_SCORE_URL", "https://evil.com/score")
    monkeypatch.setenv("PDF_WEBSITE", "https://evil.com/")
    # prevent operator DB override from masking env
    monkeypatch.setenv("APP_DB", "")
    monkeypatch.setenv("OUTREACH_DB", "")
    monkeypatch.setenv("SCORE_DB", "")

    # force operator settings empty
    monkeypatch.setattr(snapshots, "load_operator_settings", lambda: {})
    b = snapshots.load_branding()
    # Asymmetry: env fallback accepts a booking URL that save_pdf_settings would reject.
    assert b.get("booking_url") == "https://evil.com/not-book"
    assert b.get("score_url") == "https://evil.com/score"
    assert b.get("website") == "https://evil.com/"


def test_save_pdf_settings_rejects_non_https_for_all_url_fields():
    for field in ("booking_url", "score_url", "website"):
        status, detail = _err(field, "http://example.com/book")
        assert status == 422
        assert "must be an https URL" in detail
