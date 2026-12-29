"""Round 24 proof lane: unsubscribe + suppression paths (synthetic fixtures only).

Pins actual behavior for:
- unsubscribe_url token/URL construction
- perform_unsubscribe invalid-token no-op and unsubscribe_events attribution/idempotency
- send_email send-time suppression enforcement (SuppressedRecipient) + blocklist interaction
- recipient_is_suppressed plus-address variant and domain blocklist matching
"""
from __future__ import annotations

import pytest

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness


@pytest.fixture()
def uenv(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    cols = {r[1] for r in db.execute("PRAGMA table_info(sent_messages)").fetchall()}
    base = {
        "dot_number": "D1",
        "recipient": "carrier@smallco.com",
        "subject": "subj",
        "body": "body",
        "tracking_token": "tok-r24",
        "status": "sent",
        "created_at": "2026-01-01 00:00:00",
        "sender_account_id": None,
        "campaign_id": None,
    }
    keys = [k for k in base if k in cols]
    db.execute(
        f"INSERT INTO sent_messages({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
        [base[k] for k in keys],
    )
    db.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at) "
        "VALUES('D1','carrier@smallco.com','followup','body','pending','2020-01-01 00:00:00','2026-01-01 00:00:00','2026-01-01 00:00:00')"
    )
    db.commit()
    yield {"s": s, "db": db}
    db.close()


def test_unsubscribe_url_builds_expected_path_and_preserves_token():
    from app.ses import unsubscribe_url

    url = unsubscribe_url("https://portal.example.test/", "tok-abc_123")
    assert url == "https://portal.example.test/api/unsub/tok-abc_123"
    # no double-slash join
    assert "//api/unsub" not in url.replace("https://", "")


def test_perform_unsubscribe_invalid_token_is_noop_no_rows(uenv):
    s, db = uenv["s"], uenv["db"]
    before_bl = db.execute("SELECT count(*) c FROM blocklist").fetchone()["c"]
    before_ev = db.execute("SELECT count(*) c FROM outreach_events").fetchone()["c"]

    out = s.perform_unsubscribe("no-such-token")
    assert out == ""

    after_bl = db.execute("SELECT count(*) c FROM blocklist").fetchone()["c"]
    after_ev = db.execute("SELECT count(*) c FROM outreach_events").fetchone()["c"]
    # unsubscribe_events table may or may not exist yet; if it exists it must remain empty
    try:
        ue = db.execute("SELECT count(*) c FROM unsubscribe_events").fetchone()["c"]
    except Exception:
        ue = 0
    assert after_bl == before_bl
    assert after_ev == before_ev
    assert ue == 0


def test_perform_unsubscribe_records_unsubscribe_event_once_and_suppresses(uenv):
    s, db = uenv["s"], uenv["db"]
    email = s.perform_unsubscribe("tok-r24", kind="confirmed")
    assert email == "carrier@smallco.com"

    # blocklist suppression + queue cancellation (actual behavior)
    bl = db.execute("SELECT value,kind,reason FROM blocklist WHERE lower(value)=lower('carrier@smallco.com')").fetchone()
    assert bl is not None
    assert bl["kind"] == "email"
    q = db.execute("SELECT status,error FROM send_queue WHERE recipient='carrier@smallco.com'").fetchone()
    assert q["status"] == "cancelled"
    assert q["error"] == "unsubscribed"

    # unsubscribe_events attribution record exists (idempotent unique by sent_message_id)
    db2 = s.connect()
    try:
        rows = db2.execute("SELECT sent_message_id,recipient,dot_number,kind,source FROM unsubscribe_events").fetchall()
        assert len(rows) == 1
        r = dict(rows[0])
        assert r["recipient"] == "carrier@smallco.com"
        assert r["dot_number"] == "D1"
        assert r["kind"] == "confirmed"
        assert r["source"] == "human_link"
        assert r["sent_message_id"] is not None
    finally:
        db2.close()

    # repeat POST/unsubscribe is idempotent (no duplicate unsubscribe_events)
    email2 = s.perform_unsubscribe("tok-r24", kind="confirmed")
    assert email2 == "carrier@smallco.com"
    db3 = s.connect()
    try:
        n = db3.execute("SELECT count(*) c FROM unsubscribe_events").fetchone()["c"]
        n_bl = db3.execute("SELECT count(*) c FROM blocklist WHERE lower(value)=lower('carrier@smallco.com')").fetchone()["c"]
        assert n == 1
        assert n_bl == 1
    finally:
        db3.close()


def test_send_email_enforces_suppression_and_blocklist_reason(env):
    s = env["ses"]
    db = s.connect()
    try:
        s._ensure_schema(db)
        db.execute(
            "INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('blocked@example.com','email','manual block','2026-01-01 00:00:00')"
        )
        db.commit()
    finally:
        db.close()

    class BoomClient:
        def send_email(self, **kw):
            raise AssertionError("provider must not be called for suppressed recipient")

    settings = {
        "sender_email": "sales@example.org",
        "sender_name": "Sales",
        "provider": "ses",
        "postal_address": "123 Main St, Austin TX 78701",
        "public_base_url": "https://portal.example.test",
    }
    with pytest.raises(s.SuppressedRecipient) as exc:
        s.send_email(BoomClient(), settings, "blocked@example.com", "Hi", "Body", enforce_suppression=True)
    assert "blocklist" in str(exc.value).lower()


def test_recipient_is_suppressed_matches_plus_address_and_domain_blocklist(env, monkeypatch):
    s = env["ses"]
    db = s.connect()
    try:
        s._ensure_schema(db)
        db.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('person@example.com','email','unsubscribed','2026-01-01 00:00:00')")
        db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('blocked-domain.test','domain','org opt out','2026-01-01 00:00:00')")
        db.commit()

        # plus-address variant is treated as suppressed by the same email blocklist row
        reason = s.recipient_is_suppressed(db, "person+tag@example.com")
        assert reason != ""
        assert "blocklist" in reason.lower()

        # domain blocklist suppresses any recipient on that domain
        reason2 = s.recipient_is_suppressed(db, "anyone@blocked-domain.test")
        assert reason2 != ""
        assert "blocklist" in reason2.lower()

        # clean address on non-blocked domain is not blocked by blocklist (DNS/verify deterministic)
        monkeypatch.setattr(s, "domain_dead_no_mx", lambda conn, dom: False)
        monkeypatch.setattr(s, "verify_mailbox", lambda conn, email: "ok")
        reason3 = s.recipient_is_suppressed(db, "clean@other-domain.test")
        assert "blocklist" not in (reason3 or "").lower()
        assert reason3 == ""
    finally:
        db.close()
