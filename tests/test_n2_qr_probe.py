"""n2-02 QR implementation adversarial probe (OC-2). Verify-only; no fixes."""
from __future__ import annotations

import os
import sqlite3

import pytest


def _valid_rows():
    return [
        {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
        {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail"},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": "No ID"},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
        {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
    ]


# 1) qr_enabled type confusion

def test_qr_enabled_type_confusion():
    from app.fleetscore.pdfreport.qr import qr_for_branding
    base = {"booking_url": "https://example.com/book"}
    # spec says "qr_enabled is true" - implementation uses `is not True`
    assert qr_for_branding({**base, "qr_enabled": True}) is not None
    # truthy non-bool values: probe behavior
    for val in ("true", "1", 1, "True", "yes"):
        got = qr_for_branding({**base, "qr_enabled": val})
        # record actual behavior; strict bool check means these are rejected
        assert got is None, f"truthy non-bool {val!r} unexpectedly accepted"


def test_qr_enabled_false_and_missing():
    from app.fleetscore.pdfreport.qr import qr_for_branding
    base = {"booking_url": "https://example.com/book"}
    assert qr_for_branding({**base, "qr_enabled": False}) is None
    assert qr_for_branding(base) is None
    assert qr_for_branding(None) is None


# 2) booking_url edge cases

def test_booking_url_length_boundaries():
    from app.fleetscore.pdfreport.qr import make_qr_drawing, _valid_booking_url
    prefix = "https://a.com/"
    url_300 = prefix + "x" * (300 - len(prefix))
    url_301 = prefix + "x" * (301 - len(prefix))
    assert len(url_300) == 300
    assert len(url_301) == 301
    assert _valid_booking_url(url_300) == url_300
    assert _valid_booking_url(url_301) is None
    assert make_qr_drawing(url_300) is not None
    assert make_qr_drawing(url_301) is None


def test_booking_url_rejects_bad_schemes_and_userinfo():
    from app.fleetscore.pdfreport.qr import make_qr_drawing
    bad = [
        "http://example.com/book",          # non-https
        "javascript:alert(1)",               # js scheme
        "https://user@example.com/book",     # userinfo '@' rejected
        "https://a@b@c.com/book",            # multiple @
        "ftp://example.com/book",
        "",
        "   ",
        None,
    ]
    for url in bad:
        assert make_qr_drawing(url) is None, f"unexpectedly accepted: {url!r}"


def test_booking_url_unicode_whitespace_control_cases():
    from app.fleetscore.pdfreport.qr import make_qr_drawing, _valid_booking_url
    # whitespace padding - implementation strips
    assert _valid_booking_url("  https://example.com/book  ") == "https://example.com/book"
    assert make_qr_drawing("  https://example.com/book  ") is not None
    # unicode / IDN host - current validator allows https:// prefix + len + no '@'
    # this means unicode hostnames are accepted by validator (segno may handle/encode)
    idn = "https://bücher.example.com/book"
    got = make_qr_drawing(idn)
    # behavior probe: accepted by validator? may or may not render
    # we assert it does not crash and returns Drawing or None
    assert got is None or hasattr(got, "width")

    # control chars / query/fragment with javascript-like payload
    cases = [
        "https://example.com/book?next=javascript:alert(1)",
        "https://example.com/book#javascript:alert(1)",
        "https://example.com/book?q=<script>",
        "https://example.com/book\nX:bad",
        "https://example.com/book\r\nX:bad",
        "https://example.com/book\t",
    ]
    for url in cases:
        res = make_qr_drawing(url)
        # must not crash; acceptance depends on validator (no control-char check exists)
        assert res is None or hasattr(res, "width"), url


# 3) engine rendering with QR + all contact fields set

def test_engine_render_qr_with_all_contacts_no_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    from app.fleetscore.pdfreport.engine import build_report
    snap = {
        "domain": "fixture-carrier.com",
        "rows": _valid_rows(),
        "score": 40,
        "receipt": "r1",
        "generated_at": "2026-01-01T00:00:00+00:00",
    }
    branding = {
        "qr_enabled": True,
        "booking_url": "https://booking.example.com/stan",
        "score_url": "https://score.example.com/check",
        "phone": "+1 (555) 111-2222",
        "email": "advisor@example.com",
        "website": "https://example.com",
        "advisor_name": "Stan C",
        "advisor_title": "Cybersecurity Advisor",
        "report_title": "Cybersecurity Assessment Report",
        "brand_line": "Fleet cybersecurity advisory",
    }
    pdf = build_report(snap, branding)
    assert pdf[:5] == b"%PDF-"
    assert len(pdf) > 1000


def test_engine_render_qr_overlap_probe_pymupdf(tmp_path, monkeypatch):
    fitz = pytest.importorskip("fitz")
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    from app.fleetscore.pdfreport.engine import build_report
    snap = {
        "domain": "fixture-carrier.com",
        "rows": _valid_rows(),
        "score": 40,
        "receipt": "r1",
        "generated_at": "2026-01-01T00:00:00+00:00",
    }
    branding = {
        "qr_enabled": True,
        "booking_url": "https://booking.example.com/stan",
        "score_url": "https://score.example.com/check",
        "phone": "+1 (555) 111-2222",
        "email": "advisor@example.com",
        "website": "https://example.com",
        "advisor_name": "Stan C",
        "advisor_title": "Cybersecurity Advisor",
    }
    pdf = build_report(snap, branding)
    doc = fitz.open(stream=pdf, filetype="pdf")
    # last page is Section 9 consultation
    page = doc[-1]
    text = page.get_text("text")
    # all contact fields should be present
    for v in [branding["phone"], branding["email"], branding["website"], branding["advisor_name"]]:
        assert v in text
    # probe: look for QR/link annotation presence (booking link) and no obvious text collision
    links = page.get_links()
    uris = [l.get("uri") for l in links if l.get("uri")]
    assert "https://booking.example.com/stan" in uris
    # scan-to-book label
    assert "Scan to book" in text
    # overlap heuristic: ensure contact lines and "Scan to book" are on page but not same y-region as QR block badly
    blocks = page.get_text("blocks")
    # find scan-to-book block bbox
    scan_blocks = [b for b in blocks if "Scan to book" in (b[4] or "")]
    contact_blocks = [b for b in blocks if any(v in (b[4] or "") for v in [branding["phone"], branding["email"], branding["website"]])]
    # Just record geometry; flag if any contact block intersects scan label bbox (would indicate overlap)
    overlaps = []
    for sb in scan_blocks:
        srect = fitz.Rect(sb[:4])
        for cb in contact_blocks:
            crect = fitz.Rect(cb[:4])
            if srect.intersects(crect) and srect != crect:
                overlaps.append((sb[4], cb[4]))
    assert not overlaps, f"overlapping text blocks: {overlaps}"
    doc.close()


# 4) malformed segno input must degrade to no-QR, never crash

def test_malformed_segno_input_degrades(monkeypatch):
    from app.fleetscore.pdfreport import qr
    # force segno.make to raise
    class BadSegno:
        @staticmethod
        def make(*a, **k):
            raise ValueError("boom")
    monkeypatch.setitem(__import__("sys").modules, "segno", BadSegno)
    # should not raise
    got = qr.make_qr_drawing("https://example.com/book")
    assert got is None


def test_segno_returns_empty_matrix_degrades(monkeypatch):
    from app.fleetscore.pdfreport import qr
    class BadQR:
        matrix = []
    class BadSegno:
        @staticmethod
        def make(*a, **k):
            return BadQR()
    monkeypatch.setitem(__import__("sys").modules, "segno", BadSegno)
    assert qr.make_qr_drawing("https://example.com/book") is None


def test_engine_build_report_degrades_when_qr_generation_raises(tmp_path, monkeypatch):
    """Integrator inversion: probe pinned pre-fix crash. Fixed in engine — QR exceptions
    now degrade to no-QR. This pins the post-fix behavior permanently."""
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    import app.fleetscore.pdfreport.qr as qrmod
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(qrmod, "qr_for_branding", boom)
    from app.fleetscore.pdfreport.engine import build_report
    snap = {"domain":"fixture-carrier.com","rows":_valid_rows(),"score":40,"receipt":"r1","generated_at":"2026-01-01T00:00:00+00:00"}
    branding = {"qr_enabled": True, "booking_url":"https://booking.example.com/stan"}
    pdf = build_report(snap, branding)
    assert pdf[:5] == b"%PDF-"



def test_qr_enabled_round_trip_api_to_load_branding(tmp_path, monkeypatch):
    # simulate workspace settings saved via admin/settings API shape and read by load_branding
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE workspaces (id INTEGER PRIMARY KEY, slug TEXT)")
    conn.execute("INSERT INTO workspaces VALUES(1, 'cybersecurity')")
    # as stored by pdf report settings endpoint: json blob under pdf_report_settings_w{ws}
    import json
    payload = {
        "advisor_name": "Stan C",
        "booking_url": "https://booking.example.com/stan",
        "qr_enabled": True,
    }
    conn.execute("INSERT INTO settings(key,value) VALUES(?,?)", ("pdf_report_settings_w1", json.dumps(payload)))
    conn.commit()
    conn.close()

    monkeypatch.setenv("OUTREACH_DB", str(db))
    # avoid picking up real env
    for k in ["PDF_BRAND_LINE","PDF_REPORT_TITLE","PDF_ADVISOR_NAME","PDF_ADVISOR_TITLE","PDF_BOOKING_URL","PDF_SCORE_URL","PDF_PHONE","PDF_EMAIL","PDF_WEBSITE","PDF_DISCLAIMER"]:
        monkeypatch.delenv(k, raising=False)

    from app.fleetscore.pdfreport.snapshots import load_branding
    branding = load_branding()
    assert branding.get("qr_enabled") is True
    assert branding.get("booking_url") == "https://booking.example.com/stan"

    # also verify false survives
    conn = sqlite3.connect(str(db))
    payload["qr_enabled"] = False
    conn.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(payload), "pdf_report_settings_w1"))
    conn.commit(); conn.close()
    branding2 = load_branding()
    assert branding2.get("qr_enabled") is False


def test_qr_enabled_non_bool_in_settings_ignored(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE workspaces (id INTEGER PRIMARY KEY, slug TEXT)")
    conn.execute("INSERT INTO workspaces VALUES(1, 'cybersecurity')")
    import json
    payload = {"booking_url": "https://booking.example.com/stan", "qr_enabled": "true"}
    conn.execute("INSERT INTO settings(key,value) VALUES(?,?)", ("pdf_report_settings_w1", json.dumps(payload)))
    conn.commit(); conn.close()
    monkeypatch.setenv("OUTREACH_DB", str(db))
    for k in ["PDF_BRAND_LINE","PDF_REPORT_TITLE","PDF_ADVISOR_NAME","PDF_ADVISOR_TITLE","PDF_BOOKING_URL","PDF_SCORE_URL","PDF_PHONE","PDF_EMAIL","PDF_WEBSITE","PDF_DISCLAIMER"]:
        monkeypatch.delenv(k, raising=False)
    from app.fleetscore.pdfreport.snapshots import load_branding
    branding = load_branding()
    # FINDING: load_operator_settings stores qr_enabled "true" (string) because the elif
    # accepts any allowed key with a non-empty string value (snapshots.py ~allowed/elif).
    # qr_for_branding() then rejects it (is not True) => inconsistent/confusing state.
    # integrator inversion: F1 fixed — non-bool qr_enabled dropped at load time
    assert branding.get("qr_enabled") is None
    # but renderer still rejects non-bool
    from app.fleetscore.pdfreport.qr import qr_for_branding
    assert qr_for_branding(branding) is None
