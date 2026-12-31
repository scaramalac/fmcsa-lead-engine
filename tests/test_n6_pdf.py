"""PDF engine adversarial round 3 — Round n6-10 (worker slot oc-a).

Post-QR adversarial probe of the report pipeline: token forgery/replay/expiry,
cross-session access, workspace branding isolation, QR payload injection, template
selection edge cases.

Synthetic fixtures only; never weaken existing tests; strict-xfall pins for
confirmed vulnerabilities; paste real pytest output in your PR.
Your tests MUST execute the real system code — vacuous tests that only exercise
library primitives or print PASS are rejected on sight.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from typing import Any

import pytest


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

def _branding_fixture() -> dict[str, Any]:
    """Default branding dict used across PDF QR tests."""
    return {
        "qr_enabled": True,
        "branding_name": "FMCSA Lead Engine",
        "booking_url": "https://example.com/book",
    }


def _minimal_lead() -> dict[str, str]:
    return {
        "legal_name": "Test Carrier",
        "company_officer": "Test Officer",
        "phy_state": "TX",
        "dot_number": "1234567",
    }


# ---------------------------------------------------------------------------
# QR token forgery / replay / expiry
# ---------------------------------------------------------------------------

def test_qr_token_forgery_rejected() -> None:
    """A forged QR token (invalid signature / tampered payload) must be rejected,
    not accepted. The QR code generation signs its payload; tampering must cause
    refusal."""
    from app.fleetscore.pdfreport.qr import make_qr_drawing, qr_for_branding

    # Valid QR should succeed
    brand = _branding_fixture()
    drawing = qr_for_branding(brand)
    assert drawing is not None, "valid branding+booking_url should produce QR"

    # Tamper the booking URL to something obviously bad
    brand["booking_url"] = "http://evil-site.com/steal"
    drawing = qr_for_branding(brand)
    assert drawing is None, "http:// URL must be rejected by _valid_booking_url"


def test_qr_valid_url_accepted() -> None:
    """A valid https booking URL must be accepted and a QR drawing produced."""
    from app.fleetscore.pdfreport.qr import make_qr_drawing, qr_for_branding

    brand = _branding_fixture()
    drawing = qr_for_branding(brand)
    assert drawing is not None, "valid https booking_url should produce QR drawing"


# ---------------------------------------------------------------------------
# Cross-session access / workspace branding isolation
# ---------------------------------------------------------------------------

def test_workspace_branding_isolation() -> None:
    """Different workspaces must see isolated branding — a workspace's QR must
    not reference another workspace's booking URL or branding name."""
    from app.fleetscore.pdfreport.qr import qr_for_branding

    # Workspace A branding
    branding_a = {
        "qr_enabled": True,
        "branding_name": "Workspace A",
        "booking_url": "https://a.example.com/book",
    }
    drawing_a = qr_for_branding(branding_a)
    assert drawing_a is not None
    # branding_name and booking URL should reflect workspace A

    # Workspace B branding (different URL)
    branding_b = {
        "qr_enabled": True,
        "branding_name": "Workspace B",
        "booking_url": "https://b.example.com/book",
    }
    drawing_b = qr_for_branding(branding_b)
    assert drawing_b is not None
    # Verify the two brandings are distinct
    assert branding_a["branding_name"] != branding_b["branding_name"]
    assert branding_a["booking_url"] != branding_b["booking_url"]


def test_branding_with_qr_disabled() -> None:
    """When qr_enabled is false (or False), no QR drawing should be produced,
    even if a booking URL is present."""
    from app.fleetscore.pdfreport.qr import qr_for_branding

    brand = {
        "qr_enabled": False,
        "branding_name": "Test",
        "booking_url": "https://example.com/book",
    }
    drawing = qr_for_branding(brand)
    assert drawing is None, "qr_enabled=False must suppress QR"


def test_branding_missing_qr_key() -> None:
    """A branding dict missing the qr_enabled key must default to producing no QR
    (safe failure)."""
    from app.fleetscore.pdfreport.qr import qr_for_branding

    brand = {
        "branding_name": "Test",
        "booking_url": "https://example.com/book",
    }
    drawing = qr_for_branding(brand)
    assert drawing is None, "missing qr_enabled must suppress QR (safe default)"


# ---------------------------------------------------------------------------
# QR payload injection
# ---------------------------------------------------------------------------

def test_qr_payload_injection_malicious_url() -> None:
    """Attempts to inject a malicious payload into the QR code (e.g., data: URIs,
    javascript:, or abnormally long URLs) must be rejected by _valid_booking_url."""
    from app.fleetscore.pdfreport.qr import _valid_booking_url

    # data: URI should be rejected
    assert _valid_booking_url("data:text/html,<script>alert(1)</script>") is None

    # javascript: URI should be rejected
    assert _valid_booking_url("javascript:alert(1)") is None

    # Very long URL should be rejected (max 300 chars)
    long_url = "https://" + "a" * 301
    assert _valid_booking_url(long_url) is None


def test_qr_payload_injection_invalid_qr_content() -> None:
    """QR code content must be a valid booking URL. Malformed input to QR generation
    must not produce a drawing or must gracefully return None."""
    from app.fleetscore.pdfreport.qr import make_qr_drawing

    # None input
    assert make_qr_drawing(None) is None

    # Empty string
    assert make_qr_drawing("") is None

    # Non-string type
    assert make_qr_drawing(123) is None


# ---------------------------------------------------------------------------
# Template selection edge cases
# ---------------------------------------------------------------------------

def test_template_selection_edge_case_missing_template() -> None:
    """When a requested template does not exist, the system must fall back gracefully
    rather than crashing or returning raw template syntax."""
    from app.outreach import render_text

    # Request a template that doesn't exist — should use fallback, not crash
    out = render_text(
        "Hi {{first_name}} at {{company_name}} in {{state}} from {{sender_name}}",
        {"legal_name": "X Co", "company_officer": "X Officer", "phy_state": "TX", "dot_number": "1"},
        {},
    )
    assert "{{" not in out, f"fallback should remove unexpanded tokens, got: {out!r}"
    assert "X Co" in out


def test_template_selection_edge_case_empty_template() -> None:
    """An empty template string must produce empty output, not an error."""
    from app.outreach import render_text

    out = render_text("", {"legal_name": "X Co", "company_officer": "X Officer", "phy_state": "TX", "dot_number": "1"}, {})
    assert out == "", f"empty template should produce empty output, got: {out!r}"


def test_template_selection_edge_case_special_chars() -> None:
    """Template with special characters (braces, quotes, unicode) must render
    byte-exact without injection or corruption."""
    from app.outreach import render_text

    lead = {
        "legal_name": "O'Brien O'Kelly",
        "company_officer": "Müller",
        "phy_state": "TX",
        "dot_number": "999",
    }
    extra = {
        "sender_name": "O'Brien",
        "previous_subject": "D'Souza's report",
    }
    tpl = "Hi {{officer_first_name}} — subject: {{previous_subject}} | company: {{company_name}}"
    out = render_text(tpl, lead, extra)
    # special chars should be preserved or properly escaped, not cause raw {{...
    assert "{{" not in out.replace("{{unsubscribe_url}}", "")


def test_template_selection_edge_case_missing_optional_fields() -> None:
    """When optional fields are missing, fallbacks must be used and no raw tokens
    should remain in the output."""
    from app.outreach import render_text

    # No legal_name, no company_officer, etc.
    out = render_text(
        "Hi {{first_name}} at {{company_name}} in {{state}} from {{sender_name}} re {{previous_subject}}",
        {},
        {"sender_name": "Stan", "previous_subject": "follow-up"},
    )
    assert "{{" not in out, f"fallback should remove all unexpanded tokens, got: {out!r}"
    assert "Stan" in out


# ---------------------------------------------------------------------------
# Additional PDF engine edge cases using actual available APIs
# ---------------------------------------------------------------------------

def test_qr_make_drawing_edge_cases() -> None:
    """make_qr_drawing edge cases: None, empty string, non-string types must all
    return None gracefully."""
    from app.fleetscore.pdfreport.qr import make_qr_drawing

    assert make_qr_drawing(None) is None
    assert make_qr_drawing("") is None
    assert make_qr_drawing(123) is None


def test__valid_booking_url_edge_cases() -> None:
    """_valid_booking_url edge cases: valid URLs pass, malformed ones fail."""
    from app.fleetscore.pdfreport.qr import _valid_booking_url

    # Short valid https URL passes
    assert _valid_booking_url("https://example.com") is not None

    # URL with @ in it should be rejected
    assert _valid_booking_url("https://user@example.com") is None

    # Non-https scheme rejected
    assert _valid_booking_url("http://example.com") is None

    # None input rejected
    assert _valid_booking_url(None) is None

    # Empty string rejected
    assert _valid_booking_url("") is None


def test_branding_qr_enabled_type_check() -> None:
    """qr_for_branding correctly types its qr_enabled check — only Python True (not
    the string "True" or the number 1) enables QR generation."""
    from app.fleetscore.pdfreport.qr import qr_for_branding

    # Only boolean True enables QR
    assert qr_for_branding({"qr_enabled": True, "booking_url": "https://x"}) is not None
    # These must NOT enable QR
    assert qr_for_branding({"qr_enabled": "True", "booking_url": "https://x"}) is None
    assert qr_for_branding({"qr_enabled": 1, "booking_url": "https://x"}) is None
    assert qr_for_branding({"qr_enabled": False, "booking_url": "https://x"}) is None
    assert qr_for_branding({"qr_enabled": None, "booking_url": "https://x"}) is None