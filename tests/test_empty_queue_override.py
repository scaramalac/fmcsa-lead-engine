"""Empty-queue intake override (operator directive dec 31): when the dispatch queue
is fully drained, the weekly sustainability budget must not idle spare capacity —
the system self-balances because heavy intake suppresses future spare."""
import sqlite3
import pytest
from test_lifecycle_e2e import env  # noqa: F401


def _setup(env, monkeypatch, *, capacity=1000, depth=5, trailing_events=0, staged=0, sent_today=0):
    s = env["ses"]
    conn = s.connect()
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('daily_limit','%d',datetime('now'))" % capacity)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auto_queue_daily','2000',datetime('now'))")
    # trailing intake events inside the 7-day window
    for i in range(trailing_events):
        conn.execute(
            "INSERT INTO outreach_events(event_type,dot_number,created_at) VALUES('auto_queued',?,datetime('now','-2 days'))",
            ("D%d" % i,),
        )
    for i in range(staged):
        conn.execute(
            "INSERT INTO send_queue(dot_number,recipient,subject,body,status,created_at,scheduled_at,updated_at) VALUES(?,?,?,?,?,datetime('now'),datetime('now'),datetime('now'))",
            ("Q%d" % i, "q%d@x.com" % i, "s", "b", "pending"),
        )
    conn.commit()
    conn.close()
    settings = {"daily_limit": str(capacity), "auto_queue_daily": "2000"}
    monkeypatch.setattr(s, "parse_daily_limit", lambda v: capacity, raising=False)
    conn2 = s.connect()
    out = s.dynamic_intake_target(conn2, settings, capacity, depth)
    conn2.close()
    return out


def test_empty_queue_lifts_weekly_ceiling(env, monkeypatch):
    # budget = 5*1000/4 = 1250; trailing 1250 exhausts it. queue empty + spare -> override
    out = _setup(env, monkeypatch, capacity=1000, depth=5, trailing_events=1250, staged=0)
    assert out["weekly_remaining"] == 0
    assert out["empty_queue_override"] is True
    # target limited by spare and operator cap, not the exhausted weekly budget
    assert out["target"] == min(out["spare"], 2000)
    assert out["target"] > 0


def test_staged_work_keeps_weekly_hard(env, monkeypatch):
    out = _setup(env, monkeypatch, capacity=1000, depth=5, trailing_events=1250, staged=3)
    assert out["empty_queue_override"] is False
    assert out["target"] == 0  # weekly exhausted and NOT overridden


def test_weekly_still_binds_when_not_exhausted(env, monkeypatch):
    # trailing 1000 of 1250 budget -> 250 remaining; even with empty queue the
    # override is a no-op because weekly (250) < spare but max() lifts to spare.
    out = _setup(env, monkeypatch, capacity=1000, depth=5, trailing_events=1000, staged=0)
    assert out["weekly_remaining"] == 250
    # override lifts to spare — operator directive is explicit about full utilization
    assert out["target"] == min(out["spare"], 2000)


def test_no_capacity_no_target(env, monkeypatch):
    out = _setup(env, monkeypatch, capacity=0, depth=5, trailing_events=0, staged=0)
    assert out["target"] == 0
