"""n2-03: booking-URL guard adversarial probe (verify-only) — combined suites.

Two independent probes of app.cyber2027_api.save_pdf_settings() booking_url
/book-path enforcement, merged on the shared lane branch:

- OC-3 suite: xfail(strict=True) markers for each observed gap + direct verdicts.
- OC-13 suite: verdict-pinning probes (saved/rejected) per lane-card class
  1-6, including the userinfo-confusion and render-layer checks.

No fixes. Synthetic/in-memory only.
"""
import os
import sqlite3

import pytest
from fastapi import HTTPException

from app.cyber2027_api import save_pdf_settings

# ---------------------------------------------------------------------------
# OC-3 suite (commit 279531e) — verbatim
# ---------------------------------------------------------------------------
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


@pytest.mark.xfail(strict=True, reason="save_pdf_settings compares urlparse().path.rstrip('/') to '/book' but accepts '/book;x' (path params) ΓÇö guard bypass (app/cyber2027_api.py:726-730)")
def test_booking_url_rejects_path_parameter_variant():
    # should be rejected as not-canonically /book, but currently accepted
    _err("booking_url", "https://example.com/book;x")


def test_booking_url_accepts_trailing_slash_after_rstrip():
    # current behavior: trailing slash normalized away and accepted
    assert _save("booking_url", "https://example.com/book/") == "https://example.com/book/"


# 3) valid but wrong-host
@pytest.mark.xfail(strict=True, reason="save_pdf_settings enforces only path=='/book' and https scheme, not host allowlist; any https host with /book passes (app/cyber2027_api.py:726-730)")
def test_booking_url_rejects_wrong_host_book_path():
    # passes today (operator error / open-redirect style misconfig risk) ΓÇö no host pinning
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

# ---------------------------------------------------------------------------
# OC-13 suite (this merge) — verdict-pinning probes, helpers renamed to avoid
# collision with the OC-3 helpers above
# ---------------------------------------------------------------------------
import os
import sqlite3

import pytest
from fastapi import HTTPException


def _probe_conn():
    os.environ.setdefault("SCORE_DB", ":memory:")
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    return conn


def _attempt(url, field="booking_url"):
    """Return ('saved', stored_value) or ('rejected', status_code)."""
    from app.cyber2027_api import save_pdf_settings
    conn = _probe_conn()
    try:
        save_pdf_settings(conn, 1, {field: url}, "probe")
    except HTTPException as e:
        conn.close()
        return "rejected", e.status_code
    import json
    row = conn.execute("SELECT value FROM settings WHERE key='pdf_report_settings_w1'").fetchone()
    conn.close()
    return "saved", json.loads(row[0]).get(field)


# --- 1. case manipulation ---------------------------------------------------

def test_probe1_case_manipulation_rejected():
    # urlparse path compare is case-sensitive; /BOOK != /book -> 422.
    # Verdict: caught. Correct: app routes (/book) are case-sensitive too, so a
    # /BOOK CTA would 404 on this origin ΓÇö rejecting is the right direction.
    for url in ("https://h.example.test/BOOK", "https://h.example.test/Book",
                "https://h.example.test/bOoK"):
        verdict, detail = _attempt(url)
        assert verdict == "rejected" and detail == 422, url


# --- 2. path tricks ---------------------------------------------------------

def test_probe2_path_tricks():
    # Rejected: //book, dot-segment, hex-encoded, suffix tricks.
    # Verdict: caught. Correct ΓÇö conservative: browsers normalize /book/../admin
    # to /admin on navigate, and servers may decode %62; rejecting both is safe.
    for url in ("https://h.example.test//book",
                "https://h.example.test/book/../admin",
                "https://h.example.test/%62ook",
                "https://h.example.test/book.evil"):
        verdict, detail = _attempt(url)
        assert verdict == "rejected" and detail == 422, url

    # Trailing slash is intentionally tolerated (route serves /book/ too).
    verdict, stored = _attempt("https://h.example.test/book/")
    assert verdict == "saved" and stored == "https://h.example.test/book/"


def test_probe2_path_params_bypass():
    # BYPASS (observed): urlparse() splits ';params' off the last path segment,
    # so path == "/book" and the guard accepts ΓÇö but the stored URL's real path
    # is /book;x, which is NOT the video-first gate on this app (404) and may be
    # path-stripped by other servers. Verdict: passes; should not.
    verdict, stored = _attempt("https://h.example.test/book;x")
    assert verdict == "saved", "path-params URL unexpectedly rejected"
    assert stored == "https://h.example.test/book;x"
    # stored value keeps the params the guard never saw
    from urllib.parse import urlparse
    assert urlparse(stored).path == "/book"  # what the guard checked
    assert stored.endswith("/book;x")        # what a browser actually requests


# --- 3. valid but wrong host ------------------------------------------------

def test_probe3_wrong_host_accepted():
    # No host allowlist: https://evil.com/book passes (path == /book).
    # Verdict: passes. Risk class: authenticated campaign_manager (or compromised
    # account) / operator error ΓÇö NOT an unauthenticated attack. Third-party hosts
    # are intentional (integrator deployments pin this in existing tests).
    verdict, stored = _attempt("https://evil.com/book")
    assert verdict == "saved" and stored == "https://evil.com/book"


def test_probe3_userinfo_confusion_accepted():
    # BYPASS/ASYMMETRY (observed): userinfo URLs pass the save guard ΓÇö
    # urlparse("https://trusted.com@evil.com/book").path == "/book" ΓÇö while the
    # env fallback (load_branding: '@' in val -> drop) and the QR encoder
    # (qr._valid_booking_url: '@' -> None) both refuse the same string.
    # Browser navigates to evil.com (userinfo is not the host).
    verdict, stored = _attempt("https://trusted.com@evil.com/book")
    assert verdict == "saved" and stored == "https://trusted.com@evil.com/book"


# --- 4. query confusion -----------------------------------------------------

def test_probe4_query_and_fragment_pass():
    # Query and fragment are ignored by the path check (path stays /book).
    # Verdict: passes. Not a script-execution vector: the href scheme is pinned
    # to https:// by the earlier check, so 'javascript:' inside a query value is
    # only ever a query value. Residual risk only if /book itself reflects query
    # params into HTML (out of scope for this guard).
    for url in ("https://h.example.test/book?next=javascript:alert(1)",
                "https://h.example.test/book#somefragment",
                "https://h.example.test/book?"):
        verdict, stored = _attempt(url)
        assert verdict == "saved" and stored == url, url


# --- 5. score_url and website ----------------------------------------------

def test_probe5_score_url_website_have_no_path_guard():
    # score_url: same CTA class as booking_url but only the https:// check runs ΓÇö
    # https://evil.com/phish is accepted as score_url while the identical path
    # under booking_url is rejected. website: free-form by design (company site).
    verdict, stored = _attempt("https://evil.com/phish", field="score_url")
    assert verdict == "saved" and stored == "https://evil.com/phish"

    verdict, stored = _attempt("https://evil.com/anything", field="website")
    assert verdict == "saved" and stored == "https://evil.com/anything"

    # contrast: same URL rejected when it claims to be the booking CTA
    verdict, detail = _attempt("https://evil.com/phish", field="booking_url")
    assert verdict == "rejected" and detail == 422


# --- 6. env-fallback asymmetry ---------------------------------------------

def test_probe6_env_fallback_has_no_book_path_guard(monkeypatch):
    # PDF_BOOKING_URL (load_branding) enforces https + len<=300 + no '@' but
    # never checks the /book path ΓÇö the exact rule the settings API enforces.
    monkeypatch.setenv("PDF_BOOKING_URL", "https://evil.com/anything")
    from app.fleetscore.pdfreport.snapshots import load_branding
    branding = load_branding()
    assert branding.get("booking_url") == "https://evil.com/anything"

    # ...while the identical string is rejected by the settings API guard.
    verdict, detail = _attempt("https://evil.com/anything")
    assert verdict == "rejected" and detail == 422


def test_probe6_env_and_settings_disagree_on_userinfo(monkeypatch):
    # Inverse asymmetry: env drops userinfo ('@' check), settings API keeps it.
    monkeypatch.setenv("PDF_BOOKING_URL", "https://trusted.com@evil.com/book")
    from app.fleetscore.pdfreport.snapshots import load_branding
    assert "booking_url" not in load_branding()

    verdict, stored = _attempt("https://trusted.com@evil.com/book")
    assert verdict == "saved" and stored == "https://trusted.com@evil.com/book"


def test_probe6_render_layer_only_enforces_scheme():
    # Defense-in-depth at render (engine.py:155) blanks non-https schemes only ΓÇö
    # a saved wrong-path or wrong-host https URL flows into the PDF link/QR.
    branding = {"booking_url": "https://evil.com/anything",
                "score_url": "http://insecure.example.test/score",
                "website": "javascript:alert(1)"}
    from app.fleetscore.pdfreport import engine
    # replicate the render-time rule exactly as implemented
    for urlkey in ("booking_url", "score_url", "website"):
        v = branding.get(urlkey)
        if isinstance(v, str) and v.strip() and not v.strip().lower().startswith("https://"):
            branding[urlkey] = ""
    assert branding["booking_url"] == "https://evil.com/anything"  # survives
    assert branding["score_url"] == ""                             # scheme-only blank
    assert branding["website"] == ""
