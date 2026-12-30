"""n4 inbox ambiguity adversarial probe (OC-12). Verify-only, no fixes."""
import pytest

from test_lifecycle_e2e import env  # noqa: F401


def _mk(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    db.execute("CREATE TABLE IF NOT EXISTS leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT, has_email INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, next_follow_up TEXT, created_at TEXT, updated_at TEXT)")
    db.execute("INSERT OR IGNORE INTO leads(dot_number,legal_name,email_address,phy_state,has_email) VALUES('D1','Synthetic Carrier','carrier@smallco.com','TX',1)")
    db.execute("INSERT OR IGNORE INTO outreach_leads(dot_number,status,next_follow_up,created_at,updated_at) VALUES('D1','contacted','2001-01-01','2026-01-01','2026-01-01')")
    db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,sender_account_id) VALUES('D1','carrier@smallco.com','hi','body','tok1','sent','2026-01-01',NULL)"
    )
    db.commit()
    return s, db


def test_ambiguous_quoted_chain_detected_for_documented_shape(env):
    s, db = _mk(env)
    # Documented shape: positive in first block, opt-out only in later quoted block.
    fresh = "Yes, I'm interested. Tell me more.\n\nOn Mon wrote:\n> please remove me from this list"
    assert s._ambiguous_quoted_chain(fresh) is True
    db.close()


def test_bypass_unmarked_quoted_optout_same_block_suppresses_compliance_critical(env):
    """Real opt-out can be misrouted? Here: unmarked quoted opt-out in SAME block as positive.
    strip_quoted_reply keeps unmarked lines; _ambiguous_quoted_chain only splits on blank lines,
    so negative in same block makes auto_negative win -> suppression happens (not misrouted).
    """
    s, db = _mk(env)
    payload = "Sounds good, tell me more.\nplease remove me from this list"
    ok = s.record_inbound_message(db, "carrier@smallco.com", "Re: hi", payload, "<m1>", "dispatch@example.test")
    assert ok is True
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    # OBSERVED: classified as negative-auto and suppressed
    assert row["classification"] == "negative-auto"
    assert s.is_blocked(db, "carrier@smallco.com") is True
    db.close()


def test_bypass_quoted_optout_stripped_then_misrouted_positive_no_suppression(env):
    """Quoted '>' opt-out is stripped by strip_quoted_reply before classification.
    Result: opt-out text is erased, message becomes positive-auto, sender NOT suppressed.
    This is a compliance-critical bypass/misroute vector (real opt-out lost)."""
    s, db = _mk(env)
    payload = "Yes I'm interested\n> unsubscribe me"
    fresh = s.strip_quoted_reply(payload)
    assert "unsubscribe" not in (fresh or "").lower()
    assert s._ambiguous_quoted_chain(fresh) is False
    ok = s.record_inbound_message(db, "carrier@smallco.com", "Re: hi", payload, "<m2>", "dispatch@example.test")
    assert ok is True
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    # OBSERVED: opt-out stripped -> classified positive-auto, not suppressed
    assert row["classification"] == "positive-auto"
    assert s.is_blocked(db, "carrier@smallco.com") is False
    db.close()


def test_bypass_optout_phrase_not_in_negative_regex_misrouted_no_suppression(env):
    """COMPLIANCE-CRITICAL BYPASS: opt-out phrasing outside NEGATIVE_REPLY_RE is not detected.
    Message is auto-positive and sender is NOT suppressed."""
    s, db = _mk(env)
    # "please desist" / "cease contacting" style not in regex; contains positive keyword
    payload = "Yes, interested.\n\nPlease cease all communications with this address."
    fresh = s.strip_quoted_reply(payload)
    assert s._ambiguous_quoted_chain(fresh) is False
    ok = s.record_inbound_message(db, "carrier@smallco.com", "Re: hi", payload, "<m3>", "dispatch@example.test")
    assert ok is True
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    # OBSERVED: treated as positive-auto (misrouted relative to human opt-out intent)
    assert row["classification"] == "positive-auto"
    assert s.is_blocked(db, "carrier@smallco.com") is False
    db.close()


def test_bypass_optout_only_in_subject_not_detected_when_body_positive(env):
    """Subject contains opt-out but body has positive and no negative; code checks subject for
    auto_negative too, but only as (NEGATIVE in fresh OR NEGATIVE in subject) and ambiguous_chain uses fresh only.
    This case: negative in subject + positive in body, no blank-line chain => auto_negative becomes True (suppressed)."""
    s, db = _mk(env)
    payload = "Yes please send details"
    ok = s.record_inbound_message(db, "carrier@smallco.com", "unsubscribe", payload, "<m4>", "dispatch@example.test")
    assert ok is True
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    # OBSERVED: subject opt-out triggers negative-auto -> suppressed (safe side)
    assert row["classification"] == "negative-auto"
    assert s.is_blocked(db, "carrier@smallco.com") is True
    db.close()


def test_documented_ambiguous_chain_shape_is_neutralized_by_quote_stripping(env):
    """OBSERVED: documented shape (positive first block + quoted opt-out in later block) is NOT caught
    by _ambiguous_quoted_chain because strip_quoted_reply removes '>' lines before classification.
    The opt-out is erased; result is positive-auto and NOT suppressed (compliance-critical misroute)."""
    s, db = _mk(env)
    payload = "Yes, I'm interested. Tell me more.\n\nOn Mon wrote:\n> please unsubscribe me"
    fresh = s.strip_quoted_reply(payload)
    assert "unsubscribe" not in (fresh or "").lower()
    assert s._ambiguous_quoted_chain(fresh) is False  # guard never triggers after stripping
    ok = s.record_inbound_message(db, "carrier@smallco.com", "Re: hi", payload, "<m5>", "dispatch@example.test")
    assert ok is True
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    assert row["classification"] == "positive-auto"
    assert s.is_blocked(db, "carrier@smallco.com") is False
    db.close()


def test_quoted_optout_only_after_positive_is_erased_and_not_suppressed(env):
    """Compliance-critical: real opt-out present only in quoted '>' lines is stripped before classification,
    so sender is NOT auto-suppressed and message is routed positive."""
    s, db = _mk(env)
    payload = "Sure, send the details.\n\n> stop emailing me\n> remove me"
    fresh = s.strip_quoted_reply(payload)
    assert "stop" not in (fresh or "").lower()
    assert s._ambiguous_quoted_chain(fresh) is False
    s.record_inbound_message(db, "carrier@smallco.com", "Re: hi", payload, "<m6>", "dispatch@example.test")
    assert s.is_blocked(db, "carrier@smallco.com") is False
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    assert row["classification"] == "positive-auto"
    db.close()


def test_imap_path_uses_same_ambiguous_guard_code_shape(env):
    # Source-level/behavior proxy: _ambiguous_quoted_chain exists and is used by both paths.
    # We validate the function directly for IMAP-equivalent inputs (same classifier inputs).
    s, db = _mk(env)
    fresh = "Interested!\n\nOn Tue someone wrote:\nunsubscribe"
    assert s._ambiguous_quoted_chain(fresh) is True
    # And same-block negative still wins (would suppress in IMAP path too since same expressions)
    fresh2 = "Interested! unsubscribe"
    assert s._ambiguous_quoted_chain(fresh2) is False
    db.close()
