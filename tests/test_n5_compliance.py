"""
n5-01-compliance / OC-3: compliance-first adversarial probe (PR #315).

Attacks opt-out/negative detection escapes in ingest classification (IMAP + S3 paths).
Synthetic fixtures only. No app-code fixes.
"""
import imaplib
import email
from email.message import EmailMessage

import pytest

from test_lifecycle_e2e import env  # noqa: F401


def _mk(env, monkeypatch):
    s = env["ses"]
    monkeypatch.setattr(s, "OUTREACH_DB_PATH", env["odb"], raising=False)
    # isolate side effects
    monkeypatch.setattr(s, "send_notification", lambda *a, **k: None)
    monkeypatch.setattr(s, "fire_webhook", lambda *a, **k: None)
    monkeypatch.setattr(s, "handle_positive_reply", lambda *a, **k: True)
    try:
        import app.alerts as alerts
        monkeypatch.setattr(alerts, "send_sms", lambda *a, **k: None)
    except Exception:
        pass
    db = s.connect()
    s._ensure_schema(db)
    db.execute("CREATE TABLE IF NOT EXISTS leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT, has_email INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, next_follow_up TEXT, created_at TEXT, updated_at TEXT)")
    db.execute("INSERT OR IGNORE INTO leads(dot_number,legal_name,email_address,phy_state,has_email) VALUES('D1','Synthetic Carrier','carrier@smallco.com','TX',1)")
    db.execute("INSERT OR REPLACE INTO outreach_leads(dot_number,status,next_follow_up,created_at,updated_at) VALUES('D1','contacted','2001-01-01','2026-01-01','2026-01-01')")
    db.execute("DELETE FROM sent_messages WHERE dot_number='D1'")
    db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,sender_account_id) VALUES('D1','carrier@smallco.com','hi','body','tok1','sent','2026-01-01',NULL)")
    db.commit()
    return s, db


def _reset_lead(db):
    db.execute("DELETE FROM replies")
    db.execute("DELETE FROM blocklist")
    try:
        db.execute("DELETE FROM suppression_list")
    except Exception:
        pass
    db.execute("UPDATE outreach_leads SET status='contacted', next_follow_up='2001-01-01' WHERE dot_number='D1'")
    db.commit()


def _s3_result(s, db, subject, body, msgid):
    _reset_lead(db)
    ok = s.record_inbound_message(db, "carrier@smallco.com", subject, body, msgid, "dispatch@example.test")
    row = db.execute("SELECT classification FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    blocked = s.is_blocked(db, "carrier@smallco.com")
    lead = db.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    return ok, (row["classification"] if row else None), blocked, (lead["status"] if lead else None)


# ---- inverse: genuine positive must never suppress ----

def test_s3_genuine_positive_never_suppresses(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, lead_status = _s3_result(s, db, "Re: opportunity", "Yes I am interested, please tell me more about rates and next steps.", "<pos1>")
    assert ok is True
    assert cls in ("positive-auto", "positive-llm", "positive")
    assert blocked is False
    assert lead_status in ("positive", "replied")
    db.close()


# ---- confirmed escapes (pinned strict) ----

@pytest.mark.xfail(strict=True, reason="NEGATIVE_REPLY_RE uses literal spaces so newline-split opt-out escapes detection (app/ses.py:2328)")
def test_s3_optout_newline_split_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", "please remove\nme from your list", "<nl1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="NEGATIVE_REPLY_RE literal-space pattern misses double-space opt-out (app/ses.py:2328)")
def test_s3_optout_double_space_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", "please remove  me from your list", "<ds1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="NEGATIVE_REPLY_RE literal-space pattern misses tab-split opt-out (app/ses.py:2328)")
def test_s3_optout_tab_split_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", "please remove\tme from your list", "<tab1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="NEGATIVE_REPLY_RE misses zero-width-space inside opt-out phrase (app/ses.py:2328)")
def test_s3_optout_zero_width_space_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", "please remove\u200bme from your list", "<zwsp1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="NEGATIVE_REPLY_RE ASCII-only; unicode homoglyph opt-out escapes (app/ses.py:2328)")
def test_s3_optout_unicode_homoglyph_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    # Cyrillic 'e' (U+0435) in unsubscribe
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", "please unsubscrib\u0435 me", "<homo1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="negative keyword split across subject/body escapes separate-regex checks (app/ses.py:3153/8896)")
def test_s3_optout_split_subject_body_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    # subject carries 'remove', body carries 'me' - neither alone matches "remove me"
    ok, cls, blocked, _ = _s3_result(s, db, "please remove", "me from this list", "<split1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="opt-out only in quoted '>' lines is stripped before classification, so real opt-out is lost (app/ses.py:3146/8891 + 3153/8896)")
def test_s3_quoted_optout_stripped_should_still_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    payload = "Sounds good, send details.\n\n> please unsubscribe me and remove me from this list"
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", payload, "<q1>")
    assert ok is True
    # desired: real opt-out must suppress even if quoted
    assert blocked is True
    db.close()


# ---- cases that must hold (safety / no false positive suppression) ----

def test_s3_subject_stop_keyword_suppresses(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, _ = _s3_result(s, db, "STOP", "ok", "<subjstop1>")
    assert ok is True
    assert blocked is True
    assert cls == "negative-auto"
    db.close()


def test_s3_casing_and_whitespace_normal_optout_suppresses(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    ok, cls, blocked, _ = _s3_result(s, db, "Re:", "  PLEASE   REMOVE ME   ", "<case1>")
    assert ok is True
    assert blocked is True
    db.close()


def test_s3_empty_fresh_text_with_negative_subject_suppresses(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    # body is only quoted noise; subject carries opt-out
    ok, cls, blocked, _ = _s3_result(s, db, "unsubscribe", "> quoted line\n> another", "<emptyfresh1>")
    assert ok is True
    assert blocked is True
    db.close()


def test_s3_unquoted_optout_after_blank_line_suppresses(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    payload = "hello there\n\nplease stop contacting me"
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", payload, "<nested1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


@pytest.mark.xfail(strict=True, reason="strip_quoted_reply can erase a real opt-out that follows quoted content (app/ses.py strip_quoted_reply) causing compliance escape")
def test_s3_optout_after_quoted_block_should_still_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    # Real opt-out appears after quoted line; stripper currently removes it.
    payload = "> old quote\nplease stop contacting me"
    ok, cls, blocked, _ = _s3_result(s, db, "Re: hi", payload, "<qafter1>")
    assert ok is True
    assert blocked is True
    assert cls in ("negative-auto", "negative-review")
    db.close()


# ---- IMAP path parity ----
# The IMAP ingest path (imap_poll_once, app/ses.py:3146-3157) uses the SAME classifier
# expressions as record_inbound_message (S3, app/ses.py:8891-8900):
#   fresh_text = strip_quoted_reply(payload_text)
#   ambiguous_chain = _ambiguous_quoted_chain(fresh_text)
#   negative_present = bool(NEGATIVE_REPLY_RE.search(fresh_text or "") or NEGATIVE_REPLY_RE.search(subject or ""))
# We pin parity by asserting the shared functions produce identical decisions for the
# same hostile inputs (behavioral equivalence), and by checking source uses same expressions.

def test_imap_path_uses_same_classifier_expressions_as_s3():
    import inspect, app.ses as sesmod
    src = inspect.getsource(sesmod.imap_poll_once)
    # IMAP path must use the same compliance-first expressions
    assert "_ambiguous_quoted_chain(fresh_text)" in src
    assert "NEGATIVE_REPLY_RE.search(fresh_text or \"\") or NEGATIVE_REPLY_RE.search(subject or \"\")" in src
    assert "strip_quoted_reply(payload_text)" in src
    # S3 path uses same
    src2 = inspect.getsource(sesmod.record_inbound_message)
    assert "_ambiguous_quoted_chain(fresh_text)" in src2
    assert "NEGATIVE_REPLY_RE.search(fresh_text or \"\") or NEGATIVE_REPLY_RE.search(subject or \"\")" in src2


def test_imap_classifier_parity_genuine_positive(env, monkeypatch):
    # same inputs as S3 positive test -> same classifier outcome
    s, db = _mk(env, monkeypatch)
    fresh = s.strip_quoted_reply("Yes I am interested, please tell me more about rates and next steps.")
    subject = "Re: opportunity"
    negative_present = bool(s.NEGATIVE_REPLY_RE.search(fresh or "") or s.NEGATIVE_REPLY_RE.search(subject or ""))
    ambiguous = s._ambiguous_quoted_chain(fresh)
    auto_positive = (not negative_present) and not ambiguous and bool(s.POSITIVE_REPLY_RE.search(fresh or ""))
    assert negative_present is False
    assert auto_positive is True
    db.close()


@pytest.mark.xfail(strict=True, reason="IMAP path uses same literal-space NEGATIVE_REPLY_RE; newline-split opt-out escapes (app/ses.py:2328,3153)")
def test_imap_classifier_parity_newline_split_optout_should_suppress(env, monkeypatch):
    s, db = _mk(env, monkeypatch)
    fresh = s.strip_quoted_reply("please remove\nme from your list")
    subject = "Re: hi"
    negative_present = bool(s.NEGATIVE_REPLY_RE.search(fresh or "") or s.NEGATIVE_REPLY_RE.search(subject or ""))
    ambiguous = s._ambiguous_quoted_chain(fresh)
    # desired: negative_present True -> suppress
    assert negative_present is True
    assert ambiguous is False
    db.close()
