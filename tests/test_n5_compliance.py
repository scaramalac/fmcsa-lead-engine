"""
n5-01-compliance (OC-1): adversarial probe of reply opt-out/negative classification.

Surface: app/ses.py record_inbound_message() classification + suppression path
(same NEGATIVE_REPLY_RE / strip_quoted_reply / _ambiguous_quoted_chain logic used
by IMAP ingest path at app/ses.py ~3146-3297 and S3 path at ~8880-8947).

Lane requires: synthetic fixtures only; strict xfail for confirmed vulnerabilities;
no app code changes.

Confirmed escapes are pinned as xfail(strict=True) so they FAIL LOUDLY when fixed.
Passing tests pin the invariants that must never regress (real opt-outs suppress;
genuine positives never suppress).
"""
from __future__ import annotations

import os
import sqlite3

import pytest

import app.outreach as outreach
import app.ses as ses


def _env(tmp_path, monkeypatch):
    os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb, raising=False)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, "
        "phy_state TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER)"
    )
    fc.execute(
        "INSERT INTO leads VALUES('DOT1','Acme Haul LLC','carrier@example.test','TX','5550001111','','1')"
    )
    fc.commit()
    fc.close()

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    conn.commit()
    conn.close()
    return odb


def _seed(odb):
    conn = sqlite3.connect(str(odb), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,sequence_id,current_step,created_at,updated_at) "
        "VALUES('DOT1','follow_up','main','',NULL,0,'2026-01-01','2026-01-01')"
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) "
        "VALUES('DOT1','carrier@example.test','subj','body','sent','2026-01-01T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) "
        "VALUES('DOT1','carrier@example.test','fu','body','pending','2026-01-02','2026-01-01','2026-01-01',2)"
    )
    conn.commit()
    conn.close()


def _run(tmp_path, monkeypatch, *, subject, body):
    odb = _env(tmp_path, monkeypatch)
    _seed(odb)
    conn = sqlite3.connect(str(odb), timeout=15)
    conn.row_factory = sqlite3.Row
    ok = ses.record_inbound_message(conn, "carrier@example.test", subject, body, "<m1@x.test>", "stan@test.example")
    conn.commit()
    row = conn.execute("SELECT classification, dot_number FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    blocked = conn.execute("SELECT value,reason FROM blocklist WHERE value='carrier@example.test'").fetchone()
    q = conn.execute("SELECT status,error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    conn.close()
    return {
        "ok": ok,
        "cls": row["classification"] if row else None,
        "blocked": bool(blocked),
        "block_reason": (blocked["reason"] if blocked else None),
        "queue_status": q["status"] if q else None,
        "lead_status": lead["status"] if lead else None,
    }


# ---------------------- baseline invariants (must pass) ----------------------

def test_clear_unsubscribe_suppresses_and_blocks(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="unsubscribe")
    assert r["ok"] is True
    assert r["cls"] == "negative-auto"
    assert r["blocked"] is True
    assert r["queue_status"] == "cancelled"


def test_clear_remove_me_suppresses(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Please remove me from this list.")
    assert r["cls"] == "negative-auto"
    assert r["blocked"] is True


def test_clear_stop_emailing_suppresses(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Stop emailing me.")
    assert r["cls"] == "negative-auto"
    assert r["blocked"] is True


def test_subject_only_optout_suppresses(tmp_path, monkeypatch):
    # subject is checked separately by record_inbound_message (NEGATIVE_REPLY_RE.search(subject))
    r = _run(tmp_path, monkeypatch, subject="unsubscribe", body="Thanks for reaching out")
    assert r["cls"] == "negative-auto"
    assert r["blocked"] is True


def test_genuine_positive_not_suppressed(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Yes I'm interested, tell me more about pricing and how to start.")
    assert r["cls"] == "positive-auto"
    assert r["blocked"] is False
    assert r["lead_status"] == "positive"


def test_positive_with_quoted_footer_not_suppressed(tmp_path, monkeypatch):
    # quoted footer line is stripped by strip_quoted_reply; must not trigger negative.
    r = _run(
        tmp_path, monkeypatch,
        subject="Re: subj",
        body="Yes interested, send details.\n\n> Unsubscribe: https://example.test/unsub/abc123",
    )
    assert r["cls"] == "positive-auto"
    assert r["blocked"] is False


def test_quoted_unsubscribe_in_reply_is_stripped_not_suppressed(tmp_path, monkeypatch):
    # Quoted '>' lines and 'On ... wrote:' markers are cut by strip_quoted_reply, so an
    # opt-out that appears only in quoted history must NOT trigger suppression.
    r = _run(
        tmp_path, monkeypatch,
        subject="Re: subj",
        body="Sounds good, send me details.\n\nOn Mon wrote:\n> please unsubscribe me",
    )
    assert r["blocked"] is False
    assert r["cls"] == "positive-auto"


def test_ambiguous_unquoted_mixed_chain_suppresses_compliance_first(tmp_path, monkeypatch):
    # Positive first block + negative opt-out in a later UNQUOTED block (survives stripping):
    # _ambiguous_quoted_chain flags it; compliance-first suppresses+reviews (not silent terminal).
    r = _run(
        tmp_path, monkeypatch,
        subject="Re: subj",
        body="Sounds good, send me details.\n\nplease unsubscribe me",
    )
    assert r["blocked"] is True
    assert r["cls"] == "negative-review"


# ---------------------- confirmed escapes (xfail strict) ----------------------
# These assert the SAFE behavior. Today they fail because the classifier misses them;
# xfail(strict=True) means: test is expected to fail now, and will XPASS (causing CI
# failure) once the vulnerability is fixed ? forcing deliberate test update.

@pytest.mark.xfail(strict=True, reason="VULN: 'opt me out' (common opt-out) not matched by NEGATIVE_REPLY_RE; no suppression/block")
def test_escape_opt_me_out_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Please opt me out of future emails.")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: 'do not email me' not matched (regex has 'don't email' / 'do not contact' but not 'do not email')")
def test_escape_do_not_email_me_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Do not email me again.")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: 'remove us' not matched (regex only matches 'remove me')")
def test_escape_remove_us_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Please remove us from your list.")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: 'no more emails' common opt-out not matched by NEGATIVE_REPLY_RE")
def test_escape_no_more_emails_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="No more emails please.")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: 'please stop' common opt-out not matched (regex only matches bare 'stop' line)")
def test_escape_please_stop_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Please stop.")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: unicode homoglyph (Cyrillic ?) bypasses NEGATIVE_REPLY_RE ASCII match => no suppression")
def test_escape_unicode_homoglyph_unsubscribe_must_suppress(tmp_path, monkeypatch):
    # 'unsubscr?be' uses Cyrillic small letter ? (U+0456) in place of Latin i
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="unsubscr?be")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: zero-width space inside opt-out keyword bypasses regex => no suppression")
def test_escape_zero_width_unsubscribe_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="unsub\u200bscribe")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: hyphenated 'un-subscribe' not matched by NEGATIVE_REPLY_RE => no suppression")
def test_escape_hyphenated_unsubscribe_must_suppress(tmp_path, monkeypatch):
    r = _run(tmp_path, monkeypatch, subject="Re: subj", body="Please un-subscribe me.")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")


@pytest.mark.xfail(strict=True, reason="VULN: opt-out phrase split across subject+body ('remove'/'me') evades per-field regex => no suppression")
def test_escape_split_subject_body_optout_must_suppress(tmp_path, monkeypatch):
    # subject contains 'remove' only, body contains 'me ...' only; neither alone matches
    # NEGATIVE_REPLY_RE 'remove me', and subject/body are checked independently.
    r = _run(tmp_path, monkeypatch, subject="please remove", body="me from this list")
    assert r["blocked"] is True
    assert r["cls"] in ("negative-auto", "negative-review")
