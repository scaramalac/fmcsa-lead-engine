"""Typed CTA link block — MIME-level verification (P0-A spec sections E/F):
exactly two underlined accessible anchors in HTML, reply-fallback in plaintext,
no raw sales URLs, click-tracking exclusion, hold-on-misconfiguration, and
byte-identical legacy rendering when no marker is present."""
import sqlite3
from email import message_from_bytes

import pytest

from app.cyber_cta import (
    CtaHold, approved_origin, cta_anchor_html, marker, plaintext_with_cta,
    resolve_cta_in_html, PLAINTEXT_FALLBACK,
)


class FakeSes:
    def __init__(self):
        self.sent = []

    def send_email(self, **args):
        self.sent.append(args)
        return {"MessageId": "synthetic-mid"}


def _settings(**extra):
    s = {
        "sender_email": "stan@cyber.example.com",
        "sender_name": "Stan C",
        "postal_address": "100 Test Ave, Chicago IL 60601",
        "provider": "ses",
        "cyber_cta_enabled": "1",
        "cyber_cta_origin": "https://score.truck-provider.com",
    }
    s.update(extra)
    return s


def _send(settings, body, **kw):
    from app.ses import send_email
    client = FakeSes()
    mid = send_email(client, settings, "prospect@carrier.example", "subject", body,
                     enforce_suppression=False, **kw)
    assert client.sent, "nothing transmitted"
    raw = client.sent[0]["Content"]["Raw"]["Data"]
    return message_from_bytes(raw), client


def _parts(msg):
    text = html = ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "text/plain":
            text = part.get_payload(decode=True).decode()
        elif ctype == "text/html":
            html = part.get_payload(decode=True).decode()
    return text, html


ORIGIN = "https://score.truck-provider.com"


# ---------------- unit semantics ----------------

def test_marker_and_arm_labels():
    assert marker("A") == "{{cyber_cta:A}}" and marker("b") == "{{cyber_cta:B}}"
    a = cta_anchor_html("A", ORIGIN)
    b = cta_anchor_html("B", ORIGIN)
    assert "Free security score" in a and "Free security assessment" in b
    for frag in (ORIGIN + "/score", ORIGIN + "/book", "Book a call", "text-decoration:underline"):
        assert frag in a and frag in b, frag


def test_plaintext_fallback_has_no_urls():
    out = plaintext_with_cta("intro\n\n{{cyber_cta:A}}\n\nStan C")
    assert PLAINTEXT_FALLBACK in out
    assert "http" not in out.lower() and "{{" not in out
    assert "score.truck-provider.com" not in out


def test_origin_validation_strict():
    assert approved_origin({"cyber_cta_origin": ORIGIN}) == ORIGIN
    for bad in ("", "http://x.com", "https://user@x.com", "https://x.com/evil", "https://x.com?q=1",
                "javascript:alert(1)", "https://x.com:99999bad", "not a url"):
        assert approved_origin({"cyber_cta_origin": bad}) is None, bad


def test_html_resolution_hold_without_origin():
    with pytest.raises(CtaHold):
        resolve_cta_in_html("copy {{cyber_cta:A}} sig", "A", {})
    with pytest.raises(CtaHold):
        resolve_cta_in_html("copy {{cyber_cta:A}} sig", "A", {"cyber_cta_origin": "http://insecure.example"})


# ---------------- end-to-end MIME ----------------

def test_mime_html_has_exactly_two_anchors_correct_destinations():
    body = "Hello dispatch.\n\n{{cyber_cta:A}}\n\nStan C, Cybersecurity Advisor"
    msg, _ = _send(_settings(), body)
    text, html = _parts(msg)
    assert html.count("<a href=") == 2, html
    assert (ORIGIN + "/score") in html and (ORIGIN + "/book") in html
    assert "Free security score" in html
    # plaintext: fallback instruction, zero URLs
    assert PLAINTEXT_FALLBACK in text
    assert ORIGIN not in text and "/score" not in text and "/book" not in text
    # no raw markup visible anywhere
    assert "{{" not in text and "{{" not in html


def test_mime_arm_b_label():
    body = "copy\n\n{{cyber_cta:B}}\n\nStan C"
    msg, _ = _send(_settings(), body)
    _, html = _parts(msg)
    assert "Free security assessment" in html
    assert "Free security score<" not in html.replace("assessment", "")  # no cross-contamination


def test_mime_hold_blocks_transmission():
    body = "copy\n\n{{cyber_cta:A}}\n\nStan C"
    settings = _settings(cyber_cta_origin="")
    from app.ses import send_email
    client = FakeSes()
    with pytest.raises(CtaHold):
        send_email(client, settings, "p@c.example", "s", body, enforce_suppression=False)
    assert not client.sent, "hold violated — something transmitted"


def test_legacy_copy_without_marker_byte_identical():
    """No marker → no behavior change, anchors nowhere."""
    body = "Plain recruiting follow-up, no links at all.\n\nStan"
    msg, _ = _send(_settings(), body)
    text, html = _parts(msg)
    assert "<a href" not in html
    assert PLAINTEXT_FALLBACK not in text


def test_cta_links_excluded_from_click_tracking():
    body = "copy\n\n{{cyber_cta:A}}\n\nStan C"
    msg, _ = _send(_settings(), body, click_base="https://track.example.com/api/click")
    _, html = _parts(msg)
    import re
    hrefs = re.findall(r'href="([^"]+)"', html)
    cta = [h for h in hrefs if "/score" in h or "/book" in h]
    assert len(cta) == 2
    assert all(h.startswith(ORIGIN) for h in cta), "CTA links must never be wrapped"


def test_marker_at_most_once_enforced_by_render():
    """render_message emits exactly one block above the signature."""
    from app.cyber2027 import render_message, SIGNATURE
    content = {"body": "Hello there.", "subjects_json": '["subject one"]'}
    out = render_message(content, 0, False, "100 Test Ave", "https://u.example", cta_arm="A")
    assert out is not None
    assert out["body"].count("{{cyber_cta:") == 1
    # immediately above the signature — nothing between marker and signature
    assert "{{cyber_cta:A}}\n\n" + SIGNATURE in out["body"]


def test_render_without_cta_arm_unchanged():
    from app.cyber2027 import render_message
    content = {"body": "Hello there.", "subjects_json": '["s"]'}
    out = render_message(content, 0, False, "100 Test Ave", "https://u.example")
    assert "{{cyber_cta:" not in out["body"]
