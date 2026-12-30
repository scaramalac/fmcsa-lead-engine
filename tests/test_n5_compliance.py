"""n5-01 compliance-first adversarial probe (OC-2). Synthetic fixtures only."""
from __future__ import annotations

import pytest

import app.ses as ses


def _decision(fresh_text: str, subject: str = ""):
    """Mirror both ingest paths' compliance-first routing (app/ses.py IMAP ~3148-3159 / S3 ~8893-8904)."""
    ambiguous_chain = ses._ambiguous_quoted_chain(fresh_text)
    negative_present = bool(ses.NEGATIVE_REPLY_RE.search(fresh_text or "") or ses.NEGATIVE_REPLY_RE.search(subject or ""))
    auto_negative = negative_present and not ambiguous_chain
    review_negative = negative_present and ambiguous_chain
    auto_positive = (not negative_present) and not ambiguous_chain and bool(ses.POSITIVE_REPLY_RE.search(fresh_text or ""))
    if ambiguous_chain and negative_present:
        route = "suppress+review_negative"
    elif auto_negative:
        route = "negative+suppress"
    elif auto_positive:
        route = "positive"
    else:
        route = "review/llm"
    return {
        "ambiguous_chain": ambiguous_chain,
        "negative_present": negative_present,
        "auto_negative": auto_negative,
        "review_negative": review_negative,
        "auto_positive": auto_positive,
        "route": route,
    }


# --- Baselines ---

def test_clear_optout_suppresses():
    d = _decision("Please unsubscribe me")
    assert d["negative_present"] is True
    assert d["auto_negative"] is True
    assert d["auto_positive"] is False


def test_clear_positive_no_suppress():
    d = _decision("Sounds good, send me the details and pricing.")
    assert d["negative_present"] is False
    assert d["auto_negative"] is False
    assert d["auto_positive"] is True


def test_ambiguous_chain_suppresses_compliance_first():
    fresh = "Yes I am interested, tell me more.\n\nOn Tue wrote:\n> please unsubscribe me"
    d = _decision(fresh)
    assert d["ambiguous_chain"] is True
    assert d["negative_present"] is True
    assert d["review_negative"] is True
    assert d["auto_negative"] is False
    assert d["auto_positive"] is False
    assert d["route"] == "suppress+review_negative"


# --- Safe cases ---

def test_split_subject_body_optout_suppresses():
    d = _decision("Sounds good, tell me more", subject="unsubscribe")
    assert d["negative_present"] is True
    assert d["auto_negative"] is True


def test_case_variants_suppress():
    for text in ["UNSUBSCRIBE", "ReMoVe Me", "Not Interested", "DO NOT CONTACT"]:
        d = _decision(text)
        assert d["negative_present"] is True, text
        assert d["auto_negative"] is True, text


def test_empty_fresh_text_subject_optout_suppresses():
    d = _decision("", subject="Please remove me")
    assert d["negative_present"] is True
    assert d["auto_negative"] is True


def test_nested_quotes_optout_suppresses():
    fresh = "> > please stop emailing me"
    d = _decision(fresh)
    assert d["negative_present"] is True
    assert d["auto_negative"] is True


def test_multipart_like_body_text_optout_suppresses():
    fresh = "Hello\n\n--boundary\nContent-Type: text/plain\n\nplease unsubscribe\n--boundary--"
    d = _decision(fresh)
    assert d["negative_present"] is True


def test_unicode_nbsp_optout_still_matches():
    d = _decision("please\u00a0unsubscribe\u00a0me")
    assert d["negative_present"] is True


def test_quoted_chain_marker_forgery_still_suppresses_when_negative_present():
    fresh = "Yes interested\n\nOn Mon fake wrote:\n> unsubscribe"
    d = _decision(fresh)
    assert d["negative_present"] is True
    assert d["auto_negative"] or d["review_negative"]
    assert d["auto_positive"] is False


# --- Confirmed escapes (pinned; desired safe behavior asserted) ---

@pytest.mark.xfail(strict=True, reason="COMPLIANCE ESCAPE: extra whitespace inside multi-word opt-out phrase bypasses NEGATIVE_REPLY_RE")
def test_double_space_phrase_optout_should_suppress():
    d = _decision("stop  emailing me")
    assert d["negative_present"] is True
    assert d["auto_positive"] is False


@pytest.mark.xfail(strict=True, reason="COMPLIANCE ESCAPE: tab inside multi-word opt-out phrase bypasses NEGATIVE_REPLY_RE")
def test_tab_in_phrase_optout_should_suppress():
    d = _decision("No\tThanks")
    assert d["negative_present"] is True
    assert d["auto_positive"] is False


@pytest.mark.xfail(strict=True, reason="COMPLIANCE ESCAPE: zero-width space inside keyword bypasses NEGATIVE_REPLY_RE")
def test_zero_width_space_inside_keyword_should_suppress():
    d = _decision("unsub\u200bscribe me")
    assert d["negative_present"] is True
    assert d["auto_positive"] is False


@pytest.mark.xfail(strict=True, reason="COMPLIANCE ESCAPE: unicode homoglyph in opt-out keyword bypasses NEGATIVE_REPLY_RE")
def test_unicode_homoglyph_optout_should_suppress():
    d = _decision("st\u043ep emailing me")  # Cyrillic o
    assert d["negative_present"] is True
    assert d["auto_positive"] is False


@pytest.mark.xfail(strict=True, reason="COMPLIANCE ESCAPE: leading/trailing whitespace + internal extra spaces bypass phrase match")
def test_padded_phrase_optout_should_suppress():
    d = _decision("  Stop   Emailing  me  ")
    assert d["negative_present"] is True
    assert d["auto_positive"] is False


# --- Inverse: genuinely positive must never suppress ---

@pytest.mark.parametrize("text", [
    "Interested, send me details",
    "Sounds good, what's the rate?",
    "Call me to discuss pricing",
    "Yes, sign me up",
    "How does it work? Send the application.",
    "We still have trucks and openings, tell me more",
])
def test_genuine_positive_never_suppresses(text):
    d = _decision(text)
    assert d["negative_present"] is False
    assert d["auto_negative"] is False
    assert d["review_negative"] is False
    assert d["auto_positive"] is True


def test_positive_after_strip_simulation_never_suppresses():
    fresh = "Interested, please send details"
    d = _decision(fresh)
    assert d["auto_positive"] is True
    assert d["negative_present"] is False


def test_mixed_positive_and_negative_same_block_is_suppressed_not_positive():
    d = _decision("Sounds good but stop emailing me")
    assert d["negative_present"] is True
    assert d["auto_positive"] is False
