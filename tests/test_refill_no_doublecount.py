"""Regression pin for the dec-31 production defect: morning intake must NOT be
subtracted from the dynamic controller's target — spare is already closed-loop
over sent/staged work. Before the fix, every intraday refill mathematically zeroed
because morning intake (1500) always exceeded afternoon spare (~1000)."""
import sqlite3
from tests.test_status_autoqueue import env, get_conn  # noqa: F401
from app.clock import register_clock as _register_clock


def test_morning_intake_does_not_zero_afternoon_refill(env):
    conn = get_conn(env)
    s = env["ses"]
    _register_clock(conn)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('daily_limit','100000','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auto_queue_daily','2000','2026-01-01')")
    # simulate a heavy morning: 1500 intake events + 2179 sends already gone out
    ts = __import__("datetime").datetime.utcnow().isoformat(timespec="seconds") + "Z"
    for i in range(1500):
        conn.execute("INSERT INTO outreach_events(dot_number,event_type,created_at) VALUES(?,?,?)", (f"M{i}", "auto_queued", ts))
    today = __import__("datetime").date.today().isoformat()
    conn.execute("INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled) VALUES('t','t@x.com','T',100000,1,'2026-01-01',0)")
    sid = conn.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()[0]
    for i in range(2179):
        conn.execute(
            "INSERT INTO sent_messages(sender_account_id,dot_number,recipient,subject,body,status,created_at) VALUES(?,?,?,?,?,?,?)",
            (sid, f"S{i}", "s%d@x.com" % i, "s", "b", "sent", today + "T10:00:00Z"),
        )
    conn.commit()
    settings = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings").fetchall()}
    # capacity 3230: spare = 3230-2179 = 1051. weekly budget 4037 minus trailing 1500 -> 2537.
    # target = min(1051, 2537, 2000) = 1051. BEFORE the fix, remaining = 1051-1500 -> 0.
    out = s.dynamic_intake_target(conn, settings, 3230, 5)
    assert out["spare"] == 1051, f"spare math: {out}"
    # audit-aligned contract: the capacity spare must NEVER be zeroed by morning intake (the
    # dec31 defect) — but the operator's explicit daily intake cap IS consumption-aware:
    # 2000 cap minus 1500 admitted leaves 500, binding below the 1051 spare.
    assert out["target"] == 500, f"target must be min(spare, operator remaining), never zeroed by morning intake: {out}"
    conn.close()
