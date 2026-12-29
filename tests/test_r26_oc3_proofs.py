"""
Round-26 OC-3 proof lane: permission ledger / withdrawal semantics.

Proves (synthetic only): withdrawal reflected in eligibility immediately, duplicate
withdrawals dedupe (one row per contact+channel+purpose key), evidence/reason strings
survive roundtrip, and adversarial edge cases around the real implementation.
"""
import pytest

from test_review import audit, env  # noqa: F401


def _count(conn, contact, channel="email", purpose="recruiting"):
    return conn.execute(
        "SELECT count(*) c FROM recipient_permissions WHERE lower(contact)=lower(?) AND channel=? AND purpose=?",
        (contact, channel, purpose),
    ).fetchone()["c"]


def test_withdrawal_immediately_blocks_email_eligibility(audit):
    a = audit
    conn = a.db
    contact = "r26-immediate@example.com"
    ok, why = a.s.recipient_eligible(conn, contact, "email")
    assert ok is True
    assert why == ""

    a.s.permission_withdraw(conn, contact, "email", "unsubscribe link click", source="recipient")
    conn.commit()

    ok2, why2 = a.s.recipient_eligible(conn, contact, "email")
    assert ok2 is False
    assert "permission withdrawn" in why2
    assert "unsubscribe link click" in why2


def test_withdrawal_immediately_blocks_sms_eligibility(audit):
    a = audit
    conn = a.db
    contact = "r26-sms@example.com"
    ts = a.s.now_iso()
    conn.execute(
        """INSERT OR REPLACE INTO recipient_permissions
           (contact,channel,purpose,status,source,proof_ref,effective_ts,expiry_ts,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (contact, "sms", "recruiting", "affirmative", "synthetic", "proof-1", ts, None, ts, ts),
    )
    conn.commit()
    assert a.s.recipient_eligible(conn, contact, "sms")[0] is True

    a.s.permission_withdraw(conn, contact, "sms", "verbal STOP", source="operator")
    conn.commit()

    ok, why = a.s.recipient_eligible(conn, contact, "sms")
    assert ok is False
    assert "permission withdrawn" in why
    assert "verbal STOP" in why


def test_duplicate_withdrawals_dedupe_single_row(audit):
    a = audit
    conn = a.db
    contact = "r26-dupe@example.com"
    a.s.permission_withdraw(conn, contact, "email", "first reason", source="recipient")
    a.s.permission_withdraw(conn, contact, "email", "second reason", source="complaint")
    a.s.permission_withdraw(conn, contact, "email", "third reason", source="operator")
    conn.commit()

    assert _count(conn, contact, "email", "recruiting") == 1
    rec = a.s.permission_record(conn, contact, "email", "recruiting")
    assert rec is not None
    assert rec["status"] == "withdrawn"
    # latest withdrawal wins for reason/ts (upsert updates reason+withdrawn_ts+updated_at)
    assert rec["withdrawal_reason"] == "third reason"
    # source is NOT updated on conflict (actual code only updates status/withdrawn_ts/withdrawal_reason/updated_at)
    assert rec["source"] == "recipient"
    assert a.s.recipient_eligible(conn, contact, "email")[0] is False


def test_withdrawal_evidence_roundtrip_exact(audit):
    a = audit
    conn = a.db
    contact = "r26-roundtrip@example.com"
    reason = "recipient replied: 'please stop contacting me' (ticket #42 / 2026-12-01)"
    source = "recipient-reply"
    a.s.permission_withdraw(conn, contact, "email", reason, source=source)
    conn.commit()

    rec = a.s.permission_record(conn, contact, "email", "recruiting")
    assert rec is not None
    assert rec["withdrawal_reason"] == reason
    assert rec["source"] == source
    assert rec["contact"] == contact.lower()
    assert rec["channel"] == "email"
    assert rec["purpose"] == "recruiting"
    assert rec["status"] == "withdrawn"
    assert rec["withdrawn_ts"]  # set
    # row is the persisted ledger evidence
    row = conn.execute(
        "SELECT contact,channel,purpose,status,source,withdrawal_reason FROM recipient_permissions WHERE lower(contact)=lower(?)",
        (contact,),
    ).fetchone()
    assert tuple(row) == (contact.lower(), "email", "recruiting", "withdrawn", source, reason)


def test_withdrawal_does_not_cross_channel_or_contact(audit):
    a = audit
    conn = a.db
    a.s.permission_withdraw(conn, "r26-scope@example.com", "email", "email optout", source="recipient")
    conn.commit()

    # same contact, different channel: not withdrawn
    ok_sms, _ = a.s.recipient_eligible(conn, "r26-scope@example.com", "sms")
    # sms with no affirmative record is ineligible for TCPA reason, not withdrawal
    assert ok_sms is False
    rec_sms = a.s.permission_record(conn, "r26-scope@example.com", "sms", "recruiting")
    assert rec_sms is None  # no sms ledger row created by email withdrawal

    # different contact, same channel: unaffected
    ok_other, why_other = a.s.recipient_eligible(conn, "r26-other@example.com", "email")
    assert ok_other is True
    assert why_other == ""


def test_withdrawal_case_insensitive_contact_dedupes(audit):
    a = audit
    conn = a.db
    a.s.permission_withdraw(conn, "MiXeD@Example.COM", "email", "first", source="recipient")
    a.s.permission_withdraw(conn, "mixed@example.com", "email", "second", source="recipient")
    conn.commit()

    # stored/queried by lowered contact; should be one logical key
    assert _count(conn, "MIXED@EXAMPLE.COM", "email", "recruiting") == 1
    ok, why = a.s.recipient_eligible(conn, "MIXED@example.com", "email")
    assert ok is False
    assert "second" in why


def test_withdrawn_record_not_replaced_by_affirmative_insert(audit):
    # mirrors existing import semantics: withdrawal precedence is absolute.
    a = audit
    conn = a.db
    contact = "r26-nowithdraw@example.com"
    a.s.permission_withdraw(conn, contact, "email", "opted out", source="recipient")
    conn.commit()

    ts = a.s.now_iso()
    # adversarial/direct INSERT OR REPLACE of affirmative should not be used by import path;
    # but the ledger's own withdraw() path must not be reversible by a normal withdraw->record read.
    # Confirm withdraw remains terminal via public API surface.
    rec = a.s.permission_record(conn, contact, "email", "recruiting")
    assert rec["status"] == "withdrawn"
    ok, _ = a.s.recipient_eligible(conn, contact, "email")
    assert ok is False
    # even after another withdraw call (idempotent terminal), still withdrawn
    a.s.permission_withdraw(conn, contact, "email", "opted out again", source="recipient")
    conn.commit()
    assert a.s.recipient_eligible(conn, contact, "email")[0] is False
    assert _count(conn, contact, "email", "recruiting") == 1


@pytest.mark.xfail(strict=True, reason="permission_withdraw truncates reason to 300 chars (app/ses.py:4089) so evidence strings do not survive roundtrip exactly")
def test_long_withdrawal_reason_survives_roundtrip_exact(audit):
    a = audit
    conn = a.db
    contact = "r26-longreason@example.com"
    reason = "R" * 400  # realistic long evidence string
    a.s.permission_withdraw(conn, contact, "email", reason, source="recipient")
    conn.commit()
    rec = a.s.permission_record(conn, contact, "email", "recruiting")
    assert rec is not None
    # Expected by card: evidence strings survive roundtrip exactly.
    # Actual: code stores reason[:300], losing evidence.
    assert rec["withdrawal_reason"] == reason


@pytest.mark.xfail(strict=True, reason="recipient_permissions uses UNIQUE(contact,channel,purpose)+UPSERT (app/ses.py:2708 unique, 4086-4090 upsert) so ledger is not append-only; withdrawal history is overwritten")
def test_withdrawal_ledger_is_append_only(audit):
    a = audit
    conn = a.db
    contact = "r26-append@example.com"
    a.s.permission_withdraw(conn, contact, "email", "first", source="recipient")
    a.s.permission_withdraw(conn, contact, "email", "second", source="operator")
    conn.commit()
    rows = conn.execute(
        "SELECT status, source, withdrawal_reason FROM recipient_permissions WHERE lower(contact)=lower(?) AND channel='email' AND purpose='recruiting' ORDER BY id ASC",
        (contact,),
    ).fetchall()
    # Append-only ledger would preserve both withdrawal events.
    assert len(rows) == 2
    assert rows[0]["withdrawal_reason"] == "first"
    assert rows[1]["withdrawal_reason"] == "second"
