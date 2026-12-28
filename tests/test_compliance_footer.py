"""Regression tests: CAN-SPAM compliance footer injection (QWEN-040).

Covers apply_compliance_footer rendering-layer invariants:
- appends postal address + unsubscribe exactly once
- never duplicates on re-application (idempotent)
- preserves existing body content byte-for-byte above the footer
- handles empty/whitespace bodies
- unsubscribe URL token interpolation correct
Synthetic fixtures only; no network.
"""
from app.ses import apply_compliance_footer


POSTAL = "Truck Safety LLC, 123 Main St, Austin, TX 78701"
UNSUB = "https://portal.example.test/api/unsub/abc123token"


def test_appends_postal_and_unsubscribe_once():
    body = "Hello there.\n\nThis is the message."
    out = apply_compliance_footer(body, {"postal_address": POSTAL}, UNSUB)
    assert out.startswith(body) or out.startswith(body.rstrip())
    assert out.count(POSTAL) == 1
    assert out.count("Unsubscribe: " + UNSUB) == 1
    # postal comes before unsubscribe (footer order per implementation)
    assert out.index(POSTAL) < out.index("Unsubscribe: " + UNSUB)
    # original body content preserved byte-for-byte at top
    assert out[: len("Hello there.\n\nThis is the message.")] == "Hello there.\n\nThis is the message."


def test_idempotent_no_duplicate_on_reapplication():
    body = "Hi {{first_name}}"
    once = apply_compliance_footer(body, {"postal_address": POSTAL}, UNSUB)
    twice = apply_compliance_footer(once, {"postal_address": POSTAL}, UNSUB)
    thrice = apply_compliance_footer(twice, {"postal_address": POSTAL}, UNSUB)
    assert twice == once
    assert thrice == once
    assert once.count(POSTAL) == 1
    assert once.count("Unsubscribe: " + UNSUB) == 1
    assert once.count("Unsubscribe:") == 1


def test_preserves_existing_body_byte_for_byte_above_footer():
    # includes leading/trailing internal whitespace/newlines that must remain intact
    body = "Line 1\n  indented line 2\n\nLine 3\twith-tab"
    out = apply_compliance_footer(body, {"postal_address": POSTAL}, UNSUB)
    assert out.startswith(body), "original body bytes must be preserved at the start"
    suffix = out[len(body):]
    assert POSTAL in suffix
    assert "Unsubscribe: " + UNSUB in suffix


def test_empty_and_whitespace_bodies():
    out_empty = apply_compliance_footer("", {"postal_address": POSTAL}, UNSUB)
    assert out_empty.count(POSTAL) == 1
    assert out_empty.count("Unsubscribe: " + UNSUB) == 1
    # no crash, content present
    assert "Unsubscribe:" in out_empty

    out_ws = apply_compliance_footer("   \n\n  ", {"postal_address": POSTAL}, UNSUB)
    assert out_ws.count(POSTAL) == 1
    assert out_ws.count("Unsubscribe: " + UNSUB) == 1
    # body was whitespace-only; footer still appended cleanly (rstrip applied)
    assert out_ws.lstrip().startswith(POSTAL) or out_ws.startswith("\n")


def test_unsubscribe_token_interpolation_replaces_placeholder():
    body = "Hello\n\nTo stop emails: {{unsubscribe_url}}\nThanks"
    out = apply_compliance_footer(body, {"postal_address": POSTAL}, UNSUB)
    assert "{{unsubscribe_url}}" not in out
    assert out.count(UNSUB) == 1, "placeholder replaced in-place; no extra unsubscribe line appended"
    assert "To stop emails: " + UNSUB in out
    # postal still appended
    assert out.count(POSTAL) == 1
    # body structure around replacement preserved
    assert out.startswith("Hello\n\nTo stop emails: " + UNSUB + "\nThanks")


def test_unsubscribe_token_interpolation_idempotent():
    body = "Click {{unsubscribe_url}} to opt out."
    once = apply_compliance_footer(body, {"postal_address": POSTAL}, UNSUB)
    twice = apply_compliance_footer(once, {"postal_address": POSTAL}, UNSUB)
    assert twice == once
    assert once.count(UNSUB) == 1
    assert "{{unsubscribe_url}}" not in once


def test_postal_override_wins_and_no_placeholder_address():
    body = "Body"
    settings = {"postal_address": "GLOBAL FALLBACK ADDR"}
    out = apply_compliance_footer(body, settings, UNSUB, postal_override=POSTAL)
    assert POSTAL in out
    assert "GLOBAL FALLBACK ADDR" not in out
    assert out.count(POSTAL) == 1

    # placeholder sentinel is never appended
    out2 = apply_compliance_footer("Body", {"postal_address": "[Add your postal address]"}, UNSUB)
    assert "[Add your postal address]" not in out2
    # but unsubscribe still present
    assert "Unsubscribe: " + UNSUB in out2


def test_signature_prepended_before_compliance_block():
    body = "Hello"
    sig = "-- Stan\nTruck Safety"
    out = apply_compliance_footer(body, {"postal_address": POSTAL}, UNSUB, signature_override=sig)
    assert out.count(sig) == 1
    assert out.count(POSTAL) == 1
    assert out.count("Unsubscribe: " + UNSUB) == 1
    # signature before postal before unsubscribe
    assert out.index(sig) < out.index(POSTAL) < out.index("Unsubscribe: " + UNSUB)
    # idempotent with signature
    again = apply_compliance_footer(out, {"postal_address": POSTAL}, UNSUB, signature_override=sig)
    assert again == out


def test_no_unsubscribe_url_still_adds_postal_once():
    body = "Hello"
    out = apply_compliance_footer(body, {"postal_address": POSTAL}, "")
    assert out.count(POSTAL) == 1
    assert "Unsubscribe:" not in out
    assert apply_compliance_footer(out, {"postal_address": POSTAL}, "") == out
