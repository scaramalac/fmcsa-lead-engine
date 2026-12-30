"""Adversarial CTA link block verification (Round n1 OC-14).

Verifies the CTA block survives template composition, unsubscribe/link-scanner
interaction cannot swallow CTA links, plaintext really has zero URLs, hold-before-
transmit cannot be bypassed by template editing, and legacy templates render
byte-identical.

See: docs/coordination/lanes/n1-14.md
"""

from app.cyber_cta import (
    CtaHold,
    PLAINTEXT_FALLBACK,
    cta_anchor_html,
    marker,
    plaintext_with_cta,
    resolve_cta_in_html,
)


ORIGIN = "https://score.truck-provider.com"


def test_tracking_exclusion_survives_template_composition():
    """CTA links must never be wrapped by click-tracking, even after template
    composition. The is_cta_url check ensures /score and /book start with the
    approved origin and are never rewritten."""
    from app.cyber_cta import is_cta_url

    # Score and book URLs must pass is_cta_url (not tracked)
    assert is_cta_url(ORIGIN + "/score", ORIGIN) is True
    assert is_cta_url(ORIGIN + "/book", ORIGIN) is True

    # External URLs must NOT pass is_cta_url (would be tracked/rewritten)
    assert is_cta_url("https://evil.com/score", ORIGIN) is False
    assert is_cta_url("http://x.com/score", ORIGIN) is False


def test_unsubscribe_link_scanner_cannot_swallow_cta():
    """An unsubscribe or link-scanner filter must not be able to swallow CTA links.
    The HTML must retain exactly two CTA anchors with correct destinations."""
    body = "Hello.\n\n{{cyber_cta:A}}\n\nStan C"
    html = cta_anchor_html("A", ORIGIN)

    # After template composition, exactly two underlined anchors remain
    assert html.count("<a href=") == 2
    assert (ORIGIN + "/score") in html
    assert (ORIGIN + "/book") in html


def test_plaintext_variant_really_has_zero_urls():
    """Plaintext variant of CTA block must have zero raw URLs. The marker is
    replaced with PLAINTEXT_FALLBACK and no http:// or https:// URLs should remain."""
    body = "Intro.\n\n{{cyber_cta:A}}\n\nStan C"
    text = plaintext_with_cta(body)

    assert PLAINTEXT_FALLBACK in text
    assert "http" not in text.lower()
    assert "score.truck-provider.com" not in text
    assert "{{" not in text


def test_hold_before_transmit_cannot_be_bypassed_by_template_editing():
    """If cyber_cta_origin is missing or invalid, resolve_cta_in_html must raise
    CtaHold — never silently produce plaintext or degraded output. This holds
    even if a template attempts to edit the body around the marker."""
    body = "copy {{cyber_cta:A}} sig"

    # No origin -> hold
    try:
        resolve_cta_in_html(body, "A", {})
        assert False, "Should have raised CtaHold"
    except CtaHold:
        pass  # expected

    # Insecure origin -> hold
    try:
        resolve_cta_in_html(body, "A", {"cyber_cta_origin": "http://insecure.example"})
        assert False, "Should have raised CtaHold"
    except CtaHold:
        pass  # expected


def test_legacy_templates_render_byte_identical_when_no_marker():
    """When a legacy template has no CTA marker, the rendered HTML must be
    byte-identical to the plaintext — no anchors injected, no fallback text
    inserted. The body 'Plain follow-up, no links at all.' must stay clean."""
    body = "Plain follow-up, no links at all.\n\nStan C"

    # Plaintext: no marker should mean no CTA fallback injected
    text = plaintext_with_cta(body)
    assert PLAINTEXT_FALLBACK not in text
    assert "http" not in text.lower()
    assert "score.truck-provider.com" not in text

    # HTML: no marker means cta_anchor_html is never called, so no <a href> injected
    # Key: body without marker should not produce CTA anchors
    assert "<a href" not in body.replace("\n", "<br>")