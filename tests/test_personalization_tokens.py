"""QWEN-065: personalization token coverage proofs.

Enumerates tokens actually supported by app.outreach.render_text/spintax and pins
actual behavior (no invented tokens, no guessed escaping beyond implementation).
"""
import random
import re

from app import outreach


SUPPORTED_TOKENS = [
    "company_name",
    "officer_first_name",
    "first_name",
    "state",
    "sender_name",
    "previous_subject",
    "sender_postal_address",
    "unsubscribe_url",
    "legal_name",
    "dot_number",
    "phy_city",
]


def test_enumerated_supported_tokens_render_with_synthetic_data():
    lead = {
        "dot_number": "1234567",
        "legal_name": "acme logistics llc",
        "company_officer": "JANE DOE",
        "phy_state": "TX",
        "phy_city": "Lubbock",
    }
    extra = {
        "sender_name": "Stan",
        "previous_subject": "Quick question",
        "sender_postal_address": "123 Main St, Austin, TX 78701",
    }

    rendered = {
        "company_name": outreach.render_text("{{company_name}}", lead, extra),
        "officer_first_name": outreach.render_text("{{officer_first_name}}", lead, extra),
        "first_name": outreach.render_text("{{first_name}}", lead, extra),
        "state": outreach.render_text("{{state}}", lead, extra),
        "sender_name": outreach.render_text("{{sender_name}}", lead, extra),
        "previous_subject": outreach.render_text("{{previous_subject}}", lead, extra),
        "sender_postal_address": outreach.render_text("{{sender_postal_address}}", lead, extra),
        "unsubscribe_url": outreach.render_text("{{unsubscribe_url}}", lead, extra),
        "legal_name": outreach.render_text("{{legal_name}}", lead, extra),
        "dot_number": outreach.render_text("{{dot_number}}", lead, extra),
        "phy_city": outreach.render_text("{{phy_city}}", lead, extra),
    }

    assert rendered["company_name"] == "Acme Logistics LLC"
    assert rendered["officer_first_name"] == "Jane"
    assert rendered["first_name"] == "Jane"
    assert rendered["state"] == "TX"
    assert rendered["sender_name"] == "Stan"
    assert rendered["previous_subject"] == "Quick question"
    assert rendered["sender_postal_address"] == "123 Main St, Austin, TX 78701"
    # actual behavior: unsubscribe_url is intentionally preserved unresolved at render time
    assert rendered["unsubscribe_url"] == "{{unsubscribe_url}}"
    # direct lead keys pass through raw values
    assert rendered["legal_name"] == "acme logistics llc"
    assert rendered["dot_number"] == "1234567"
    assert rendered["phy_city"] == "Lubbock"

    assert sorted(SUPPORTED_TOKENS) == sorted(rendered.keys())


def test_unknown_tokens_render_honestly_pin_actual_behavior():
    lead = {"legal_name": "Acme", "company_officer": "Jane Doe", "phy_state": "TX"}
    template = "Hi {{officer_first_name}} from {{totally_unknown_token}} in {{state}}"

    out = outreach.render_text(template, lead, {})

    # Actual behavior: unknown/missing token names resolve to empty string (not preserved, not error).
    assert out == "Hi Jane from  in TX"
    assert "{{totally_unknown_token}}" not in out


def test_missing_lead_fields_never_produce_raw_placeholders_for_strippable_tokens():
    lead = {}
    template = (
        "C={{company_name}}|F={{first_name}}|O={{officer_first_name}}|S={{state}}|"
        "SN={{sender_name}}|PS={{previous_subject}}|ADDR={{sender_postal_address}}|"
        "DOT={{dot_number}}|CITY={{phy_city}}|UNK={{nope}}"
    )
    out = outreach.render_text(template, lead, {})

    assert "C=your company" in out
    assert "F=there" in out
    assert "O=there" in out
    assert "S=your state" in out
    assert "SN=Stan" in out
    assert "PS=Quick question" in out
    assert "ADDR=[Add your postal address]" in out
    assert "DOT=" in out
    assert "CITY=" in out
    assert "UNK=" in out

    # actual behavior: all {{...}} tokens except unsubscribe_url are stripped/replaced.
    assert "{{company_name}}" not in out
    assert "{{first_name}}" not in out
    assert "{{dot_number}}" not in out
    assert "{{nope}}" not in out
    preserved = outreach.render_text("{{unsubscribe_url}} {{missing}}", {}, {})
    assert preserved == "{{unsubscribe_url}} "
    assert "{{missing}}" not in preserved


def test_tokens_inside_spintax_blocks_render_in_all_branches(monkeypatch):
    lead = {"legal_name": "acme logistics llc", "company_officer": "Jane Doe", "phy_state": "TX"}
    template = "{Hi {{officer_first_name}} at {{company_name}}|Hello {{officer_first_name}} from {{state}}}"

    monkeypatch.setattr(random, "choice", lambda seq: seq[0])
    out1 = outreach.spintax(outreach.render_text(template, lead, {}))
    assert out1 == "Hi Jane at Acme Logistics LLC"
    assert "{{" not in out1

    monkeypatch.setattr(random, "choice", lambda seq: seq[-1])
    out2 = outreach.spintax(outreach.render_text(template, lead, {}))
    assert out2 == "Hello Jane from TX"
    assert "{{" not in out2

    template2 = "{A {{unknown_x}}|B {{unknown_x}}}"
    monkeypatch.setattr(random, "choice", lambda seq: seq[0])
    assert outreach.spintax(outreach.render_text(template2, lead, {})) == "A "
    monkeypatch.setattr(random, "choice", lambda seq: seq[-1])
    assert outreach.spintax(outreach.render_text(template2, lead, {})) == "B "


def test_xss_shaped_injected_values_are_not_escaped_by_render_text_actual_behavior():
    lead = {
        "legal_name": '<script>alert("x")</script> LLC',
        "company_officer": "<img src=x onerror=alert(1)>",
        "phy_state": "<b>TX</b>",
        "dot_number": '123" onmouseover="pwn"',
    }
    out = outreach.render_text(
        "CO={{company_name}} NAME={{first_name}} ST={{state}} DOT={{dot_number}}",
        lead,
        {},
    )

    # ACTUAL behavior (pinned):
    # - render_text does plain string substitution and does NOT HTML-escape values.
    # - BUT officer_first_name/first_name go through first_name(), which strips non [A-Za-z .'-]
    #   chars and title-cases the first token; XSS payload becomes "Img" (not escaped, but mangled).
    # - company_name/state/dot_number pass through raw (smart_case only case-normalizes all-upper/lower).
    assert '<script>alert("x")</script> LLC' in out
    assert "NAME=Img" in out
    assert "<img src=x onerror=alert(1)>" not in out  # removed by first_name() sanitization, not by HTML escaping
    assert "<b>TX</b>" in out
    assert '123" onmouseover="pwn"' in out
    assert "&lt;script&gt;" not in out
    assert "&amp;" not in out

    mixed = outreach.render_text("{{company_name}}", {"legal_name": "<ScRiPt>x</ScRiPt>"}, {})
    assert mixed == "<ScRiPt>x</ScRiPt>"


def test_unsubscribe_url_preserved_but_other_missing_tokens_stripped():
    out = outreach.render_text("Visit {{unsubscribe_url}} or {{unknown}} now", {}, {})
    assert out == "Visit {{unsubscribe_url}} or  now"
    assert "{{unknown}}" not in out
    assert re.search(r"\{\{\s*unsubscribe_url\s*\}\}", out)
