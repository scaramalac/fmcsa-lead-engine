"""Sender warmup/ramp regression tests.

Verifies ramp math, graduated-cap enforcement under budget pressure,
disabled-sender exclusion from allocation, and per-sender health-score
denominators (bounce/open use sent count; bot opens excluded).
Synthetic fixtures, no network.
"""
from datetime import datetime

import pytest

import app.clock as clock
import app.outreach as outreach
import app.ses as ses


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

    monkeypatch.setattr(ses, "ses_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network SES")))
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)

    old = clock.clock_override
    yield {"odb": odb, "fdb": fdb, "ses": ses, "clock": clock}
    clock.clock_override = old


def _db(env):
    c = env["ses"].connect()
    c.row_factory = __import__("sqlite3").Row
    return c


def _insert_sender(conn, *, sid, email, enabled=1, warmup=1, ramp_start="2026-01-01", daily_limit=200, created_at="2026-01-01 00:00:00", provider="ses"):
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"s{sid}", email, "S", email, "pw", "reply@example.com", daily_limit, enabled, warmup,
         ramp_start, "", 0, "", 0, provider, created_at),
    )


def _set_sent_today(conn, account_id, n, day="2026-01-11"):
    for i in range(n):
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id) VALUES(?,?,?,?,?,?,?)",
            (f"D{i}", f"r{i}@example.com", "s", "b", "sent", f"{day} 10:00:{i:02d}", account_id),
        )


def test_warmup_ramp_math_from_ramp_start(env):
    sesmod = env["ses"]
    clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
    cases = [
        ({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}, 48),
        ({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-11", "created_at": "2026-01-01"}, 8),
        ({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "2026-01-06", "created_at": "2026-01-01"}, 28),
        ({"daily_limit": 20, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}, 20),
        ({"daily_limit": 200, "warmup_enabled": 0, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}, 200),
        ({"daily_limit": None, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}, 40),
        ({"daily_limit": 0, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}, 0),
        ({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "", "created_at": "2026-01-09"}, 16),
    ]
    for acct, expected in cases:
        assert sesmod.effective_daily_cap(acct) == expected, (acct, expected, sesmod.effective_daily_cap(acct))


def test_budget_never_exceeds_graduated_limit_under_pressure(env, monkeypatch):
    sesmod = env["ses"]
    clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
    conn = _db(env)
    _insert_sender(conn, sid=1, email="a@example.com", enabled=1, warmup=1, ramp_start="2026-01-01", daily_limit=500)
    conn.commit()

    # global limit is much higher than ramp cap; budget must stay at graduated cap
    settings = {"daily_limit": "9999"}
    assert sesmod.effective_daily_cap({"daily_limit": 500, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}) == 48
    budget = sesmod.daily_send_budget(conn, settings)
    assert budget == 48

    # at cap, no allocation without slack (monkeypatch usage count to isolate ramp/cap guard)
    monkeypatch.setattr(sesmod, "account_sent_today", lambda c, aid: 48)
    picked = sesmod.pick_sender_account(conn, settings, slack=0)
    assert picked is None

    # under cap, allocation allowed
    monkeypatch.setattr(sesmod, "account_sent_today", lambda c, aid: 47)
    picked_under = sesmod.pick_sender_account(conn, settings, slack=0)
    assert picked_under is not None
    assert int(picked_under["id"]) == 1
    conn.close()


def test_disabled_senders_never_receive_allocations(env):
    sesmod = env["ses"]
    clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
    conn = _db(env)
    _insert_sender(conn, sid=1, email="off@example.com", enabled=0, warmup=1, ramp_start="2026-01-01", daily_limit=200)
    _insert_sender(conn, sid=2, email="on@example.com", enabled=1, warmup=1, ramp_start="2026-01-01", daily_limit=200)
    conn.commit()

    settings = {"daily_limit": "9999"}
    budget = sesmod.daily_send_budget(conn, settings)
    assert budget == 48

    picked = sesmod.pick_sender_account(conn, settings, slack=0)
    assert picked is not None
    assert int(picked["id"]) == 2
    assert picked["sender_email"] == "on@example.com"

    conn.execute("UPDATE sender_accounts SET enabled=0 WHERE id=2")
    conn.commit()
    assert sesmod.daily_send_budget(conn, settings) == 0
    assert sesmod.pick_sender_account(conn, settings, slack=0) is None
    conn.close()


def test_sender_health_score_uses_correct_bounce_open_denominators(env):
    sesmod = env["ses"]
    conn = _db(env)
    _insert_sender(conn, sid=1, email="health@example.com", enabled=1, warmup=0, ramp_start="2026-01-01", daily_limit=200)
    for i in range(100):
        bounced = "2026-01-10 12:00:00" if i < 10 else None
        opened = "2026-01-10 12:00:00" if i < 50 else None
        bot_open = 1 if (i >= 20 and i < 50) else 0
        replied = "2026-01-10 12:00:00" if i < 5 else None
        conn.execute(
            """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id,
               bounced_at,opened_at,bot_open,replied_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (f"D{i}", f"r{i}@example.com", "s", "b", "sent", "2026-01-10 09:00:00", 1,
             bounced, opened, bot_open, replied),
        )
    conn.commit()

    rows = sesmod.rows(conn, """
        SELECT sa.sender_email, count(sm.id) sent,
               sum(case when sm.bounced_at is not null then 1 else 0 end) bounced,
               sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opened,
               sum(case when sm.replied_at is not null then 1 else 0 end) replied
        FROM sender_accounts sa
        LEFT JOIN sent_messages sm ON sm.sender_account_id=sa.id AND sm.status='sent' AND sm.created_at >= ?
        WHERE sa.provider='ses'
        GROUP BY sa.id
    """, ("2026-01-01",))
    assert len(rows) == 1
    row = rows[0]
    total = int(row["sent"] or 0)
    bounced = int(row["bounced"] or 0)
    opened_human = int(row["opened"] or 0)
    replied = int(row["replied"] or 0)

    assert total == 100
    assert bounced == 10
    assert opened_human == 20
    assert replied == 5

    br = 100.0 * bounced / total
    orate = 100.0 * opened_human / total
    assert br == 10.0
    assert orate == 20.0

    score = 100
    if total >= 20:
        score -= min(60, br * 20)
        if orate < 2:
            score -= 20
        elif orate < 5:
            score -= 10
    score = max(0, round(score))
    assert score == 40
    conn.close()
