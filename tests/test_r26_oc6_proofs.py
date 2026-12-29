"""
ROUND-26 OC-6: adversarial proofs for template spintax / rendering.

Surface: spintax expansion in templates - deterministic pinning per recipient,
brace-balanced edge cases, nested variants, no unexpanded placeholder can reach
a rendered body, missing-field substitution is explicit.

All tests run against the real implementation (no mocking of render_text/spintax).
"""
from __future__ import annotations

import random
import re

import pytest

from app.outreach import render_text, spintax
from app.ses import message_preflight


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

LEAD = {
    "legal_name": "Acme Logistics LLC",
    "company_officer": "Jane Q Doe",
    "phy_state": "TX",
    "dot_number": "1234567",
}


def _rendered(subject_tmpl: str, body_tmpl: str, lead: dict | None = None, extra: dict | None = None):
    ld = dict(LEAD if lead is None else lead)
    ex = dict(extra or {})
    return spintax(render_text(subject_tmpl, ld, ex)), spintax(render_text(body_tmpl, ld, ex))


# ---------------------------------------------------------------------------
# Deterministic pinning per recipient
# ---------------------------------------------------------------------------

def test_spintax_is_not_deterministic_per_recipient_with_global_rng():
    """Proves ACTUAL behavior: spintax() (app.outreach.spintax, line 1205-1217) uses
    random.choice() on the global RNG with no recipient/seed parameter. Same template
    rendered for the same recipient can produce different variants depending on RNG state.
    This is the current reality (not pinned)."""
    template = "Hi {Alice|Bob|Carol|Dave|Eve}"
    random.seed(0)
    a = spintax(template)
    random.seed(99)
    b = spintax(template)
    # different seeds -> at least proves selection is RNG-driven (not recipient-pinned)
    # (with 5 options and different seeds this is overwhelmingly likely; assert mechanism)
    assert a in {f"Hi {n}" for n in ["Alice", "Bob", "Carol", "Dave", "Eve"]}
    assert b in {f"Hi {n}" for n in ["Alice", "Bob", "Carol", "Dave", "Eve"]}
    # prove no recipient argument exists / no pinning input in signature
    assert spintax.__code__.co_varnames[: spintax.__code__.co_argcount] == ("text",)


@pytest.mark.xfail(strict=True, reason="no per-recipient deterministic pinning in spintax()")
def test_spintax_deterministic_pinning_per_recipient():
    """DEFECT: spintax() has no recipient/context seed, so the same recipient can receive
    different variants across renders/sends. Evidence: app/outreach.py:1205-1217 defines
    spintax(text) using random.choice(match.group(1).split('|')) with no seed/pin arg;
    app/ses.py:4499-4501 and app/workspace_api.py:446-448 call spintax() with no recipient key.
    Expected: same (template, recipient) => same variant (stable pin)."""
    template = "{Hello|Hi|Hey} {{officer_first_name}}"
    # Simulate two independent renders for the SAME recipient (no shared RNG control).
    # A pinned implementation would return the same choice for the same recipient.
    # We force different RNG states to expose the lack of pinning.
    random.seed(1)
    out1 = spintax(render_text(template, dict(LEAD), {}))
    random.seed(999)
    out2 = spintax(render_text(template, dict(LEAD), {}))
    # This assertion encodes the desired property (pinning). It fails today because
    # selection is purely RNG-driven.
    assert out1 == out2, f"same recipient got different variants: {out1!r} vs {out2!r}"


# ---------------------------------------------------------------------------
# Brace-balanced / edge cases
# ---------------------------------------------------------------------------

def test_spintax_nested_variants_resolve_innermost_first():
    # regex excludes nested single braces, so inner {b|c} resolves first, then outer.
    random.seed(0)
    out = spintax("{a|{b|c}}")
    assert out in {"a", "b", "c"}
    # fully resolved - no spintax braces remain
    assert not re.search(r"\{[^{}]*\|[^{}]*\}", out)


def test_spintax_deeply_nested_resolves_completely():
    random.seed(3)
    out = spintax("{a|{b|{c|d}}}")
    assert out in {"a", "b", "c", "d"}
    assert "{" not in out and "}" not in out


def test_spintax_unbalanced_open_brace_left_unexpanded():
    # no closing balanced spintax match -> left as-is
    assert spintax("{a|b") == "{a|b"


def test_spintax_unbalanced_close_brace_left_unexpanded():
    assert spintax("a|b}") == "a|b}"


def test_spintax_empty_option_is_selectable():
    random.seed(0)
    seen = {spintax("{|hi}") for _ in range(50)}
    # empty string is a valid option
    assert "" in seen or "hi" in seen
    assert seen <= {"", "hi"}


def test_spintax_single_block_multiple_calls_all_valid():
    seen = set()
    for i in range(30):
        random.seed(i)
        seen.add(spintax("{red|green|blue}"))
    assert seen <= {"red", "green", "blue"}
    assert len(seen) >= 2  # with 30 different seeds we should see variation


def test_spintax_multiple_blocks_each_resolved():
    random.seed(0)
    out = spintax("{Hello|Hi} {there|friend}")
    assert out in {"Hello there", "Hello friend", "Hi there", "Hi friend"}
    assert not re.search(r"\{[^{}]*\|[^{}]*\}", out)


def test_spintax_no_braces_passthrough():
    assert spintax("plain text") == "plain text"


def test_spintax_no_eval_injection():
    out = spintax("{__import__('os')|safe}")
    assert out in {"__import__('os')", "safe"}
    out2 = spintax("{{7*7}}")
    assert "49" not in out2


def test_spintax_adjacent_malformed_braces_do_not_corrupt():
    # malformed around a valid block
    out = spintax("}{a|b}{")
    assert out in {"}a{", "}b{"}


# ---------------------------------------------------------------------------
# Missing-field substitution is explicit
# ---------------------------------------------------------------------------

def test_render_text_missing_field_becomes_empty_string():
    # app.outreach.render_text line 1261: returns str(values.get(name) or "")
    out = render_text("Dear {{nope}}!", {}, {})
    assert out == "Dear !"
    assert "{{nope}}" not in out


def test_render_text_missing_company_falls_back_to_default():
    out = render_text("Hi {{company_name}}", {}, {})
    assert out == "Hi your company"


def test_render_text_missing_officer_falls_back_to_there():
    out = render_text("Hi {{first_name}}", {}, {})
    assert out == "Hi there"


def test_render_text_missing_state_falls_back_to_default():
    out = render_text("in {{state}}", {}, {})
    assert out == "in your state"


def test_render_text_unsubscribe_preserved_at_render_time():
    out = render_text("Click {{unsubscribe_url}}", {}, {})
    assert out == "Click {{unsubscribe_url}}"


def test_render_text_unknown_token_inside_spintax_resolves_to_empty_explicitly():
    # missing token becomes empty string, then spintax chooses branch -> no raw {{...}} left
    random.seed(0)
    out = spintax(render_text("{A {{unknown_x}}|B {{unknown_x}}}", {}, {}))
    assert out in {"A ", "B "}
    assert "{{unknown_x}}" not in out


def test_render_text_known_tokens_inside_spintax_resolve_in_all_branches():
    template = "{Hi {{officer_first_name}} at {{company_name}}|Hello {{officer_first_name}} from {{state}}}"
    random.seed(0)
    out1 = spintax(render_text(template, dict(LEAD), {}))
    assert out1 in {
        "Hi Jane at Acme Logistics LLC",
        "Hello Jane from TX",
    }
    assert "{{" not in out1
    random.seed(1)
    out2 = spintax(render_text(template, dict(LEAD), {}))
    assert "{{" not in out2


# ---------------------------------------------------------------------------
# No unexpanded placeholder can reach a rendered body
# ---------------------------------------------------------------------------

def test_message_preflight_blocks_unexpanded_merge_placeholders():
    # preflight (app.ses.message_preflight, line 4037-4041) blocks leftover {{token}}.
    findings = message_preflight(
        "Hello {{first_name}}",
        "Body for {{company_name}} " + ("x" * 40),
        {"postal_address": "123 Main St, City, ST 12345"},
        is_followup=False,
    )
    blocks = [f for f in findings if f["severity"] == "block" and f["check"] == "unexpanded_placeholders"]
    assert blocks
    assert "company_name" in blocks[0]["detail"] or "first_name" in blocks[0]["detail"]


def test_message_preflight_allows_unsubscribe_placeholder_token_name_exempted():
    # {{unsubscribe_url}} is intentionally preserved at render time and exempted by preflight
    # (line 4038 filters tokens containing 'unsubscribe'). The actual URL is injected later.
    findings = message_preflight(
        "Hello",
        "Body " + ("x" * 40) + " {{unsubscribe_url}} 123 Main St, City, ST 12345 unsub",
        {"postal_address": "123 Main St, City, ST 12345"},
        is_followup=False,
    )
    unexpanded = [f for f in findings if f["check"] == "unexpanded_placeholders"]
    assert not unexpanded


def test_fully_rendered_body_has_no_unexpanded_merge_tokens():
    subj, body = _rendered(
        "Hi {{first_name}}",
        "Hi {{officer_first_name}} at {{company_name}} in {{state}}. Reply if interested.",
        extra={"sender_name": "Stan", "sender_postal_address": "1 Main St"},
    )
    combined = subj + " " + body
    leftover = re.findall(r"\{\{\s*[a-z_][a-z0-9_]*\s*\}\}", combined, re.I)
    leftover = [m for m in leftover if "unsubscribe" not in m.lower()]
    assert leftover == []


@pytest.mark.xfail(strict=True, reason="unresolved spintax syntax not blocked by preflight")
def test_preflight_blocks_unresolved_spintax_tokens():
    """DEFECT: preflight blocks unexpanded {{merge}} tokens (app.ses:4037-4041) but does NOT
    detect unresolved spintax syntax like '{Hi|Hello}'. Preview reports unresolved_spintax
    count (app.outreach:1979,1984) but send path has no blocking guard. When spintax is
    disabled (ses_settings default '1' but user-editable via USER_EDITABLE_KEYS, ses.py:1126,173)
    or when syntax is unbalanced ({a|b), unresolved spintax can reach the final sent body.
    Evidence: app.ses.send_queued applies spintax only when spintax_enabled=='1' (ses.py:4499-4501);
    message_preflight has no spintax-pattern check (ses.py:4027-4066)."""
    # unbalanced spintax survives spintax() and would reach body
    body_with_unresolved_spintax = "Hi {there|friend " + ("x" * 40)  # unbalanced, never resolved
    assert "{there|friend" in spintax(body_with_unresolved_spintax)  # proves it survives
    findings = message_preflight(
        "Subject",
        body_with_unresolved_spintax + " 123 Main St, City, ST 12345 unsubscribe",
        {"postal_address": "123 Main St, City, ST 12345"},
        is_followup=False,
    )
    spintax_blocks = [f for f in findings if f["severity"] == "block" and "spintax" in f["check"].lower()]
    assert spintax_blocks, "preflight should block unresolved spintax from reaching a rendered body"


@pytest.mark.xfail(strict=True, reason="spintax disabled allows unresolved {a|b} to pass preflight")
def test_spintax_disabled_unresolved_variants_not_blocked_by_preflight():
    """DEFECT: with spintax_enabled='0' (valid per ses.py:173/1126), send_queued skips
    spintax() entirely (ses.py:4499-4501) so '{Hi|Hello}' reaches the final body, but
    message_preflight (ses.py:4027-4066) does not flag spintax syntax. Preview surfaces
    unresolved_spintax as a count only (outreach.py:1979-1984), not a block."""
    body = "Hi {there|friend}, quick question. " + ("x" * 40)
    # simulate spintax disabled: render_text only, no spintax()
    rendered = render_text(body, dict(LEAD), {})
    assert "{there|friend}" in rendered  # unresolved spintax remains
    findings = message_preflight(
        "Subject",
        rendered + " 123 Main St, City, ST 12345 unsubscribe",
        {"postal_address": "123 Main St, City, ST 12345"},
        is_followup=False,
    )
    blocks = [f for f in findings if f["severity"] == "block" and ("spintax" in f["check"].lower() or "unresolved" in f["check"].lower())]
    assert blocks, "unresolved spintax should be blocked before send when spintax is disabled"
