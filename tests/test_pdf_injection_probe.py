"""
Night round n1 / OC-3: PDF content-injection probe (verify-only).

Probes dynamic content sanitization in the PDF engine:
- control chars, bidi overrides, zero-width chars
- HTML-ish tags / reportlab markup injection in dynamic fields (domain, report_title, advisor_name, etc.)
- 10KB strings
- unicode RTL domain parts
- newline floods

Asserts: generation never crashes and dangerous markup / bidi / control chars are not rendered inertly-leaky.
Documents any leak/crash as xfail (no fixes). Synthetic fixtures only.
"""
from __future__ import annotations

import io
import os
import re

import pytest
from pypdf import PdfReader

from app.fleetscore.pdfreport.engine import build_report, esc
from app.fleetscore.pdfreport.snapshots import store_snapshot, load_snapshot


ROWS = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


def _build(domain, branding=None):
    snap = {
        "domain": domain,
        "rows": [dict(r) for r in ROWS],
        "score": sum(r["value"] for r in ROWS),
        "receipt": "r-inject",
        "generated_at": "2026-12-29T12:00:00+00:00",
    }
    return build_report(snap, branding or {})


def _text(pdf_bytes):
    r = PdfReader(io.BytesIO(pdf_bytes))
    return "".join((p.extract_text() or "") for p in r.pages)


def _assert_valid_pdf(pdf_bytes):
    assert pdf_bytes[:5] == b"%PDF-"
    r = PdfReader(io.BytesIO(pdf_bytes))
    assert len(r.pages) >= 5
    for p in r.pages:
        assert p.mediabox.width == 612 and p.mediabox.height == 792


# --- esc() unit-level invariants (defense in depth) ---

def test_esc_strips_bidi_and_controls_and_escapes_markup():
    raw = "abc\u202eRTL\u200f<font color='red'>X</font>&\x00\x07\x1fdef"
    out = esc(raw)
    assert "<" not in out and ">" not in out
    assert "&amp;" in out
    assert "\u202e" not in out and "\u200f" not in out
    assert "\x00" not in out and "\x07" not in out and "\x1f" not in out
    assert "abc" in out and "def" in out


def test_esc_handles_newlines_and_tabs_leniently():
    # newlines/tabs are not control-stripped by the current regex (only \x00-\x08\x0b\x0c\x0e-\x1f)
    out = esc("line1\nline2\tline3\r")
    assert "line1" in out and "line2" in out and "line3" in out


# --- domain / dynamic field injection probes ---

@pytest.mark.parametrize("domain", [
    "safe.example.com",
    "<script>alert(1)</script>.example.com",
    "a</para><para>INJECTED</para>.example.com",
    "x&y<z>'\".example.com",
    "bidi\u202eexample\u202c.com",
    "zero\u200bwidth\u200djoiner.example.com",
    "rtl-\u2066evil\u2069.example.com",
    "ctrl\x00\x01\x02\x07\x1f.example.com",
    "newline\nflood\r\nhost.example.com",
    ("long." * 2000) + "example.com",  # ~10KB
])
def test_domain_injection_never_crashes(domain):
    # Hard invariant: generation must never crash on hostile dynamic content.
    pdf = _build(domain)
    _assert_valid_pdf(pdf)
    _text(pdf)  # extraction must also not fail


@pytest.mark.xfail(strict=True, reason="engine.py draws domain via raw canvas.drawString (cover/footer/confidential/TOC) without esc(); markup/bidi leak into rendered text. See docs/coordination/findings/n1-injection-OC-3.md")
@pytest.mark.parametrize("domain,token", [
    ("<script>alert(1)</script>.example.com", "<script"),
    ("a</para><para>INJECTED</para>.example.com", "</para>"),
    ("bidi\u202eexample\u202c.com", "\u202e"),
])
def test_domain_injection_leaks_into_rendered_text_defect(domain, token):
    # Documented defect: these SHOULD be inert but currently leak because canvas drawString
    # bypasses esc() for domain in cover/footer/confidential string.
    pdf = _build(domain)
    txt = _text(pdf)
    assert token.lower() not in txt.lower()


@pytest.mark.xfail(strict=True, reason="engine.py draws domain via raw canvas.drawString without esc(); reportlab-markup-like tags leak into rendered/extracted text. See docs/coordination/findings/n1-injection-OC-3.md")
def test_reportlab_markup_injection_in_domain_is_escaped():
    # ReportLab Paragraph uses a mini-HTML dialect; tags must be escaped so they render as text.
    domain = '<font color="red">PWN</font>.<img src="x">.example.com'
    pdf = _build(domain)
    _assert_valid_pdf(pdf)
    txt = _text(pdf)
    # the literal words should appear (escaped then rendered), but no live tag
    assert "PWN" in txt or "font" in txt.lower() or "img" in txt.lower() or "example.com" in txt
    # must not contain unescaped angle brackets
    assert "<font" not in txt.lower()
    assert "<img" not in txt.lower()


def test_newline_flood_domain_does_not_crash():
    domain = ("line\n" * 2000) + "end.example.com"
    pdf = _build(domain)
    _assert_valid_pdf(pdf)


def test_10kb_unicode_rtl_domain_does_not_crash():
    # RTL-heavy long domain (>10KB)
    domain = ("abc\u202e\u0627\u0644\u0634\u0631\u0643\u0629." * 1200) + "example.com"
    assert len(domain) > 10000
    pdf = _build(domain)
    _assert_valid_pdf(pdf)
    txt = _text(pdf)
    # defect: bidi leaks because domain drawn via raw canvas (documented below)


# --- branding / other dynamic fields ---

@pytest.mark.parametrize("field,value", [
    ("report_title", '<font color="red">TITLE</font>'),
    ("advisor_name", 'Stan<script>alert(1)</script>'),
    ("advisor_title", 'Advisor\u202eEVIL'),
    ("brand_line", 'Brand\x00\x07Control'),
    ("booking_url", 'https://example.com/<b>bold</b>'),
    ("score_url", 'https://example.com/\n\nflood'),
    ("disclaimer", 'X' * 12000),
    ("phone", '+1<script>pwn</script>555'),
    ("email", 'a@b.com<iframe>'),
    ("website", 'https://ex.com/\u2066rtl\u2069'),
])
def test_branding_dynamic_fields_never_crash(field, value):
    # Hard invariant: no crash regardless of hostile content.
    branding = {field: value}
    pdf = _build("clean.example.com", branding=branding)
    _assert_valid_pdf(pdf)
    _text(pdf)


@pytest.mark.xfail(strict=True, reason="engine.py draws branding fields (report_title/advisor_name/advisor_title/phone/email) via raw canvas.drawString without esc(); markup/bidi leak. See docs/coordination/findings/n1-injection-OC-3.md")
@pytest.mark.parametrize("field,value,token", [
    ("report_title", '<font color="red">TITLE</font>', "<font"),
    ("advisor_name", 'Stan<script>alert(1)</script>', "<script"),
    ("advisor_title", 'Advisor\u202eEVIL', "\u202e"),
    ("phone", '+1<script>pwn</script>555', "<script"),
    ("email", 'a@b.com<iframe>', "<iframe"),
])
def test_branding_dynamic_fields_leak_defect(field, value, token):
    # Documented defect: these SHOULD be sanitized but canvas drawString bypasses esc().
    branding = {field: value}
    pdf = _build("clean.example.com", branding=branding)
    txt = _text(pdf)
    assert token.lower() not in txt.lower()


def test_branding_10kb_newline_flood_does_not_crash():
    branding = {
        "report_title": ("T\n" * 5000),
        "advisor_name": ("N\r\n" * 3000),
        "disclaimer": ("D\n" * 5000),
    }
    pdf = _build("clean.example.com", branding=branding)
    _assert_valid_pdf(pdf)


# --- snapshot store path (server-authorized input) ---

def test_store_snapshot_accepts_weird_domain_and_generation_safe(tmp_path, monkeypatch):
    # store_snapshot validates rows but stores domain as given; generation must still be safe (no crash).
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    weird = '<font color="red">PWN</font>\u202eRTL\x00CTRL' + ("X" * 2000) + ".example.com"
    token = store_snapshot(weird, [dict(r) for r in ROWS], 40.0, "receipt-x")
    snap = load_snapshot(token)
    assert snap is not None
    # domain is stored (not mutated by store_snapshot) - generation must not crash
    pdf = build_report(snap, {})
    _assert_valid_pdf(pdf)
    txt = _text(pdf)
    # defect documented separately: canvas domain rendering bypasses esc() so markup/bidi may leak.
    # invariant here: PDF is valid and extractable.
    assert len(txt) > 100


def test_store_snapshot_rejects_unknown_rows_but_keeps_safe_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    bad_rows = [{"title": "<script>x</script>", "value": 999, "max": 10, "status": "<b>bad</b>"}] + [dict(r) for r in ROWS]
    token = store_snapshot("ok.example.com", bad_rows, 999, "receipt-y")
    snap = load_snapshot(token)
    assert snap is not None
    # unknown indicator dropped; score recomputed from valid rows only
    assert all(r["title"] in {"DMARC", "SPF", "DNSSEC", "MTA-STS", "TLS reporting", "Certificate policy"} for r in snap["rows"])
    assert snap["score"] == sum(r["value"] for r in ROWS)
    pdf = build_report(snap, {})
    _assert_valid_pdf(pdf)


# --- documented leaks / crashes (xfail, no fix) ---

@pytest.mark.xfail(strict=False, reason="probe: if esc() misses a dangerous char class this will xfail; documents leak without fixing")
def test_no_zero_width_chars_in_rendered_text():
    # zero-width chars are NOT stripped by current esc() (only bidi overrides + C0 controls). Document if they leak.
    domain = "zw\u200b\u200c\u200d\u2060.example.com"
    pdf = _build(domain)
    txt = _text(pdf)
    assert "\u200b" not in txt and "\u200c" not in txt and "\u200d" not in txt and "\u2060" not in txt
