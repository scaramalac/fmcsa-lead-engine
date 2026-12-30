"""Booking-link consistency verification (n1, OC-16).

Verify-only: PDF booking CTA must point at the configured video-first /book page,
never a direct calendar link; operator settings propagate; non-https rejected;
Section 9 contact fields come only from operator settings.
"""
from __future__ import annotations

import io
import os
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

ROWS = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No ID"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


def _snap(domain="fixture-carrier.com"):
    return {
        "domain": domain,
        "rows": ROWS,
        "score": sum(r["value"] for r in ROWS),
        "receipt": "bookconsist-n1",
        "generated_at": "2026-12-29T12:00:00+00:00",
    }


def _build(branding=None):
    from app.fleetscore.pdfreport.engine import build_report

    return build_report(_snap(), branding or {})


def _uri_links(pdf_bytes: bytes) -> list[str]:
    r = PdfReader(io.BytesIO(pdf_bytes))
    out = []
    for page in r.pages:
        for annot in (page.get("/Annots") or []):
            obj = annot.get_object()
            if obj.get("/Subtype") == "/Link":
                uri = str(obj.get("/A", {}).get("/URI", "") or "")
                if uri:
                    out.append(uri)
    return out


def _text(pdf_bytes: bytes) -> str:
    r = PdfReader(io.BytesIO(pdf_bytes))
    return "".join((p.extract_text() or "") for p in r.pages)


# --- hardcoded placeholder scan (critical if any hit) ---

PLACEHOLDER_PATTERNS = [
    r"example\.com",
    r"example\.org",
    r"example\.net",
    r"calendly\.com",
    r"acuityscheduling\.com",
    r"youcanbook\.me",
    r"cal\.com",
    r"\b555[-.\s]?\d{3}[-.\s]?\d{4}\b",
    r"\(\d{3}\)\s*555[-.\s]?\d{4}\b",
    r"placeholder",
    r"lorem ipsum",
    r"\bTODO\b",
    r"\bTBD\b",
    r"yourcompany\.com",
    r"contact@",
    r"info@example",
]


def test_pdf_output_has_no_hardcoded_placeholder_domain_phone_email():
    # Scan default/empty branding and also a configured branding case.
    variants = [
        _build({}),
        _build({"advisor_name": "Test Advisor", "advisor_title": "Advisor"}),
        _build(
            {
                "advisor_name": "Test Advisor",
                "advisor_title": "Advisor",
                "booking_url": "https://score.example.test/book",
                "phone": "+1 312 555 0199",
                "email": "advisor@test.example.test",
                "website": "https://score.example.test",
            }
        ),
    ]
    # The configured case intentionally contains example.test values; only scan
    # the unconfigured/default outputs for leaked placeholders.
    for pdf in variants[:2]:
        text = _text(pdf).lower()
        raw = pdf.lower()
        for pat in PLACEHOLDER_PATTERNS:
            assert not re.search(pat.lower(), text), f"placeholder pattern in PDF text: {pat}"
            assert not re.search(
                pat.lower().encode("latin-1", "ignore").decode("latin-1"),
                raw.decode("latin-1", "ignore").lower(),
            ), f"placeholder pattern in PDF bytes: {pat}"
        # explicit contact-like markers that must never appear without config
        for marker in ["555-", "example.com/book", "placeholder", "lorem", "todo"]:
            assert marker not in text


def test_default_pdf_has_no_contact_or_booking_link():
    pdf = _build({})
    assert _uri_links(pdf) == []
    text = _text(pdf)
    # No phone/email/website rendered; no booking CTA URL
    assert "Book a Free Consultation" not in text  # button text only drawn when URL present
    assert "Consultation booking available soon" in text
    assert "tel:" not in text.lower()
    assert "mailto:" not in text.lower()
    assert "@" not in text


# --- booking URL consistency / video-first / no direct calendar ---

def test_booking_url_in_pdf_equals_configured_booking_url():
    configured = "https://score.example.test/book"
    pdf = _build({"booking_url": configured})
    links = _uri_links(pdf)
    assert configured in links
    # the only external-ish CTA links should be the configured ones
    booking_links = [u for u in links if "book" in u.lower() or "consult" in u.lower() or "calendar" in u.lower()]
    assert booking_links == [configured]


def test_booking_url_must_point_to_video_first_book_page_not_direct_calendar():
    # Acceptable: configured URL targets the /book video-first gate (same host path /book).
    configured = "https://score.example.test/book"
    pdf = _build({"booking_url": configured})
    [booking_link] = [u for u in _uri_links(pdf) if u == configured]
    assert booking_link.rstrip("/").endswith("/book")
    # Must not be a direct calendar provider link.
    for forbidden in ("calendly.com", "acuityscheduling.com", "youcanbook.me", "calendar.google.com", "cal.com"):
        assert forbidden not in booking_link.lower()
    # /book is the video-gated page (server-side gate verified by booking module tests);
    # ensure the app actually serves /book as the video-first page.
    import app.fleetscore.booking as bk

    app = FastAPI()
    app.include_router(bk.router)
    c = TestClient(app)
    r = c.get("/book")
    assert r.status_code == 200
    assert "video" in r.text.lower()
    assert "booking opens when the video" in r.text.lower() or "pick a time" in r.text.lower()


def test_non_https_booking_url_rejected_by_load_branding(monkeypatch):
    from app.fleetscore.pdfreport.snapshots import load_branding

    monkeypatch.setenv("PDF_BOOKING_URL", "http://insecure.example.test/book")
    branding = load_branding()
    assert "booking_url" not in branding

    monkeypatch.setenv("PDF_BOOKING_URL", "javascript:alert(1)")
    branding = load_branding()
    assert "booking_url" not in branding

    monkeypatch.setenv("PDF_BOOKING_URL", "https://score.example.test/book")
    branding = load_branding()
    assert branding["booking_url"] == "https://score.example.test/book"


def test_non_https_booking_url_rejected_by_settings_api(tmp_path, monkeypatch):
    # Mirrors tests/test_pdf_settings_api.py but asserts the booking-link contract explicitly.
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    import sqlite3
    import app.workspaces as ws

    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    client = TestClient(app)

    bad = [
        "http://score.example.test/book",
        "javascript:alert(1)",
        "//score.example.test/book",
        "ftp://score.example.test/book",
        "https://calendly.com/someone/meeting",  # https but direct calendar - accepted by validator, flagged below
    ]
    for url in bad[:4]:
        r = client.post("/api/cyber2027/pdf-report-settings", json={"booking_url": url})
        assert r.status_code == 422, url

    # integrator adaptation: finding fixed — direct-calendar https URLs are now rejected
    # at save time; this assertion pins the post-fix behavior permanently.
    r = client.post("/api/cyber2027/pdf-report-settings", json={"booking_url": bad[4]})
    assert r.status_code == 422


# --- operator settings propagation ---

def test_operator_settings_propagate_into_generated_pdf(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    import sqlite3
    import app.workspaces as ws

    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    client = TestClient(app)

    settings = {
        "advisor_name": "Stan Consistency",
        "advisor_title": "Cybersecurity Advisor",
        "booking_url": "https://score.example.test/book",
        "score_url": "https://score.example.test/score",
        "phone": "+1 312 555 0188",
        "email": "stan.consistency@test.example.test",
        "website": "https://score.example.test",
    }
    r = client.post("/api/cyber2027/pdf-report-settings", json=settings)
    assert r.status_code == 200

    # Preview uses saved operator settings.
    prev = client.get("/api/cyber2027/pdf-report-preview?variant=high")
    assert prev.status_code == 200
    text = _text(prev.content)
    links = _uri_links(prev.content)
    assert "Stan Consistency" in text
    assert settings["booking_url"] in links
    assert settings["score_url"] in links
    assert settings["phone"] in text
    assert settings["email"] in text
    assert settings["website"] in text

    # load_branding (used by /score/api/report) also reflects operator settings.
    from app.fleetscore.pdfreport.snapshots import load_branding

    branding = load_branding()
    for k, v in settings.items():
        assert branding.get(k) == v


def test_section9_contact_fields_only_from_operator_settings():
    # No settings => no contact lines, no booking link.
    pdf = _build({})
    text = _text(pdf)
    links = _uri_links(pdf)
    assert links == []
    assert "Book a Free Consultation" not in text
    assert "Consultation booking available soon" in text
    assert "@" not in text
    assert "tel:" not in text.lower()
    assert "mailto:" not in text.lower()
    # no known hardcoded contact names/domains/phones
    lower = text.lower()
    for marker in ["truckprovider.com", "stan@truckprovider", "fleetsecure", "cybersecure", "555-"]:
        assert marker not in lower
    assert not re.search(r"\+1\s?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}", text)

    # Only configured values appear.
    branding = {
        "advisor_name": "Only From Settings",
        "advisor_title": "Operator",
        "phone": "+1 800 555 0100",
        "email": "only-settings@test.example.test",
        "website": "https://only-settings.test.example.test",
        "booking_url": "https://only-settings.test.example.test/book",
    }
    pdf2 = _build(branding)
    text2 = _text(pdf2)
    links2 = _uri_links(pdf2)
    assert "Only From Settings" in text2
    assert "+1 800 555 0100" in text2
    assert "only-settings@test.example.test" in text2
    assert "https://only-settings.test.example.test" in text2
    assert branding["booking_url"] in links2
    # no unrelated hardcoded contact values
    assert "stan@truckprovider.com" not in text2.lower()
    assert "555-0199" not in text2


def test_integrator_booking_url_must_be_book_path():
    """Direct-calendar booking URLs bypass the video-first gate — rejected at save time."""
    import os, sqlite3
    os.environ.setdefault("SCORE_DB", ":memory:")
    from app.cyber2027_api import save_pdf_settings
    from fastapi import HTTPException
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for bad in ("https://calendly.com/x/y", "https://portal.truck-provider.com/booking", "https://portal.truck-provider.com/"):
        try:
            save_pdf_settings(conn, 1, {"booking_url": bad}, "test")
            raise SystemExit("FAIL: accepted " + bad)
        except HTTPException as e:
            assert e.status_code == 422
    save_pdf_settings(conn, 1, {"booking_url": "https://portal.truck-provider.com/book"}, "test")
    save_pdf_settings(conn, 1, {"booking_url": "https://portal.truck-provider.com/book?src=score"}, "test")
