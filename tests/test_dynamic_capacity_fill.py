"""Capacity-fill intake controller (operator directive dec 30): the system must send at
full daily capacity — follow-ups reserve first, intake backfills dynamically, rolling
weekly budget is a hard sustainability cap."""
from tests.test_status_autoqueue import env, get_conn  # noqa: F401 — proven fixture
from app.clock import register_clock as _register_clock


def _settings(conn):
    # neutralize the fixture's low seeded daily_limit — these tests control capacity
    # through the total_cap argument, so the global setting must not bind first.
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('daily_limit','100000','2026-01-01')")
    conn.commit()
    return {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings").fetchall()}


def _ctrl(env, conn, total_cap=3000, depth=5):
    _register_clock(conn)  # controller queries use clockts(); raw test connections lack it
    return env["ses"].dynamic_intake_target(conn, _settings(conn), total_cap, depth)


def test_empty_system_intake_fills_capacity(env):
    conn = get_conn(env)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auto_queue_daily','100000','2026-01-01')")
    conn.commit()
    r = _ctrl(env, conn, total_cap=3000)
    # spare = 3000, weekly budget = 5*3000/4 = 3750 → min(3000, 3750, operator) = capacity-bound
    assert r["spare"] == 3000
    assert r["target"] == 3000, f"empty system must fill full spare capacity: {r}"
    conn.close()


def test_followup_wave_reserves_capacity(env):
    conn = get_conn(env)
    # 2800 leads due today in follow_up status with sequences — the wave must reserve capacity
    conn.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(1,'d',1,'2026-01-01','2026-01-01')")
    today = __import__("datetime").date.today().isoformat()
    for i in range(2800):
        conn.execute(
            "INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (f"FU{i}", "follow_up", 1, 1, today, today, today),
        )
    conn.commit()
    r = _ctrl(env, conn, total_cap=3000)
    assert r["due_unstaged"] >= 2800, f"wave must be measured: {r}"
    assert r["spare"] <= 200, f"spare must shrink by the reservation: {r}"
    assert r["target"] <= 200, f"intake must step aside for the follow-up wave: {r}"
    conn.close()


def test_rolling_weekly_budget_hard_cap_when_work_staged(env):
    """Dec-31 operator directive changed the spec: the weekly budget is a hard cap
    ONLY while any work is staged. A fully drained queue lifts it — capacity idling
    now is a certain loss vs the theoretical future squeeze the budget protects against."""
    conn = get_conn(env)
    ts = __import__("datetime").datetime.utcnow().isoformat(timespec="seconds") + "Z"
    for i in range(3750):  # weekly budget at cap 3000/depth 5 = 3750
        conn.execute("INSERT INTO outreach_events(dot_number,event_type,created_at) VALUES(?,?,?)", (f"E{i}", "auto_queued", ts))
    assert conn.execute("SELECT count(*) FROM outreach_events").fetchone()[0] == 3750
    # stage one row — the budget must bind hard whenever anything is staged
    try:
        conn.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,created_at,scheduled_at,updated_at) VALUES('SQ1','sq@x.com','s','b','pending',datetime('now'),datetime('now'),datetime('now'))")
    except Exception:
        conn.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,created_at) VALUES('SQ1','sq@x.com','s','b','pending',datetime('now'))")
    conn.commit()
    r = _ctrl(env, conn, total_cap=3000)
    assert r["weekly_remaining"] == 0
    assert r["target"] == 0, f"weekly budget must hard-cap while work is staged: {r}"
    assert r["empty_queue_override"] is False
    conn.close()


def test_empty_queue_lifts_weekly_cap_spec_transition(env):
    """Same exhausted budget, empty queue: override lifts the ceiling to spare."""
    conn = get_conn(env)
    ts = __import__("datetime").datetime.utcnow().isoformat(timespec="seconds") + "Z"
    for i in range(3750):
        conn.execute("INSERT INTO outreach_events(dot_number,event_type,created_at) VALUES(?,?,?)", (f"E{i}", "auto_queued", ts))
    conn.commit()
    r = _ctrl(env, conn, total_cap=3000)
    assert r["weekly_remaining"] == 0
    assert r["empty_queue_override"] is True
    # fixture operator cap is 100 — target binds at min(spare, operator_cap), proving the
    # weekly ceiling no longer constrains (it would have forced 0)
    # audit-aligned contract: with no explicit auto_queue_daily setting there is no operator
    # ceiling at all (the implicit default was an artifact); the empty-queue override lifts the
    # weekly sustainability ceiling so the target is the full spare capacity.
    assert r["target"] == r["spare"], f"empty queue must lift ceiling to spare: {r}"
    assert r["target"] > 0
    conn.close()


def test_operator_cap_binds(env):
    conn = get_conn(env)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auto_queue_daily','150','2026-01-01')")
    conn.commit()
    r = _ctrl(env, conn, total_cap=3000)
    assert r["target"] == 150, f"operator setting must bind: {r}"
    conn.close()


def test_zero_capacity_zero_target(env):
    conn = get_conn(env)
    s = _settings(conn)
    s["daily_limit"] = "0"  # explicit zero — zero authorized sends, reported honestly
    _register_clock(conn)
    r = env["ses"].dynamic_intake_target(conn, s, 3000, 5)
    assert r["target"] == 0
    conn.close()


def test_staged_queue_work_counts_against_spare(env):
    conn = get_conn(env)
    ts = __import__("datetime").datetime.utcnow().isoformat(timespec="seconds") + "Z"
    for i in range(2900):
        conn.execute(
            "INSERT INTO send_queue(dot_number,recipient,status,scheduled_at,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (f"Q{i}", f"q{i}@x.com", "pending", ts, ts, ts),
        )
    conn.commit()
    r = _ctrl(env, conn, total_cap=3000)
    assert r["staged"] == 2900
    assert r["target"] <= 100, f"staged work must consume capacity: {r}"
    conn.close()
