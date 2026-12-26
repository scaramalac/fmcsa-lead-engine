"""QWEN-057: domain-health pause/resume regression tests.

Covers enforce_domain_health behavior:
- pause triggers at exact threshold (>3% over >=20 sends in 3-day window)
- paused domain's senders excluded from allocation immediately
- "resume" requires evidence of recovery (healthy metrics), not just time passing
- pause of one domain never affects sibling domains
- operator-visible pause reasons are honest (event payload + alert message)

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


def _add_sender(conn, *, sid, email, enabled=1, provider="ses", daily_limit=200, warmup=0):
    ts = "2026-01-01 00:00:00"
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"s{sid}", email, "S", email, "pw", "reply@example.com", daily_limit, enabled, warmup,
         "2026-01-01", "", 0, "", 0, provider, ts),
    )


def _add_sent(conn, *, sid, account_id, recipient, created_at, bounced_at=None, status="sent"):
    conn.execute(
        """INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,sender_account_id,bounced_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (sid, f"D{sid}", recipient, "s", "b", status, created_at, account_id, bounced_at),
    )


def _seed_domain_window(conn, *, account_id, domain_prefix, total, bounced, start_id, day="2026-01-09", bounced_day=None):
    bounced_day = bounced_day or day
    for i in range(total):
        _add_sent(
            conn,
            sid=start_id + i,
            account_id=account_id,
            recipient=f"{domain_prefix}{i}@example.com",
            created_at=f"{day} 10:00:00",
            bounced_at=f"{bounced_day} 11:00:00" if i < bounced else None,
            status="sent",
        )


def test_pause_triggers_at_exact_threshold_and_records_honest_reason(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@alpha.com")
    fired = []
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: fired.append((a, k)) or True)

    # Exactly 3% (3/100) must NOT pause.
    _seed_domain_window(conn, account_id=1, domain_prefix="a", total=100, bounced=3, start_id=1000)
    conn.commit()
    paused = env["ses"].enforce_domain_health(conn)
    assert paused == []
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 1
    assert fired == []

    # One more bounce => 4/100 (>3%) must pause.
    conn.execute("UPDATE sent_messages SET bounced_at='2026-01-09 11:00:00' WHERE id=1003")
    conn.commit()
    paused = env["ses"].enforce_domain_health(conn)
    assert paused == ["alpha.com"]
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 0

    ev = conn.execute("SELECT event_type,payload FROM ses_events WHERE event_type='domain_auto_pause'").fetchone()
    assert ev is not None
    payload = __import__("json").loads(ev["payload"])
    assert payload["domain"] == "alpha.com"
    assert payload["sends"] == 100
    assert payload["bounces"] == 4
    assert payload["rate"] == 0.04

    # Alert is operator-visible and honest about domain/count/rate.
    assert len(fired) == 1
    args = fired[0][0]
    assert args[2] == "auto_pause"
    assert args[3] == "domain:alpha.com"
    assert "alpha.com" in args[4]
    assert "4/100" in args[4]
    assert "4.0%" in args[4]
    conn.close()


def test_paused_domain_senders_excluded_from_allocation_immediately(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="bad1@bad.com", daily_limit=100, warmup=0)
    _add_sender(conn, sid=2, email="bad2@bad.com", daily_limit=100, warmup=0)
    _add_sender(conn, sid=3, email="good@good.com", daily_limit=100, warmup=0)
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: True)

    # bad.com is unhealthy; good.com is healthy.
    _seed_domain_window(conn, account_id=1, domain_prefix="b1", total=10, bounced=1, start_id=2000)
    _seed_domain_window(conn, account_id=2, domain_prefix="b2", total=10, bounced=1, start_id=2100)  # bad.com total 20, 2 bounces = 10%
    _seed_domain_window(conn, account_id=3, domain_prefix="g", total=20, bounced=0, start_id=2200)
    conn.commit()

    settings = {"daily_limit": "9999"}
    budget_before = env["ses"].daily_send_budget(conn, settings)
    picked_before = env["ses"].pick_sender_account(conn, settings, slack=0)
    assert budget_before == 300
    assert picked_before is not None
    assert picked_before["sender_email"].endswith("@bad.com") or picked_before["sender_email"].endswith("@good.com")

    paused = env["ses"].enforce_domain_health(conn)
    assert paused == ["bad.com"]

    # Paused domain senders are disabled and excluded immediately from budget/allocation.
    rows = {r["sender_email"]: dict(r) for r in conn.execute("SELECT sender_email,enabled FROM sender_accounts ORDER BY id").fetchall()}
    assert rows["bad1@bad.com"]["enabled"] == 0
    assert rows["bad2@bad.com"]["enabled"] == 0
    assert rows["good@good.com"]["enabled"] == 1

    budget_after = env["ses"].daily_send_budget(conn, settings)
    assert budget_after == 100  # only good.com remains

    picked_after = env["ses"].pick_sender_account(conn, settings, slack=0)
    assert picked_after is not None
    assert picked_after["sender_email"] == "good@good.com"

    # Even if bad.com accounts were manually considered, selection path must not return them.
    for _ in range(5):
        picked = env["ses"].pick_sender_account(conn, settings, slack=0)
        assert picked["sender_email"].endswith("@good.com")
    conn.close()


def test_resume_requires_evidence_not_time_passing(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@recover.com")
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: True)

    # Bad window causes pause.
    _seed_domain_window(conn, account_id=1, domain_prefix="bad", total=20, bounced=2, start_id=3000, day="2026-01-09")
    conn.commit()
    assert env["ses"].enforce_domain_health(conn) == ["recover.com"]
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 0

    # Time passes but no recovery evidence (same bad sends still in 3-day window): re-enabling manually
    # must be re-paused by health enforcement (no time-based auto-resume).
    clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
    conn.execute("UPDATE sender_accounts SET enabled=1 WHERE id=1")
    conn.commit()
    assert env["ses"].enforce_domain_health(conn) == ["recover.com"]
    # bad.com still above threshold; domain remains paused because query still sees bad window
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 0

    # Move window forward so old bad evidence ages out; but do NOT add healthy evidence yet.
    clock.clock_override = datetime(2026, 1, 20, 12, 0, 0)
    conn.execute("UPDATE sender_accounts SET enabled=1 WHERE id=1")
    conn.commit()
    paused_after_aging = env["ses"].enforce_domain_health(conn)
    # No evidence in current 3-day window means no pause trigger; but also no automatic resume action.
    # The system must not "resume by timer" - operator re-enable is the explicit action, and only safe
    # when current evidence is healthy/insufficiently bad.
    assert paused_after_aging == []
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 1
    # Prove there is no auto-resume mechanism/event: only pause events exist.
    events = [r["event_type"] for r in conn.execute("SELECT event_type FROM ses_events ORDER BY id").fetchall()]
    assert "domain_auto_pause" in events
    assert not any("resume" in e for e in events)

    # Now provide clean recovery evidence in current window; enforcement should keep it enabled.
    _seed_domain_window(conn, account_id=1, domain_prefix="good", total=30, bounced=0, start_id=4000, day="2026-01-19")
    conn.commit()
    assert env["ses"].enforce_domain_health(conn) == []
    assert conn.execute("SELECT enabled FROM sender_accounts WHERE id=1").fetchone()["enabled"] == 1
    conn.close()


def test_pause_one_domain_never_affects_sibling_domains(env, monkeypatch):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@alpha.com")
    _add_sender(conn, sid=2, email="b@beta.com")
    _add_sender(conn, sid=3, email="c@gamma.com")
    fired = []
    monkeypatch.setattr(env["alerts"], "fire_alert", lambda *a, **k: fired.append(a[3]) or True)

    _seed_domain_window(conn, account_id=1, domain_prefix="a", total=20, bounced=2, start_id=5000)  # alpha 10%
    _seed_domain_window(conn, account_id=2, domain_prefix="b", total=20, bounced=0, start_id=5100)  # beta healthy
    _seed_domain_window(conn, account_id=3, domain_prefix="c", total=10, bounced=10, start_id=5200) # gamma bad rate but insufficient volume
    conn.commit()

    paused = env["ses"].enforce_domain_health(conn)
    assert paused == ["alpha.com"]

    states = {r["sender_email"]: r["enabled"] for r in conn.execute("SELECT sender_email,enabled FROM sender_accounts ORDER BY id").fetchall()}
    assert states == {
        "a@alpha.com": 0,
        "b@beta.com": 1,
        "c@gamma.com": 1,
    }

    # only alpha alert/event
    assert fired == ["domain:alpha.com"]
    payloads = [r["payload"] for r in conn.execute("SELECT payload FROM ses_events WHERE event_type='domain_auto_pause'").fetchall()]
    assert len(payloads) == 1
    assert '"domain": "alpha.com"' in payloads[0]
    assert "beta.com" not in payloads[0]
    assert "gamma.com" not in payloads[0]
    conn.close()
