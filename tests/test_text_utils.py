"""Unit tests for the pure text helpers in app.outreach: spintax() and smart_case()."""

import random
import re

from app.outreach import smart_case, spintax


# --- spintax ---------------------------------------------------------------


def test_spintax_plain_text_is_unchanged():
    text = "Hello world, no choices here."
    assert spintax(text) == text


def test_spintax_single_group_returns_one_of_the_alternatives():
    options = {"one", "two", "three"}
    for _ in range(100):
        result = spintax("{one|two|three}")
        assert result in options


def test_spintax_two_alternatives_membership_invariant_over_uncontrolled_iterations():
    allowed = {"alpha", "beta"}
    for _ in range(200):
        result = spintax("{alpha|beta}")
        assert result in allowed
        assert "{" not in result
        assert "}" not in result


def test_spintax_forced_first_alternative(monkeypatch):
    monkeypatch.setattr(random, "choice", lambda options: options[0])
    assert spintax("{alpha|beta}") == "alpha"


def test_spintax_forced_last_alternative(monkeypatch):
    monkeypatch.setattr(random, "choice", lambda options: options[-1])
    assert spintax("{alpha|beta}") == "beta"


def test_spintax_multiple_groups_each_expand():
    pattern = re.compile(r"^[ab] x [cd]$")
    for _ in range(100):
        result = spintax("{a|b} x {c|d}")
        assert pattern.match(result), result


def test_spintax_multiple_groups_combine_independently(monkeypatch):
    picks = iter((0, 1, 1, 0, 0, 0, 1, 1))
    monkeypatch.setattr(random, "choice", lambda options: options[next(picks)])
    assert spintax("{a|b} x {c|d}") == "a x d"
    assert spintax("{a|b} x {c|d}") == "b x c"
    assert spintax("{a|b} x {c|d}") == "a x c"
    assert spintax("{a|b} x {c|d}") == "b x d"
    assert list(picks) == []


def test_spintax_nested_group_expands_fully(monkeypatch):
    cases = [
        ((0, 0), "a"),
        ((0, 1), "b"),
        ((1, 0), "a"),
        ((1, 1), "c"),
    ]
    for indices, expected in cases:
        monkeypatch.setattr(
            random,
            "choice",
            lambda options, seq=iter(indices): options[next(seq)],
        )
        result = spintax("{a|{b|c}}")
        assert result == expected
        assert "{" not in result
        assert "}" not in result


def test_spintax_double_brace_placeholders_are_not_treated_as_groups():
    options = {"hi {{name}}", "hello {{name}}"}
    for _ in range(100):
        result = spintax("{hi {{name}}|hello {{name}}}")
        assert result in options
        assert "{{name}}" in result


def test_spintax_empty_string_returns_empty_string():
    assert spintax("") == ""


def test_spintax_lone_opening_brace_is_unchanged():
    text = "a lone { with no closing brace"
    assert spintax(text) == text


def test_spintax_unclosed_group_is_unchanged():
    text = "{one|two still open"
    assert spintax(text) == text


def test_spintax_preserves_text_around_the_group():
    assert spintax("Hi {there|friend}, welcome.") in {
        "Hi there, welcome.",
        "Hi friend, welcome.",
    }


# --- smart_case ------------------------------------------------------------


def test_smart_case_all_caps_to_title_case():
    assert smart_case("ACME TRUCKING") == "Acme Trucking"


def test_smart_case_all_lower_to_title_case():
    assert smart_case("acme trucking") == "Acme Trucking"


def test_smart_case_lowercases_small_word_and_uppercases_acronym():
    result = smart_case("SMITH AND SONS LLC")
    assert result == "Smith and Sons LLC"
    assert " and " in result
    assert result.endswith(" LLC")


def test_smart_case_keeps_inc_acronym_with_period():
    # "inc." matches the acronym list entry "inc"; the trailing period is kept.
    assert smart_case("ABC INC.") == "Abc INC."


def test_smart_case_mixed_case_passes_through_unchanged():
    assert smart_case("Acme Trucking") == "Acme Trucking"
    assert smart_case("AcMe TRUCKING") == "AcMe TRUCKING"


def test_smart_case_empty_string_returns_empty_string():
    assert smart_case("") == ""


def test_smart_case_none_returns_empty_string():
    # (name or "").strip() turns None into "".
    assert smart_case(None) == ""


def test_smart_case_of_is_lowercase():
    assert smart_case("TRUCKING OF AMERICA") == "Trucking of America"


def test_smart_case_strips_surrounding_whitespace():
    assert smart_case("  ACME TRUCKING  ") == "Acme Trucking"


def test_smart_case_whitespace_only_returns_empty_string():
    assert smart_case("   ") == ""


def test_smart_case_leading_small_word_stays_capitalized():
    # the leading word is part of the proper noun — "The" capitalizes even though
    # interior articles lowercase ("the Best..." would be wrong for a company name).
    # fixed by CTO after QWEN-001 surfaced the defect as a documented known-issue.
    assert smart_case("THE BEST OF THE WEST") == "The Best of the West"
    assert smart_case("ANDREWS AND SONS") == "Andrews and Sons"
