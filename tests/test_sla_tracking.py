"""SLA / speed-to-lead tracking (spec phase 13)."""
import sqlite3
from app.ses import connect, _ensure_schema


def test_responded_at_columns_exist():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # minimal schema bootstrap then ensure migrations apply idempotently
    conn.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, sender TEXT, created_at TEXT, classification TEXT)")
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY)")
    _ensure_schema(conn)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(replies)").fetchall()]
    assert "responded_at" in cols
    assert "worked_at" in cols
    # idempotent — second run must not raise
    _ensure_schema(conn)
    conn.close()
