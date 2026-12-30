"""Regression pins for the quoted-chain ambiguity fix (round n3, OC-15 finding).

A warm lead's positive reply must not be auto-suppressed because unmarked quoted
text below it contains negative phrases; equally, real opt-out language in the
human's own first block must ALWAYS suppress. Ambiguous cases route to LLM/operator.
"""
import os
os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")

from app.ses import _ambiguous_quoted_chain, strip_quoted_reply, NEGATIVE_REPLY_RE, POSITIVE_REPLY_RE


def _classify_intent(body):
    """Mirror the ingest decision logic at both sites."""
    ft = strip_quoted_reply(body)
    ambiguous = _ambiguous_quoted_chain(ft)
    auto_negative = not ambiguous and bool(NEGATIVE_REPLY_RE.search(ft or ""))
    auto_positive = (not auto_negative) and not ambiguous and bool(POSITIVE_REPLY_RE.search(ft or ""))
    return ambiguous, auto_negative, auto_positive


def test_oc15_repro_positive_first_block_negative_in_unmarked_chain_is_ambiguous():
    amb, neg, pos = _classify_intent(
        "Sounds good, tell me more.\n\nSome previous message text\nnot interested\nstop emailing me")
    assert amb is True
    assert neg is False, "warm lead must not be auto-suppressed by quoted junk"
    assert pos is False, "must not classify positive either — compliance-safe review path"


def test_pure_negative_still_auto_suppresses():
    amb, neg, pos = _classify_intent("not interested, please remove me")
    assert neg is True and amb is False


def test_negative_in_first_block_wins_even_with_positive_trailing():
    amb, neg, pos = _classify_intent("not interested\n\ntell me more about your offer")
    assert neg is True, "compliance-first: first-block opt-out is never overridden"


def test_same_block_positive_and_negative_stays_negative():
    amb, neg, pos = _classify_intent("interested but actually not interested, dont contact")
    assert neg is True


def test_pure_positive_stays_positive():
    amb, neg, pos = _classify_intent("yes interested, tell me more")
    assert pos is True and neg is False


def test_positive_first_block_no_negative_anywhere_not_ambiguous():
    amb, neg, pos = _classify_intent("sounds good\n\nwhat are the rates?")
    assert amb is False and pos is True


def test_indented_nonstandard_quote_marker_chain_is_ambiguous():
    amb, neg, pos = _classify_intent(
        "Sounds good\n\n   On Monday they wrote but not matching pattern\n   not interested")
    assert amb is True and neg is False and pos is False
