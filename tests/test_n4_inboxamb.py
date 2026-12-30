"""n4-02 inbox ambiguity adversarial probe (OC-5).

Attacks PR #311 ambiguous-quoted-chain fix: _ambiguous_quoted_chain() and
both ingest-path classification decisions in app/ses.py.
"""
from __future__ import annotations

from app.ses import NEGATIVE_REPLY_RE, POSITIVE_REPLY_RE, _ambiguous_quoted_chain, strip_quoted_reply


def _imap_decision(fresh_text: str, subject: str = ""):
    ambiguous_chain = _ambiguous_quoted_chain(fresh_text)
    auto_negative = not ambiguous_chain and bool(
        NEGATIVE_REPLY_RE.search(fresh_text or "") or NEGATIVE_REPLY_RE.search(subject or "")
    )
    auto_positive = (not auto_negative) and not ambiguous_chain and bool(POSITIVE_REPLY_RE.search(fresh_text or ""))
    return {"ambiguous_chain": ambiguous_chain, "auto_negative": auto_negative, "auto_positive": auto_positive}


def _s3_decision(fresh_text: str, subject: str = ""):
    # record_inbound_message uses same gate (before auth_failed override)
    ambiguous_chain = _ambiguous_quoted_chain(fresh_text)
    auto_negative = not ambiguous_chain and bool(
        NEGATIVE_REPLY_RE.search(fresh_text or "") or NEGATIVE_REPLY_RE.search(subject or "")
    )
    auto_positive = (not auto_negative) and not ambiguous_chain and bool(POSITIVE_REPLY_RE.search(fresh_text or ""))
    return {"ambiguous_chain": ambiguous_chain, "auto_negative": auto_negative, "auto_positive": auto_positive}


def test_intended_quoted_chain_routes_to_review_not_suppress():
    # OC-15 pattern: positive in first block, unmarked quoted unsubscribe in later block.
    fresh = "Yes, I'm interested. Tell me more.\n\nOn Mon someone wrote:\nplease unsubscribe me"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is True
    assert d["auto_negative"] is False
    assert d["auto_positive"] is False
    assert _s3_decision(fresh) == d


def test_real_opt_out_in_later_paragraph_misrouted_to_review_compliance_critical():
    # Real opt-out after a positive first paragraph: function marks ambiguous =>
    # no auto_negative, no suppression, no queue cancel.
    fresh = "Sounds good\n\nPlease unsubscribe me"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is True
    assert d["auto_negative"] is False  # compliance miss: real opt-out not suppressed
    assert d["auto_positive"] is False
    assert _s3_decision(fresh) == d


def test_real_opt_out_first_block_still_suppresses():
    fresh = "Please unsubscribe me\n\nSounds good"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is False
    assert d["auto_negative"] is True
    assert d["auto_positive"] is False


def test_mixed_positive_and_negative_same_block_suppresses():
    fresh = "Sounds good but please unsubscribe me"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is False
    assert d["auto_negative"] is True
    assert d["auto_positive"] is False


def test_opt_out_only_later_block_no_positive_still_suppresses():
    # No positive in first block => not ambiguous; negative search over whole text catches it.
    fresh = "Thanks for reaching out.\n\nPlease unsubscribe me"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is False
    assert d["auto_negative"] is True


def test_strip_quoted_reply_removes_gt_quoted_unsubscribe_but_not_unmarked():
    raw = "Interested\n\n> unsubscribe me"
    stripped = strip_quoted_reply(raw)
    assert "unsubscribe" not in stripped.lower()
    # unmarked quoted text survives stripping (the OC-15 leak precondition)
    raw2 = "Interested\n\nunsubscribe me from your list"
    stripped2 = strip_quoted_reply(raw2)
    assert "unsubscribe" in stripped2.lower()


def test_three_block_real_opt_out_misrouted():
    fresh = "Call me\n\nMore details here\n\nstop emailing me"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is True
    assert d["auto_negative"] is False  # missed real opt-out


def test_positive_only_clean():
    fresh = "Yes, please send me details"
    d = _imap_decision(fresh)
    assert d["ambiguous_chain"] is False
    assert d["auto_negative"] is False
    assert d["auto_positive"] is True
