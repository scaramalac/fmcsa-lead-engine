"""Perf panel per-sender deliverability breakdown — placement is a per-domain
property and the aggregate hides it (Dec 31 deliverability analysis)."""
import sqlite3
import pytest
from test_lifecycle_e2e import env  # noqa: F401  (fixture module pattern)
import app.ses as ses_mod


def _mk_sender(conn, email, wid=None):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sender_accounts)")}
    base_cols = "label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled"
    base_vals = ("t", email, "T", 2000, 1, "2026-01-01", 0)
    if "workspace_id" in cols and wid is not None:
        cur = conn.execute(
            f"INSERT INTO sender_accounts({base_cols},workspace_id,app_password) VALUES(?,?,?,?,?,?,?,?,?)",
            (*base_vals, wid, "x"),
        )
    elif "app_password" in cols:
        cur = conn.execute(
            f"INSERT INTO sender_accounts({base_cols},app_password) VALUES(?,?,?,?,?,?,?,?)",
            (*base_vals, "x"),
        )
    else:
        cur = conn.execute(
            f"INSERT INTO sender_accounts({base_cols}) VALUES(?,?,?,?,?,?,?)", base_vals
        )
    return cur.lastrowid


def _mk_sent(conn, sender_id, idx, opened=False, bounced=False, bot=False):
    conn.execute(
        """INSERT INTO sent_messages(sender_account_id,recipient,subject,body,status,created_at,
                                     opened_at,bounced_at,bot_open,dot_number)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            sender_id, f"r{idx}@x.com", "s", "b", "sent", "2026-12-20T10:00:00Z",
            "2026-12-20T12:00:00Z" if opened else None,
            "2026-12-20T12:00:00Z" if bounced else None,
            1 if bot else 0, f"D{idx}",
        ),
    )


def test_senders_breakdown_present_and_per_sender(env):
    conn = env["ses"].connect()
    conn.row_factory = sqlite3.Row
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sender_accounts)")}
    if "workspace_id" not in cols:
        try:
            conn.execute("ALTER TABLE sender_accounts ADD COLUMN workspace_id INTEGER")
        except Exception:
            pass
    try:
        conn.execute("ALTER TABLE sent_messages ADD COLUMN bot_open INTEGER")
    except Exception:
        pass
    s1 = _mk_sender(conn, "a@dom1.com", 1)
    s2 = _mk_sender(conn, "b@dom2.com", 1)
    for i in range(10):
        _mk_sent(conn, s1, i, opened=(i < 4))
        _mk_sent(conn, s2, 100 + i, opened=(i == 0), bounced=(i >= 8))
    conn.commit()
    conn.close()

    out = ses_mod.analytics_trend(days=7, workspace="", campaign="")
    senders = {s["email"]: s for s in out["senders"]}
    assert "a@dom1.com" in senders and "b@dom2.com" in senders
    a, b = senders["a@dom1.com"], senders["b@dom2.com"]
    assert a["sent"] == 10 and a["open_rate"] == 40.0
    assert b["sent"] == 10 and b["open_rate"] == 10.0 and b["bounce_rate"] == 20.0
    # the breakdown must expose the divergence the aggregate hides:
    assert a["open_rate"] != b["open_rate"]


def test_bot_opens_excluded(env):
    conn = env["ses"].connect()
    conn.row_factory = sqlite3.Row
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sender_accounts)")}
    if "workspace_id" not in cols:
        try:
            conn.execute("ALTER TABLE sender_accounts ADD COLUMN workspace_id INTEGER")
        except Exception:
            pass
    try:
        conn.execute("ALTER TABLE sent_messages ADD COLUMN bot_open INTEGER")
    except Exception:
        pass
    s1 = _mk_sender(conn, "c@dom3.com", 1)
    for i in range(4):
        _mk_sent(conn, s1, 200 + i, opened=True, bot=(i < 3))
    conn.commit()
    conn.close()
    out = ses_mod.analytics_trend(days=7, workspace="", campaign="")
    senders = {s["email"]: s for s in out["senders"]}
    # 1 human open out of 4 sends = 25%, bot opens excluded
    assert senders["c@dom3.com"]["open_rate"] == 25.0
