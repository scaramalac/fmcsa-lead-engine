"""QWEN-068: sender throttle-record correctness proofs.

Pins actual behavior from app.ses.record_throttle / account_throttled / pick_sender_account:
- throttled sender excluded by real rule/cooling window
- cooling expiry restores eligibility exactly at boundary (until > now means throttled)
- throttle isolation per sender
- repeated throttles compound then cap at 24h (2**(n-1), capped)
- throttle state persists in DB across restart/new connection

Synthetic fixtures, no network.
"""
from datetime import datetime, timedelta

import pytest

import app.clock as clock
import app.outreach as outreach
import app.ses as ses


class _FakeDateTime(datetime):
    fixed = datetime(2026, 1, 10, 12, 0, 0)

    @classmethod
    def utcnow(cls):
        return cls.fixed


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

    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    monkeypatch.setattr(ses, "ses_settings", lambda conn: {})

    old_clock = clock.clock_override
    old_dt = ses.datetime
    _FakeDateTime.fixed = datetime(2026, 1, 10, 12, 0, 0)
    monkeypatch.setattr(ses, "datetime", _FakeDateTime)
    clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
    yield {"odb": odb, "fdb": fdb, "ses": ses, "clock": clock, "FakeDT": _FakeDateTime}
    clock.clock_override = old_clock
    ses.datetime = old_dt


def _db(env):
    c = env["ses"].connect()
    c.row_factory = __import__("sqlite3").Row
    return c


def _add_sender(conn, *, sid, email, enabled=1, provider="ses", daily_limit=200, warmup=0, app_password="pw"):
    ts = "2026-01-01 00:00:00"
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"s{sid}", email, "S", email, app_password, "reply@example.com", daily_limit, enabled, warmup,
         "2026-01-01", "", 0, "", 0, provider, ts),
    )


def test_throttled_sender_excluded_and_restored_at_exact_boundary(env):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@a.com")
    _add_sender(conn, sid=2, email="b@b.com")
    conn.commit()

    # record throttle at fixed now => 1h backoff, until = 13:00:00Z
    env["ses"].record_throttle(conn, 1, "429 rate limit")
    row = conn.execute("SELECT account_id,failures,until,last_error FROM account_throttle WHERE account_id=1").fetchone()
    assert row["failures"] == 1
    assert row["until"] == "2026-01-10T13:00:00Z"
    assert "429" in row["last_error"]

    # before expiry: sender 1 excluded, sender 2 selected
    clock.clock_override = datetime(2026, 1, 10, 12, 59, 59)
    assert env["ses"].account_throttled(conn, 1) is True
    picked = env["ses"].pick_sender_account(conn, {})
    assert picked["id"] == 2

    # exact boundary: until == now => NOT throttled (comparison is strict >)
    clock.clock_override = datetime(2026, 1, 10, 13, 0, 0)
    assert env["ses"].account_throttled(conn, 1) is False
    picked2 = env["ses"].pick_sender_account(conn, {})
    assert picked2["id"] == 1  # sender 1 is eligible again; lowest-id/tie picks first

    # after boundary
    clock.clock_override = datetime(2026, 1, 10, 13, 0, 1)
    assert env["ses"].account_throttled(conn, 1) is False
    conn.close()


def test_throttle_isolated_per_sender(env):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@a.com")
    _add_sender(conn, sid=2, email="b@b.com")
    conn.commit()

    env["ses"].record_throttle(conn, 1, "throttled")

    assert env["ses"].account_throttled(conn, 1) is True
    assert env["ses"].account_throttled(conn, 2) is False

    row_a = conn.execute("SELECT * FROM account_throttle WHERE account_id=1").fetchone()
    row_b = conn.execute("SELECT * FROM account_throttle WHERE account_id=2").fetchone()
    assert row_a is not None
    assert row_b is None

    picked = env["ses"].pick_sender_account(conn, {})
    assert picked["id"] == 2
    conn.close()


def test_repeated_throttles_compound_then_cap_at_24h(env):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@a.com")
    conn.commit()

    expected = [
        (1, 1),   # 2**0
        (2, 2),   # 2**1
        (3, 4),   # 2**2
        (4, 8),   # 2**3
        (5, 16),  # 2**4
        (6, 24),  # capped
        (7, 24),  # stays capped
    ]
    for n, hours in expected:
        env["FakeDT"].fixed = datetime(2026, 1, 10, 12, 0, 0) + timedelta(minutes=n)  # move time forward a bit
        clock.clock_override = env["FakeDT"].fixed
        env["ses"].record_throttle(conn, 1, f"err-{n}")
        row = conn.execute("SELECT failures, until, last_error FROM account_throttle WHERE account_id=1").fetchone()
        assert row["failures"] == n
        assert row["last_error"] == f"err-{n}"
        expected_until = (env["FakeDT"].fixed.replace(microsecond=0) + timedelta(hours=hours))
        assert row["until"] == expected_until.strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.close()


def test_throttle_state_persists_across_restart_new_connection(env):
    conn = _db(env)
    _add_sender(conn, sid=1, email="a@a.com")
    _add_sender(conn, sid=2, email="b@b.com")
    conn.commit()

    env["ses"].record_throttle(conn, 1, "provider throttle")
    conn.close()  # simulate process restart / lost in-memory state

    # new connection (fresh process perspective) sees persisted throttle
    conn2 = _db(env)
    row = conn2.execute("SELECT account_id,failures,until,last_error FROM account_throttle WHERE account_id=1").fetchone()
    assert row is not None
    assert row["failures"] == 1
    assert row["until"] == "2026-01-10T13:00:00Z"
    assert row["last_error"] == "provider throttle"

    clock.clock_override = datetime(2026, 1, 10, 12, 30, 0)
    assert env["ses"].account_throttled(conn2, 1) is True
    picked = env["ses"].pick_sender_account(conn2, {})
    assert picked["id"] == 2

    # after persisted window expires, still works from DB state
    clock.clock_override = datetime(2026, 1, 10, 13, 0, 1)
    assert env["ses"].account_throttled(conn2, 1) is False
    picked2 = env["ses"].pick_sender_account(conn2, {})
    assert picked2["id"] == 1
    conn2.close()
