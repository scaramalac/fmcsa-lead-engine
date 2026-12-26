"""Per-domain bounce-rate alerting regression tests.

Verifies per-sender-domain bounce-rate computation and alert threshold logic:
correct denominators, threshold boundary exactness, no alert on insufficient volume,
and hard-vs-soft bounce classification never conflated.
Synthetic fixtures, no network.
"""
from datetime import datetime

import pytest

import app.clock as clock
import app.outreach as outreach
import app.ses as ses
from app import alerts


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    conn.commit()
    conn.close()

    # no network / no real notifications
    monkeypatch.setattr(ses, "ses_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network SES")))
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    monkeypatch.setattr(alerts, "send_sms", lambda *a, **k: False)

    old = clock.clock_override
    clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
    yield {"odb": odb, "fdb": fdb, "ses": ses, "alerts": alerts}
    clock.clock_override = old


def _db(env):
    c = env["ses"].connect()
    c.row_factory = __import__("sqlite3").Row
    return c


def _add_sender(conn, *, sid, email, enabled=1, provider="ses"):
    ts = "2026-01-01 00:00:00"
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"s{sid}", email, "S", email, "pw", "reply@example.com", 200, enabled, 0,
         "2026-01-01", "", 0, "", 0, provider, ts),
    )


def _add_sent(conn, *, sid, account_id, recipient, created_at, bounced_at=None, status="sent"):
    conn.execute(
        """INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,sender_account_id,bounced_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (sid, f"D{sid}", recipient, "s", "b", status, created_at, account_id, bounced_at),
    )


def _hard_bounce_payload(email):
    return {
        "notificationType": "Bounce",
        "bounce": {
            "bounceType": "Permanent",
            "bounceSubType": "General",
            "bouncedRecipients": [{"emailAddress": email, "diagnosticCode": "550 user unknown"}],
        },
        "mail": {"messageId": "m-hard"},
    }


def _soft_bounce_payload(email):
    return {
        "notificationType": "Bounce",
        "bounce": {
            "bounceType": "Transient",
            "bounceSubType": "MailboxFull",
            "bouncedRecipients": [{"emailAddress": email, "diagnosticCode": "452 mailbox full"}],
        },
        "mail": {"messageId": "m-soft"},
    }


def test_domain_bounce_rate_uses_correct_denominators_and_isolated_per_domain(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@alpha.com")
    _add_sender(conn, sid=2, email="b@beta.com")

    fired = []
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: fired.append((a, k)) or True)

    # alpha.com: 20 sends in window, 2 bounced => 10% (>3%) should pause
    for i in range(20):
        _add_sent(conn, sid=100 + i, account_id=1, recipient=f"a{i}@x.com",
                  created_at="2026-01-09 10:00:00",
                  bounced_at="2026-01-09 11:00:00" if i < 2 else None)
    # beta.com: 20 sends in window, 0 bounced => should NOT pause
    for i in range(20):
        _add_sent(conn, sid=200 + i, account_id=2, recipient=f"b{i}@x.com",
                  created_at="2026-01-09 10:00:00",
                  bounced_at=None)
    conn.commit()

    # add out-of-window and non-sent rows for alpha that must NOT change denominator
    _add_sent(conn, sid=900, account_id=1, recipient="old@x.com", created_at="2026-01-01 10:00:00", bounced_at="2026-01-01 11:00:00")
    _add_sent(conn, sid=901, account_id=1, recipient="failed@x.com", created_at="2026-01-09 10:00:00", bounced_at="2026-01-09 11:00:00", status="failed")
    conn.commit()

    paused = env["ses"].enforce_domain_health(conn)
    assert paused == ["alpha.com"]

    a = conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"]
    b = conn.execute("SELECT enabled FROM sender_accounts WHERE id=2").fetchone()["enabled"]
    assert a == 0
    assert b == 1

    ev = conn.execute("SELECT event_type,payload FROM ses_events WHERE event_type='domain_auto_pause'").fetchall()
    assert len(ev) == 1
    payload = ev[0]["payload"]
    assert '"domain": "alpha.com"' in payload
    assert '"sends": 20' in payload
    assert '"bounces": 2' in payload
    # fire_alert(conn, settings, alert_type, dedupe_key, message)
    assert fired
    assert fired[0][0][2] == "auto_pause"
    assert fired[0][0][3] == "domain:alpha.com"
    conn.close()


def test_domain_health_threshold_boundary_exactness(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@exact.com")
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: True)

    # exactly 3%: 3 bounces / 100 sends => 0.03, condition is > 0.03 so must NOT pause
    for i in range(100):
        _add_sent(conn, sid=1000 + i, account_id=1, recipient=f"e{i}@x.com",
                  created_at="2026-01-09 10:00:00",
                  bounced_at="2026-01-09 11:00:00" if i < 3 else None)
    conn.commit()
    paused = env["ses"].enforce_domain_health(conn)
    assert paused == []
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 1

    # cross boundary: one more bounce (4/100 = 4% > 3%) => pause
    conn.execute("UPDATE sent_messages SET bounced_at='2026-01-09 11:00:00' WHERE id=1003")
    conn.commit()
    paused = env["ses"].enforce_domain_health(conn)
    assert paused == ["exact.com"]
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 0
    conn.close()


def test_no_alert_on_insufficient_volume(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@small.com")
    fired = []
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: fired.append(a[2]) or True)

    # 19 sends, all bounced (100% rate) but below minimum volume => no action
    for i in range(19):
        _add_sent(conn, sid=2000 + i, account_id=1, recipient=f"s{i}@x.com",
                  created_at="2026-01-09 10:00:00", bounced_at="2026-01-09 11:00:00")
    conn.commit()

    paused = env["ses"].enforce_domain_health(conn)
    assert paused == []
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 1
    assert fired == []
    assert conn.execute("SELECT count(*) FROM ses_events WHERE event_type='domain_auto_pause'").fetchone()[0] == 0
    conn.close()


def test_hard_vs_soft_bounce_classification_not_conflated(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@mixed.com")
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: True)

    # seed 25 sent messages in window for same domain
    for i in range(25):
        _add_sent(conn, sid=3000 + i, account_id=1, recipient=f"m{i}@x.com",
                  created_at="2026-01-09 10:00:00", bounced_at=None)
    conn.commit()

    # soft/transient bounce notification: must NOT mark bounced_at, must NOT suppress, must NOT count
    soft_recipient = "m0@x.com"
    res_soft = env["ses"].process_ses_payload(conn, _soft_bounce_payload(soft_recipient))
    conn.commit()
    assert res_soft["notification_type"] == "Bounce"
    assert res_soft["permanent"] is False
    assert res_soft["suppressed"] == 0

    row = conn.execute("SELECT bounced_at FROM sent_messages WHERE recipient=?", (soft_recipient,)).fetchone()
    assert row["bounced_at"] is None
    assert env["ses"].is_blocked(conn, soft_recipient) is False

    paused = env["ses"].enforce_domain_health(conn)
    assert paused == []
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 1

    # hard/permanent bounce notification: MUST mark bounced_at and suppress
    hard_recipient = "m1@x.com"
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["fdb"]),))
    conn.execute("CREATE TABLE IF NOT EXISTS fmcsa.leads(dot_number TEXT, email_address TEXT)")
    conn.execute("INSERT OR REPLACE INTO fmcsa.leads(dot_number,email_address) VALUES('D3001',?)", (hard_recipient,))
    res_hard = env["ses"].process_ses_payload(conn, _hard_bounce_payload(hard_recipient))
    conn.commit()
    assert res_hard["permanent"] is True
    assert res_hard["suppressed"] >= 1
    # process_ses_payload enforces domain health; hard bounce (1/25 = 4%) crosses threshold
    assert "mixed.com" in (res_hard.get("paused_domains") or [])

    row_h = conn.execute("SELECT bounced_at FROM sent_messages WHERE recipient=?", (hard_recipient,)).fetchone()
    assert row_h["bounced_at"] is not None
    assert env["ses"].is_blocked(conn, hard_recipient) is True

    # domain was paused by the hard-bounce path; confirm counted bounce is only the hard one
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 0
    ev = conn.execute("SELECT payload FROM ses_events WHERE event_type='domain_auto_pause' ORDER BY id DESC LIMIT 1").fetchone()
    assert ev is not None
    assert '"bounces": 1' in ev["payload"]
    assert '"sends": 25' in ev["payload"]

    # idempotent re-check: already paused domain should not emit a duplicate pause event
    paused2 = env["ses"].enforce_domain_health(conn)
    assert paused2 == []
    ev_count = conn.execute("SELECT count(*) c FROM ses_events WHERE event_type='domain_auto_pause'").fetchone()["c"]
    assert ev_count == 1
    conn.close()
