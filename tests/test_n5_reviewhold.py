"""N5-02 (OC-6): negative-review hold must block all send paths.

Behavioral, synthetic fixtures only. Confirms leaks are pinned with xfail(strict=True).
"""
from __future__ import annotations

import sqlite3
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import Request
from test_lifecycle_e2e import env  # reuse the repository's temporary DB fixture


def _req():
    return Request({"type": "http", "method": "POST", "path": "/", "scheme": "https",
                   "headers": [(b"host", b"example.org")], "server": ("example.org", 443),
                   "query_string": b""})


def _grant(db, contact: str) -> None:
    from app.ses import now_iso
    ts = now_iso()
    db.execute(
        """INSERT OR REPLACE INTO recipient_permissions
        (contact, channel, purpose, status, source, proof_ref, effective_ts, created_at, updated_at)
        VALUES (?, ?, 'recruiting', 'affirmative', 'synthetic-test', 'offline-fixture', ?, ?, ?)""",
        (contact.lower(), "email", ts, ts, ts),
    )
    db.commit()


def _mk_lead(db, reg, dot="A1", email="a1@example.com", status="queued", seq_id=1):
    reg.execute("DELETE FROM leads WHERE dot_number=?", (dot,))
    reg.execute(
        """INSERT INTO leads(dot_number, legal_name, email_address, phy_state, power_units, has_email, authority_status)
           VALUES(?,?,?,?,?,?,?)""",
        (dot, f"Lead {dot}", email, "TX", 1, 1, "active"),
    )
    reg.commit()
    db.execute("DELETE FROM outreach_leads WHERE dot_number=?", (dot,))
    ts = "2026-01-01T00:00:00Z"
    db.execute(
        """INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?)""",
        (dot, status, seq_id, 0, "2001-01-01", ts, ts),
    )
    # record_inbound_message/mark_reply requires a prior sent message to resolve DOT
    db.execute("DELETE FROM sent_messages WHERE dot_number=?", (dot,))
    db.execute(
        """INSERT INTO sent_messages(dot_number, recipient, subject, body, status, created_at, template_id, sequence_id)
           VALUES(?,?,?,?, 'sent', ?, 1, ?)""",
        (dot, email, "s", "b", ts, seq_id),
    )
    db.commit()
    _grant(db, email)
    return dot, email


def _queue_row(db, *, dot="A1", email="a1@example.com", seq_id=1, step_order=1, status="pending", scheduled_at="2001-01-01T00:00:00Z"):
    db.execute("DELETE FROM send_queue WHERE dot_number=?", (dot,))
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()}
    base = {
        "dot_number": dot, "template_id": 1, "sequence_id": seq_id, "step_order": step_order,
        "recipient": email, "subject": "s", "body": "b", "status": status,
        "scheduled_at": scheduled_at, "attempts": 0, "error": "",
        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
        "logical_id": f"lid-{dot}-{seq_id}-{step_order}",
    }
    keys = [k for k in base if k in cols]
    db.execute(f"INSERT INTO send_queue({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [base[k] for k in keys])
    db.commit()
    return db.execute("SELECT id,status FROM send_queue WHERE dot_number=? ORDER BY id DESC LIMIT 1", (dot,)).fetchone()


def _patch_send(s, monkeypatch, calls):
    class Provider:
        def send_email(self, **kw):
            calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"fake-{len(calls)}"}
    def forbid(*a, **kw):
        raise AssertionError("real transport forbidden in offline test")
    monkeypatch.setattr(s.smtplib, "SMTP", forbid)
    monkeypatch.setattr(s.smtplib, "SMTP_SSL", forbid)
    monkeypatch.setattr(s, "ses_client", lambda *a, **k: Provider())
    monkeypatch.setattr(s, "mail_client", lambda *a, **k: Provider())
    monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(s, "recipient_valid", lambda *a, **k: True)
    monkeypatch.setattr(s, "verify_mailbox", lambda *a, **k: "valid")
    monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a, **k: False)
    monkeypatch.setattr(s, "send_notification", lambda *a, **k: True)
    monkeypatch.setattr(s, "parse_daily_limit", lambda *a, **k: 999)
    monkeypatch.setattr(s, "daily_send_budget", lambda *a, **k: 999)
    monkeypatch.setattr(s, "hourly_send_budget", lambda *a, **k: 999)
    monkeypatch.setattr(s, "hour_pace_allowance", lambda *a, **k: 999)
    monkeypatch.setattr(s, "sends_this_hour", lambda *a, **k: 0)
    if hasattr(s, "suppression_reason"):
        monkeypatch.setattr(s, "suppression_reason", lambda *a, **k: None)


def _trigger_review_negative(s, db, *, dot="A1", sender="a1@example.com"):
    """Trigger the real inbound review-negative path (S3/record_inbound_message).

    Shape: positive intent in first block, explicit opt-out in later block => ambiguous
    quoted-chain pattern => review_negative (suppress + hold for operator review).
    """
    body = "Sounds good, send details.\n\nunsubscribe please\n"
    return s.record_inbound_message(
        db,
        sender=sender,
        subject="Re: intro",
        payload_text=body,
        mid=f"<review-{dot}@example.com>",
        account_email="outreach@example.org",
    )


def _seed_template_seq(s, db):
    db.execute("DELETE FROM templates")
    db.execute("DELETE FROM sequences")
    db.execute("DELETE FROM sequence_steps")
    db.execute("INSERT INTO templates(id,name,channel,subject,body,active,created_at,updated_at) VALUES(1,'T','email','Hi','Body {company}',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO sequences(id,name,active,created_at,updated_at) VALUES(1,'S',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,channel,template_id,delay_days) VALUES(1,1,'email',1,0)")
    db.commit()
    s.save_settings(dict(sender_email="test@example.org", provider="ses", postal_address="123 Test St",
                         public_base_url="https://example.org", daily_limit="500", sending_paused="0",
                         sched_we_first_touch="1", sched_wd_first_touch="1", sched_we_followup="1", sched_wd_followup="1",
                         send_window_start="00:00", send_window_end="23:59"))


def _auth_as_admin(monkeypatch, db):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "audit@example.org")
    db.execute("CREATE TABLE IF NOT EXISTS workspace_memberships(workspace_id INTEGER, user_email TEXT, role TEXT, created_at TEXT)")
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'audit@example.org', 'owner', '2026-01-01T00:00:00')")
    db.commit()


def test_negative_review_inbound_suppresses_and_cancels_pending(env, monkeypatch):
    s = env["ses"]; db = s.connect(); reg = sqlite3.connect(env["fdb"]); reg.row_factory = sqlite3.Row
    _seed_template_seq(s, db)
    dot, email = _mk_lead(db, reg)
    _queue_row(db, dot=dot, email=email, status="pending")
    calls = []; _patch_send(s, monkeypatch, calls)

    recorded = _trigger_review_negative(s, db, dot=dot, sender=email)
    db.commit()

    bl = db.execute("SELECT reason FROM blocklist WHERE kind='email' AND lower(value)=lower(?)", (email,)).fetchone()
    q = db.execute("SELECT status,error FROM send_queue WHERE dot_number=?", (dot,)).fetchone()
    evt = db.execute("SELECT event_type, notes FROM outreach_events WHERE dot_number=? AND event_type='negative_reply_review' ORDER BY id DESC LIMIT 1", (dot,)).fetchone()
    lead = db.execute("SELECT status FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    reg.close(); db.close()
    assert recorded is True
    assert bl is not None
    assert "held for operator review" in (bl["reason"] or "").lower()
    # queued work must not remain sendable
    assert q["status"] in ("cancelled", "suppressed", "blocked")
    # lead must not remain in an emailable active state
    assert (lead["status"] or "").lower() in ("do_not_contact", "not_interested", "unsubscribed", "replied")
    # evidence of review/hold should exist (suppression reason carries operator-review marker)
    assert "review" in (bl["reason"] or "").lower()
    assert not calls


def test_review_hold_blocks_process_send_queue_claim(env, monkeypatch):
    s = env["ses"]; db = s.connect(); reg = sqlite3.connect(env["fdb"]); reg.row_factory = sqlite3.Row
    _seed_template_seq(s, db)
    dot, email = _mk_lead(db, reg)
    _queue_row(db, dot=dot, email=email, status="pending")
    calls = []; _patch_send(s, monkeypatch, calls)

    _trigger_review_negative(s, db, dot=dot, sender=email); db.commit()
    res = s.process_send_queue(1)
    row = db.execute("SELECT status,error FROM send_queue WHERE dot_number=?", (dot,)).fetchone()
    reg.close(); db.close()
    assert calls == []
    assert row["status"] == "cancelled"
    assert res["processed"] == 0 or all(it.get("status") != "sent" for it in res.get("items", []))


def test_review_hold_blocks_send_now(env, monkeypatch):
    s = env["ses"]; db = s.connect(); reg = sqlite3.connect(env["fdb"]); reg.row_factory = sqlite3.Row
    _seed_template_seq(s, db); _auth_as_admin(monkeypatch, db)
    dot, email = _mk_lead(db, reg)
    calls = []; _patch_send(s, monkeypatch, calls)
    _trigger_review_negative(s, db, dot=dot, sender=email); db.commit()

    out = s.send_now({"dot_numbers": [dot], "template_id": 1, "dry_run": False}, _req())
    reg.close(); db.close()
    assert calls == []
    assert out["sent"] == 0
    assert out["skipped"] >= 1
    reasons = " ".join(str(it.get("reason") or it.get("status") or "") for it in out.get("items", []))
    assert any(k in reasons.lower() for k in ("suppress", "block", "do_not_contact", "replied", "review", "hold", "not_interested", "unsubscrib", "opt"))


def test_review_hold_blocks_manual_due(env, monkeypatch):
    s = env["ses"]; db = s.connect(); reg = sqlite3.connect(env["fdb"]); reg.row_factory = sqlite3.Row
    _seed_template_seq(s, db)
    dot, email = _mk_lead(db, reg, status="follow_up")
    calls = []; _patch_send(s, monkeypatch, calls)
    _trigger_review_negative(s, db, dot=dot, sender=email); db.commit()
    # Force lead back to a due/follow_up state to simulate stale scheduling state;
    # suppression/blocklist must still prevent any handoff.
    db.execute("UPDATE outreach_leads SET status='follow_up', next_follow_up='2001-01-01', sequence_id=1, current_step=0 WHERE dot_number=?", (dot,))
    db.commit()

    out = s.run_due_sending({"limit": 1, "dry_run": False}, _req())
    reg.close(); db.close()
    assert calls == []
    assert out["sent"] == 0
    assert out["skipped"] >= 1


@pytest.mark.xfail(strict=True, reason="review-negative suppresses email but enroll_in_sequence has no suppression/blocklist/DNC gate; suppressed lead can be re-enrolled")
def test_review_hold_blocks_reenrollment(env, monkeypatch):
    s = env["ses"]; db = s.connect(); reg = sqlite3.connect(env["fdb"]); reg.row_factory = sqlite3.Row
    _seed_template_seq(s, db)
    dot, email = _mk_lead(db, reg, status="nurture")
    calls = []; _patch_send(s, monkeypatch, calls)
    _trigger_review_negative(s, db, dot=dot, sender=email); db.commit()

    # Attempt re-enrollment into an active sequence after review-hold.
    s.enroll_in_sequence(db, dot, 1, keep_status="follow_up")
    db.commit()
    lead = db.execute("SELECT status, sequence_id, next_follow_up FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    bl = db.execute("SELECT 1 FROM blocklist WHERE kind='email' AND lower(value)=lower(?)", (email,)).fetchone()
    assert bl is not None

    # If re-enrolled, the due-sending path could pick it up - prove the full leak.
    out = s.run_due_sending({"limit": 1, "dry_run": False}, _req())
    reg.close(); db.close()
    # Desired: suppressed/review-held lead must not be re-enrolled or mailed.
    assert (lead["status"] or "").lower() in ("do_not_contact", "not_interested", "unsubscribed")
    assert calls == []
    assert out["sent"] == 0


def test_review_negative_race_claimed_processing_row_must_not_send(env, monkeypatch):
    s = env["ses"]; db = s.connect(); reg = sqlite3.connect(env["fdb"]); reg.row_factory = sqlite3.Row
    _seed_template_seq(s, db)
    dot, email = _mk_lead(db, reg)
    # Simulate race: worker already claimed the row (status=processing) before inbound review-negative lands.
    _queue_row(db, dot=dot, email=email, status="processing")
    calls = []; _patch_send(s, monkeypatch, calls)

    _trigger_review_negative(s, db, dot=dot, sender=email); db.commit()
    # review-negative path cancels only pending rows; the claimed processing row remains.
    row_mid = db.execute("SELECT status FROM send_queue WHERE dot_number=?", (dot,)).fetchone()
    assert row_mid["status"] == "processing"

    # The worker continues with the already-claimed row object in real life; process_send_queue
    # would not re-claim it. But the row must not become sendable again / be dispatched by
    # any later queue pass. Reset to pending to model "orphaned/returned" processing and ensure
    # dispatch path blocks it.
    db.execute("UPDATE send_queue SET status='pending', scheduled_at='2001-01-01T00:00:00Z', updated_at='2026-01-01T00:00:00Z' WHERE dot_number=?", (dot,))
    db.commit()
    res = s.process_send_queue(1)
    row = db.execute("SELECT status,error FROM send_queue WHERE dot_number=?", (dot,)).fetchone()
    reg.close(); db.close()
    assert calls == []
    assert row["status"] != "sent"
    assert all(it.get("status") != "sent" for it in res.get("items", []))
