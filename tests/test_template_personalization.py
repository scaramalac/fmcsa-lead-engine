"""Regression tests: template personalization rendering (QWEN-043).

Verifies app.outreach.render_text / spintax behavior:
- documented tokens expand
- missing fields never produce raw {{...}} (except {{unsubscribe_url}} which is resolved at send time)
  and never produce awkward blanks for the fields that have fallbacks
- proper-noun casing preserved (The Best of the West) via smart_case
- spintax resolves to one of the valid alternatives
- company names with ampersands/commas render byte-exact

Synthetic fixtures only; no network.
"""
import re

from app.outreach import render_text, spintax, smart_case


def test_documented_tokens_expand():
    lead = {
        "legal_name": "Acme Trucking LLC",
        "company_officer": "Jane Q Driver",
        "phy_state": "TX",
        "dot_number": "1234567",
    }
    extra = {
        "sender_name": "Stan",
        "previous_subject": "Quick question",
        "sender_postal_address": "Truck Safety LLC, 123 Main St, Austin, TX 78701",
    }
    tpl = (
        "Hi {{officer_first_name}} / {{first_name}} at {{company_name}} ({{state}}) DOT {{dot_number}} "
        "from {{sender_name}} re {{previous_subject}} | {{sender_postal_address}}"
    )
    out = render_text(tpl, lead, extra)
    assert "{{" not in out.replace("{{unsubscribe_url}}", "")
    assert "Jane" in out  # officer_first_name / first_name
    assert "Acme Trucking LLC" in out
    assert "TX" in out
    assert "1234567" in out
    assert "from Stan" in out
    assert "re Quick question" in out
    assert "Truck Safety LLC, 123 Main St, Austin, TX 78701" in out


def test_missing_fields_no_raw_tokens_and_fallbacks_not_blank():
    # missing legal_name / officer / state / extras -> fallbacks per implementation
    out = render_text("Hi {{first_name}} at {{company_name}} in {{state}} from {{sender_name}} re {{previous_subject}}",
                      {}, {})
    assert "{{" not in out
    # fallbacks (actual behavior)
    assert "Hi there at your company in your state from Stan re Quick question" == out
    # no awkward empty tokens like "Hi  at  in  from  re "
    assert "  " not in out
    assert "at  in" not in out


def test_missing_optional_arbitrary_field_renders_empty_not_raw():
    # unknown/missing field not in the explicit fallback set renders as empty string (actual behavior)
    out = render_text("A={{missing_field}}=B", {"legal_name": "X Co"}, {})
    assert out == "A==B"
    assert "{{" not in out
    assert "None" not in out


def test_unsubscribe_url_token_preserved_at_render_time():
    # {{unsubscribe_url}} is intentionally NOT resolved at render time (send-time token)
    body = "Body\n\nUnsub: {{unsubscribe_url}}"
    out = render_text(body, {"legal_name": "Acme"}, {})
    assert "{{unsubscribe_url}}" in out, "unsubscribe token must remain for send-time injection"
    # but other tokens in same string still render
    out2 = render_text("{{company_name}} {{unsubscribe_url}}", {"legal_name": "Acme LLC"}, {})
    assert out2.startswith("Acme LLC ")
    assert out2.endswith("{{unsubscribe_url}}")


def test_proper_noun_casing_preserved_the_best_of_the_west():
    # smart_case should preserve proper-noun capitalization, not lowercase the leading article
    assert smart_case("THE BEST OF THE WEST") == "The Best of the West"
    # also ensure render_text uses smart_case for company_name
    out = render_text("Hello {{company_name}}", {"legal_name": "THE BEST OF THE WEST"}, {})
    assert out == "Hello The Best of the West"
    # does not mangle already-mixed case
    assert smart_case("McDonalds Logistics") == "McDonalds Logistics"


def test_company_names_with_ampersands_commas_byte_exact():
    name = "A&B Trucking, Inc."
    out = render_text("Hi {{company_name}}!", {"legal_name": name}, {})
    # smart_case uppercases/lowercases all-caps? this name is mixed-case; smart_case returns as-is for mixed case
    # so it must be byte-exact.
    assert out == f"Hi {name}!"
    assert "A&B Trucking, Inc." in out

    # all-caps with ampersand/comma: smart_case will title-case tokens but must keep ampersand/comma bytes
    name2 = "A&B TRUCKING, INC"
    out2 = render_text("{{company_name}}", {"legal_name": name2}, {})
    assert "&" in out2
    assert "," in out2
    # no raw token leakage
    assert "{{" not in out2
    # byte-exact expectation for the known smart_case behavior on this input
    assert out2 == smart_case(name2)


def test_spintax_resolves_to_valid_alternative():
    tpl = "{Hi|Hello|Hey} {{company_name}}"
    lead = {"legal_name": "Acme LLC"}
    # spintax is random; sample multiple times to be robust
    seen = set()
    for _ in range(30):
        rendered = render_text(tpl, lead, {})
        out = spintax(rendered)
        assert "{{" not in out
        assert out in {"Hi Acme LLC", "Hello Acme LLC", "Hey Acme LLC"}
        seen.add(out.split()[0])
    # with 30 draws from 3 options, we should see at least 2 (probabilistic but extremely safe)
    assert len(seen) >= 2

    # nested/placeholder-containing spintax (per implementation supports {{var}} inside options)
    tpl2 = "{Hi {{first_name}}|Hello {{first_name}}}"
    out2 = spintax(render_text(tpl2, {"company_officer": "Jane Doe"}, {}))
    assert out2 in {"Hi Jane", "Hello Jane"}


def test_spintax_no_unresolved_braces_for_simple_form():
    out = spintax("{A|B} and {C|D}")
    assert out in {"A and C", "A and D", "B and C", "B and D"}
    assert "{" not in out and "}" not in out
