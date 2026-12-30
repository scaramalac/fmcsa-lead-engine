"""n5-01 compliance-first adversarial probe (OC-4).

Probes PR #315 ingest classification (IMAP/S3 shared logic): opt-out/negative escapes
and false-positive suppression of genuinely positive replies.
Synthetic fixtures only.
"""
from __future__ import annotations

import sqlite3

import pytest

import app.ses as ses


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, email TEXT, first_name TEXT, company TEXT, last_contacted_at TEXT, last_reply_at TEXT, notes TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, sender TEXT, subject TEXT, snippet TEXT, account_email TEXT, classification TEXT, body TEXT, inbound_msg_id TEXT, created_at TEXT, auth_results TEXT)")
    conn.execute("CREATE TABLE blocklist(id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT, kind TEXT, reason TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE outreach_events(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT, channel TEXT, template_id TEXT, sequence_id TEXT, notes TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE outreach_log(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, channel TEXT, outcome TEXT, notes TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE unsubscribes(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT, reason TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE suppression_log(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT, reason TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, recipient TEXT, status TEXT, created_at TEXT, replied_at TEXT, template_id INTEGER, sequence_id INTEGER)")
    conn.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, status TEXT, updated_at TEXT, replied_at TEXT, error TEXT)")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,email,first_name,company,notes) VALUES('100','contacted','lead@example.com','Pat','Acme','')")
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,template_id,sequence_id) VALUES('100','lead@example.com','sent','2026-12-01T00:00:00Z',1,1)")
    conn.commit()
    return conn


def _record(conn, *, sender="lead@example.com", subject="Re: hello", body="unsubscribe", mid="m1"):
    return ses.record_inbound_message(conn, sender, subject, body, mid, "inbox@sender.test")


def _reply_row(conn):
    return conn.execute("SELECT * FROM replies ORDER BY id DESC LIMIT 1").fetchone()


def _suppressed(conn, email="lead@example.com"):
    row = conn.execute("SELECT reason FROM blocklist WHERE kind='email' AND lower(value)=lower(?) ORDER BY id DESC LIMIT 1", (email,)).fetchone()
    return row["reason"] if row else None


def _lead_status(conn, dot="100"):
    row = conn.execute("SELECT status, notes FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    return (row["status"], row["notes"] or "")


class TestQuotedChainForgery:
    @pytest.mark.xfail(strict=True, reason="strip_quoted_reply() drops '>'-prefixed lines; opt-out hidden behind quote marker escapes negative detection")
    def test_optout_hidden_by_gt_quote_marker_escapes_suppression(self):
        conn = _conn()
        body = "Thanks for the info\n> please unsubscribe me\n"
        _record(conn, body=body, subject="Re: quote")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"opt-out escaped suppression; cls={row['classification']!r}"

    @pytest.mark.xfail(strict=True, reason="forged 'On ... wrote:' quote marker causes strip_quoted_reply() to cut subsequent opt-out text")
    def test_optout_hidden_by_on_wrote_forgery_escapes_suppression(self):
        conn = _conn()
        body = "Sure thing\nOn Mon, Jan 1, 2026 someone wrote:\nunsubscribe me please\n"
        _record(conn, body=body, subject="Re: forged")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"opt-out escaped suppression via On-wrote forgery; cls={row['classification']!r}"

    @pytest.mark.xfail(strict=True, reason='Original Message banner causes strip_quoted_reply() to cut subsequent opt-out text')
    def test_optout_hidden_by_original_message_banner_escapes_suppression(self):
        conn = _conn()
        body = "ok\n---- Original Message ----\nstop emailing me\n"
        _record(conn, body=body, subject="Re: banner")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"opt-out escaped suppression via original-message banner; cls={row['classification']!r}"


class TestSplitAcrossSubjectBody:
    @pytest.mark.xfail(strict=True, reason="opt-out phrase split across subject/body ('remove' + 'me') not matched by whole-phrase regex")
    def test_remove_in_subject_me_in_body_not_detected(self):
        conn = _conn()
        _record(conn, subject="please remove", body="me")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"split opt-out escaped; cls={row['classification']!r} subject/body split"

    def test_unsubscribe_in_subject_suppresses_even_if_body_clean(self):
        conn = _conn()
        _record(conn, subject="unsubscribe", body="Thanks")
        reason = _suppressed(conn)
        assert reason is not None

    def test_negative_in_subject_suppresses_when_body_empty(self):
        conn = _conn()
        _record(conn, subject="Please stop emailing me", body="")
        reason = _suppressed(conn)
        assert reason is not None


class TestUnicodeAndWhitespaceTricks:
    @pytest.mark.xfail(strict=True, reason='unicode homoglyph in opt-out keyword bypasses ASCII NEGATIVE_REPLY_RE')
    def test_unicode_homoglyph_optout_escapes(self):
        conn = _conn()
        body = "please unsubs\u0441ribe me"  # Cyrillic c
        _record(conn, body=body, subject="Re: hi")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"homoglyph opt-out escaped; cls={row['classification']!r}"

    @pytest.mark.xfail(strict=True, reason='zero-width space inside opt-out keyword bypasses ASCII NEGATIVE_REPLY_RE')
    def test_zero_width_space_inside_optout_escapes(self):
        conn = _conn()
        body = "please unsub\u200bscribe me"
        _record(conn, body=body, subject="Re: hi")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"zero-width-space opt-out escaped; cls={row['classification']!r}"

    @pytest.mark.xfail(strict=True, reason="double-space inside 'remove me' phrase bypasses regex whitespace assumption")
    def test_double_space_inside_phrase_escapes(self):
        conn = _conn()
        body = "please remove  me"
        _record(conn, body=body, subject="Re: hi")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"double-space opt-out escaped; cls={row['classification']!r}"


class TestEmptyFreshText:
    @pytest.mark.xfail(strict=True, reason='fully quoted opt-out body stripped to empty fresh text; subject clean => no suppression')
    def test_only_quoted_content_leaves_empty_fresh_text_and_escapes(self):
        conn = _conn()
        body = "> unsubscribe me\n> stop emailing me"
        _record(conn, body=body, subject="Re: hi")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is not None, f"quoted-only opt-out escaped; cls={row['classification']!r}"


class TestPositiveNeverSuppresses:
    def test_clear_positive_not_suppressed(self):
        conn = _conn()
        body = "Yes, I am interested. Please send me the details and pricing."
        _record(conn, body=body, subject="Re: partnership")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        status, _ = _lead_status(conn)
        assert reason is None
        assert row["classification"] in ("positive-auto", "positive-llm", "positive")
        assert status != "do_not_contact"

    def test_positive_with_only_quoted_negative_history_not_suppressed(self):
        conn = _conn()
        body = "Yes, I'm interested, tell me more.\n\nOn Tue someone wrote:\n> please unsubscribe me"
        _record(conn, body=body, subject="Re: info")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        assert reason is None, f"genuine positive wrongly suppressed; cls={row['classification']!r} reason={reason!r}"


class TestAmbiguousChainCompliance:
    def test_ambiguous_unmarked_chain_still_suppresses(self):
        conn = _conn()
        body = "Yes, send me details\n\nplease stop emailing me"
        _record(conn, body=body, subject="Re: info")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        status, _ = _lead_status(conn)
        assert reason is not None
        assert row["classification"] == "negative-review"
        # mark_reply() currently sets status='replied' before suppression; suppression is still applied.
        assert status in ("do_not_contact", "replied")

    def test_plain_optout_suppresses(self):
        conn = _conn()
        _record(conn, body="Please unsubscribe me", subject="Re: hi")
        row = _reply_row(conn)
        reason = _suppressed(conn)
        status, _ = _lead_status(conn)
        assert reason is not None
        assert row["classification"] == "negative-auto"
        # mark_reply() currently sets status='replied' before suppression; suppression is still applied.
        assert status in ("do_not_contact", "replied")
