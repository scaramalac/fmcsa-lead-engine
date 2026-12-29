"""Round-24 proof lane (oc11): broadcast machinery (audience building, batch enqueue,
dedupe against suppression). Real behavior pinned to current implementation.
"""
from __future__ import annotations

import sqlite3

import pytest

from test_review import audit, env  # noqa: F401 - shared fixtures


class _Req:
    headers = {}
    cookies = {}
    client = type("C", (), {"host": "127.0.0.1"})()


def _broadcast(a, payload):
    from app.outreach import create_broadcast

    return create_broadcast(_Req(), payload)


def _seed_template(a, name="t1", subject="Hi {{company}}", body="Hello {{company}}"):
    conn = a.db
    ts = a.s.now_iso()
    conn.execute(
        "INSERT INTO templates(name,channel,subject,body,active,created_at,updated_at) VALUES(?,'email',?,?,1,?,?)",
        (name, subject, body, ts, ts),
    )
    conn.commit()
    return int(conn.execute("SELECT id FROM templates WHERE name=? ORDER BY id DESC LIMIT 1", (name,)).fetchone()[0])


def _seed_lead(a, dot, *, email, legal="Acme Trucking", officer="Pat", state="IL", status="queued"):
    ts = a.s.now_iso()
    a.reg.execute(
        "INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,company_officer,phy_state,power_units,fit_category,has_email,authority_status) "
        "VALUES(?,?,?,?,?,1,'high_confidence',1,'active')",
        (dot, legal, email, officer, state),
    )
    a.reg.commit()
    a.db.execute(
        "INSERT OR REPLACE INTO outreach_leads(dot_number,status,current_step,created_at,updated_at) VALUES(?, ?, 0, ?, ?)",
        (dot, status, ts, ts),
    )
    a.db.commit()


def _queue_rows(a, where="1=1", args=()):
    return [dict(r) for r in a.db.execute(f"SELECT * FROM send_queue WHERE {where} ORDER BY id", args).fetchall()]


def test_broadcast_audience_warm_openers_filters_and_excludes_replies(audit):
    a = audit
    tid = _seed_template(a, name="warm")
    # eligible: opened, non-bot, allowed status, no reply
    _seed_lead(a, "W1", email="w1@example.com", status="queued")
    _seed_lead(a, "W2", email="w2@example.com", status="follow_up")
    _seed_lead(a, "W3", email="w3@example.com", status="contacted")
    # excluded: bot open
    _seed_lead(a, "WBOT", email="wbot@example.com", status="queued")
    # excluded: not opened
    _seed_lead(a, "WNO", email="wno@example.com", status="queued")
    # excluded: bad status
    _seed_lead(a, "WNEG", email="wneg@example.com", status="do_not_contact")
    # excluded: has reply even if opened
    _seed_lead(a, "WREPLY", email="wreply@example.com", status="queued")

    ts = a.s.now_iso()
    for dot, bot in [("W1", 0), ("W2", 0), ("W3", 0), ("WBOT", 1), ("WNEG", 0), ("WREPLY", 0)]:
        a.db.execute(
            "INSERT INTO sent_messages(dot_number,recipient,status,opened_at,bot_open,created_at) VALUES(?, ?, 'sent', ?, ?, ?)",
            (dot, f"{dot.lower()}@example.com", ts, bot, ts),
        )
    # WNO has sent but never opened
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,status,opened_at,bot_open,created_at) VALUES('WNO','wno@example.com','sent',NULL,0,?)",
        (ts,),
    )
    # reply row for WREPLY (schema uses sender/body/snippet/etc., not from_email/received_at)
    a.db.execute(
        "INSERT INTO replies(dot_number,sender,subject,snippet,account_email,classification,body,inbound_msg_id,created_at) VALUES('WREPLY','wreply@example.com','re','hi','acct@example.com','positive','hi','mid-1',?)",
        (ts,),
    )
    a.db.commit()

    res = _broadcast(a, {"template_id": tid, "audience": "warm_openers"})
    rows = _queue_rows(a, "step_order=98")
    dots = sorted(r["dot_number"] for r in rows)

    assert res["ok"] is True
    assert dots == ["W1", "W2", "W3"]
    assert res["queued"] == 3
    # excluded recipients never entered the candidate set (filtered by the audience SQL),
    # so nothing was "skipped" during per-recipient processing.
    assert res["skipped"] == 0


def test_broadcast_tag_audience_excludes_suppressed_statuses_and_matches_substring(audit):
    a = audit
    tid = _seed_template(a, name="tagtpl")
    _seed_lead(a, "T1", email="t1@example.com", status="queued")
    _seed_lead(a, "T2", email="t2@example.com", status="follow_up")
    _seed_lead(a, "TDNC", email="tdnc@example.com", status="do_not_contact")
    _seed_lead(a, "TNI", email="tni@example.com", status="not_interested")
    _seed_lead(a, "TBOUNCE", email="tb@example.com", status="bounced")
    _seed_lead(a, "TUNSUB", email="tu@example.com", status="unsubscribed")
    _seed_lead(a, "TNOMATCH", email="tnm@example.com", status="queued")

    a.db.execute("UPDATE outreach_leads SET tags='vip,hot' WHERE dot_number IN ('T1','TDNC','TNI','TBOUNCE','TUNSUB')")
    a.db.execute("UPDATE outreach_leads SET tags='hot-lead' WHERE dot_number='T2'")  # substring match for 'hot'
    a.db.execute("UPDATE outreach_leads SET tags='cold' WHERE dot_number='TNOMATCH'")
    a.db.commit()

    res = _broadcast(a, {"template_id": tid, "audience": "tag", "tag": "hot"})
    dots = sorted(r["dot_number"] for r in _queue_rows(a, "step_order=98"))

    assert res["ok"] is True
    assert dots == ["T1", "T2"]
    assert res["queued"] == 2
    # excluded suppressed statuses + non-matching tag are not queued
    assert all(d not in dots for d in ["TDNC", "TNI", "TBOUNCE", "TUNSUB", "TNOMATCH"])


def test_broadcast_enqueue_renders_and_pins_queue_fields(audit):
    a = audit
    # body intentionally missing unsubscribe placeholder -> broadcast must append it
    tid = _seed_template(a, name="rendered", subject="Hi {{company_name}} in {{state}}", body="Hello {{company_name}} ({{state}})")
    _seed_lead(a, "R1", email="r1@example.com", legal="Rocket Freight", state="TX", status="queued")

    res = _broadcast(a, {"template_id": tid, "audience": "queued"})
    assert res == {"ok": True, "queued": 1, "skipped": 0, "audience": "queued"}

    rows = _queue_rows(a, "dot_number='R1'")
    assert len(rows) == 1
    q = rows[0]
    assert q["status"] == "pending"
    assert q["step_order"] == 98
    assert q["sequence_id"] is None
    assert q["template_id"] == tid
    assert q["recipient"] == "r1@example.com"
    # render_text() resolves {{company_name}} / {{state}} (not {{company}})
    assert q["subject"] == "Hi Rocket Freight in TX"
    assert "Hello Rocket Freight (TX)" in q["body"]
    # missing unsubscribe placeholder is auto-appended
    assert q["body"].rstrip().endswith("Unsubscribe: {{unsubscribe_url}}")
    assert q["logical_id"].startswith("lb_")
    # logical id is deterministic per dot+template
    from app.ses import logical_broadcast_id

    assert q["logical_id"] == logical_broadcast_id("R1", tid)
    assert q["scheduled_at"]  # scheduled
    assert q["created_at"] and q["updated_at"]


def test_broadcast_skips_blocklisted_and_complained_recipients(audit):
    a = audit
    tid = _seed_template(a, name="sup")
    _seed_lead(a, "SBL", email="blocked@bad.example", status="queued")
    _seed_lead(a, "SDOM", email="person@blocked-domain.example", status="queued")
    _seed_lead(a, "SCOMP", email="complained@example.com", status="queued")
    _seed_lead(a, "SOK", email="ok@good.example", status="queued")

    ts = a.s.now_iso()
    a.db.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
    a.db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('blocked@bad.example','email','manual',?)", (ts,))
    a.db.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES('blocked-domain.example','domain','manual',?)", (ts,))
    # complaint suppression is honored by is_blocked() via sent_messages.complained_at
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,status,complained_at,created_at) VALUES('SCOMP','complained@example.com','sent',?,?)",
        (ts, ts),
    )
    a.db.commit()

    res = _broadcast(a, {"template_id": tid, "audience": "queued"})
    dots = sorted(r["dot_number"] for r in _queue_rows(a, "step_order=98"))

    assert dots == ["SOK"]
    assert res["queued"] == 1
    assert res["skipped"] == 3
    # no queue rows created for suppressed recipients
    assert not _queue_rows(a, "recipient IN ('blocked@bad.example','person@blocked-domain.example','complained@example.com')")


def test_broadcast_dedupe_respects_existing_accepted_attempt(audit):
    a = audit
    tid = _seed_template(a, name="attemptdedupe")
    _seed_lead(a, "A1", email="a1@example.com", status="queued")
    # pre-create an accepted attempt for the same logical broadcast identity
    from app.ses import logical_broadcast_id, _ensure_logical_id_columns

    _ensure_logical_id_columns(a.db)
    lid = logical_broadcast_id("A1", tid)
    ts = a.s.now_iso()
    # ensure send_attempts table exists with needed columns (schema created by app startup in fixture)
    cols = {r[1] for r in a.db.execute("PRAGMA table_info(send_attempts)").fetchall()}
    if "logical_id" not in cols:
        # older/minimal schema: skip would hide; but fixture should have it
        pytest.skip("send_attempts.logical_id not present in fixture schema")
    # insert minimal accepted attempt row
    attempt_cols = cols
    row = {
        "queue_id": 0,
        "correlation_id": "corr-a1",
        "dot_number": "A1",
        "recipient": "a1@example.com",
        "subject": "s",
        "status": "accepted",
        "provider_message_id": "pmid",
        "error": "",
        "created_at": ts,
        "started_at": ts,
        "finished_at": ts,
        "outcome": "accepted",
        "logical_id": lid,
    }
    keys = [k for k in row.keys() if k in attempt_cols]
    a.db.execute(
        f"INSERT INTO send_attempts({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
        [row[k] for k in keys],
    )
    a.db.commit()

    res = _broadcast(a, {"template_id": tid, "audience": "queued"})
    rows = _queue_rows(a, "dot_number='A1' AND step_order=98")

    assert res["queued"] == 0
    assert res["skipped"] == 1
    assert rows == []


def test_broadcast_rejects_invalid_audience_or_missing_template(audit):
    a = audit
    tid = _seed_template(a, name="exists")

    with pytest.raises(Exception) as bad_aud:
        _broadcast(a, {"template_id": tid, "audience": "nope"})
    # FastAPI HTTPException
    assert getattr(bad_aud.value, "status_code", None) == 422

    with pytest.raises(Exception) as missing_tpl:
        _broadcast(a, {"template_id": 999999, "audience": "queued"})
    assert getattr(missing_tpl.value, "status_code", None) == 404
