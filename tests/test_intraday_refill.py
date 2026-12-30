"""Intraday capacity-fill refill: after the morning run, thin inventory triggers refill
passes; healthy inventory and the 2h throttle suppress them."""
import time
from tests.test_status_autoqueue import env, get_conn  # noqa: F401




class _FakeDatetime:
    """Pin utcnow past the 12:30 UTC morning-run gate regardless of when CI executes."""

    @staticmethod
    def utcnow():
        import datetime as _dt
        return _dt.datetime(2026, 12, 30, 20, 0, 0)


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _past_gate(env, monkeypatch):
    monkeypatch.setattr(env["ses"], "datetime", _FakeDatetime)
    yield


def _stamp(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (key, value))


def test_refill_suppressed_when_inventory_healthy(env, monkeypatch):
    conn = get_conn(env)
    today = __import__("datetime").date.today().isoformat()
    _stamp(conn, "last_auto_queue_date", today)
    ts = __import__("datetime").datetime.utcnow().isoformat(timespec="seconds") + "Z"
    for i in range(150):  # healthy inventory — above the 100 threshold
        conn.execute(
            "INSERT INTO send_queue(dot_number,recipient,status,scheduled_at,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (f"H{i}", f"h{i}@x.com", "pending", ts, ts, ts),
        )
    conn.commit()
    calls = []
    monkeypatch.setattr(env["ses"], "auto_queue_leads", lambda *a, **k: calls.append(1) or 0)
    env["ses"].maybe_auto_queue()
    assert not calls, "healthy inventory must suppress refill"
    conn.close()


def test_refill_fires_when_inventory_thin(env, monkeypatch):
    conn = get_conn(env)
    today = __import__("datetime").date.today().isoformat()
    _stamp(conn, "last_auto_queue_date", today)
    conn.commit()
    calls = []
    monkeypatch.setattr(env["ses"], "auto_queue_leads", lambda *a, **k: calls.append(1) or 0)
    env["ses"].maybe_auto_queue()
    assert len(calls) == 1, "thin inventory must trigger exactly one refill pass"
    # throttle stamped — immediate second invocation must not fire
    env["ses"].maybe_auto_queue()
    assert len(calls) == 1, "2h throttle must suppress immediate re-fire"
    conn.close()


def test_refill_stamps_throttle_even_on_failure(env, monkeypatch):
    conn = get_conn(env)
    today = __import__("datetime").date.today().isoformat()
    _stamp(conn, "last_auto_queue_date", today)
    conn.commit()

    def _boom(*a, **k):
        raise RuntimeError("synthetic supply failure")

    monkeypatch.setattr(env["ses"], "auto_queue_leads", _boom)
    env["ses"].maybe_auto_queue()  # must not raise
    conn2 = get_conn(env)
    stamped = conn2.execute("SELECT value FROM settings WHERE key='last_auto_queue_refill_epoch'").fetchone()
    assert stamped and float(stamped["value"]) > 0, "throttle must stamp even when the refill pass fails"
    conn2.close()
    conn.close()


def test_morning_run_not_stolen_by_refill(env, monkeypatch):
    """When the morning run hasn't happened, refill logic must not interfere."""
    conn = get_conn(env)
    conn.execute("DELETE FROM settings WHERE key='last_auto_queue_date'")
    conn.commit()
    calls = []
    monkeypatch.setattr(env["ses"], "auto_queue_leads", lambda *a, **k: calls.append(1) or 0)
    monkeypatch.setattr(env["ses"], "nurture_sweep", lambda: None)
    monkeypatch.setattr(env["ses"], "reengagement_sweep", lambda: None)
    monkeypatch.setattr(env["ses"], "positive_escalation", lambda: None)
    env["ses"].maybe_auto_queue()
    assert len(calls) == 1, "morning run must execute exactly once"
    conn2 = get_conn(env)
    refill_stamp = conn2.execute("SELECT value FROM settings WHERE key='last_auto_queue_refill_epoch'").fetchone()
    assert not refill_stamp, "morning path must not consume the refill throttle"
    conn2.close()
    conn.close()
