"""Verify-only content-injection probe for the reportlab PDF engine.

Adversarial dynamic fields (domain, row status) are stored through store_snapshot
and rendered through the real /score/api/report endpoint. No production code is changed.
"""
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.fleetscore.pdfreport.snapshots import load_snapshot, store_snapshot

BIDI_CHARS = {"\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
              "\u2066", "\u2067", "\u2068", "\u2069"}
ZERO_WIDTH_CHARS = {"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"}

PAYLOADS = {
    "control": "\x00\x01\x07\x08\x0b\x0c\x0e\x1f",
    "bidi": "\u202eTRAC\u202c\u202a\u202d\u2066\u2069\u200e\u200f",
    "zerowidth": "\u200bzero\u200c\u200d\ufeff\u2060width",
    "html": "<b>BOLD</b><script>alert(1)</script><a href='https://evil.test'>click</a>",
    "reportlab": "<font color=red>INJECT</font><br/><para>HAX</para>&amp;",
    "10kb": "A" * 10240,
    "rtl": "مثال.اختبار.example.com",
    "newlines": ("\r\n" * 200) + "FLOOD",
}
SAFE_STATUS_PAYLOADS = [k for k in PAYLOADS if k != "zerowidth"]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.fleetscore.routes as routes
    application = FastAPI()
    application.include_router(routes.router)
    return TestClient(application, base_url="https://testserver")


def _rows(status="Monitoring only"):
    return [
        {"title": "DMARC", "value": 10, "max": 35, "status": status},
        {"title": "SPF", "value": 20, "max": 25, "status": status},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": status},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": status},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": status},
        {"title": "Certificate policy", "value": 10, "max": 10, "status": status},
    ]


def _render(client, domain, status):
    token = store_snapshot(domain, _rows(status), 40, "rcpt-injection-probe")
    snap = load_snapshot(token)
    assert snap is not None
    r = client.get("/score/api/report", params={"token": token})
    assert r.status_code == 200, r.text[:300]
    assert r.content[:5] == b"%PDF-"
    reader = PdfReader(io.BytesIO(r.content))
    assert 5 <= len(reader.pages) <= 15
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    return text, r


def _control_chars(text):
    return {hex(ord(c)) for c in text if (ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127}


@pytest.mark.parametrize("name", SAFE_STATUS_PAYLOADS)
def test_status_payloads_render_inertly(env, name):
    payload = PAYLOADS[name]
    text, _ = _render(env, "fixture-carrier.com", "Marker " + payload)
    assert not _control_chars(text), name
    assert not (set(text) & BIDI_CHARS), name
    assert "A" * 10240 not in text
    if name in ("html", "reportlab"):
        assert "<script>alert(1)</script>" in text or "<font color=red>INJECT</font" in text


@pytest.mark.parametrize("name", list(PAYLOADS))
def test_domain_payloads_never_crash_and_markup_inert(env, name):
    payload = PAYLOADS[name]
    domain = payload + ".example.com"
    text, r = _render(env, domain, "Monitoring only")
    assert r.headers["content-type"] == "application/pdf"
    assert "A" * 10240 not in text
    assert len(text) < 30000
    if name in ("html", "reportlab"):
        assert "<script>alert(1)</script>" in text or "<font color=red>INJECT</font" in text


def test_fixed_bidi_override_in_domain_stripped_everywhere(env):
    """Regression (was OC-18 known leak): bidi overrides in domain reached raw canvas
    paths. Fixed centrally by strip_invisible at engine entry — none may survive."""
    text, _ = _render(env, "\u202eTRAC\u202c.example.com", "Monitoring only")
    assert "\u202e" not in text and "\u202c" not in text
    assert "TRAC" in text  # visible content survives, only the overrides are stripped


def test_fixed_zero_width_chars_stripped_status_and_domain(env):
    """Regression (was OC-18 known leak): zero-width chars survived both paths."""
    status_text, _ = _render(env, "fixture-carrier.com", "Marker " + PAYLOADS["zerowidth"])
    domain_text, _ = _render(env, PAYLOADS["zerowidth"] + ".example.com", "Monitoring only")
    for ch in ("\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"):
        assert ch not in status_text
        assert ch not in domain_text


def test_fixed_control_chars_in_domain_never_surface(env):
    """Regression (was OC-18 known leak): C0 controls leaked to canvas."""
    text, _ = _render(env, PAYLOADS["control"] + ".example.com", "Monitoring only")
    assert "0x0" not in _control_chars(text)
