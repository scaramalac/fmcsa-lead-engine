"""Operating-boundary evidence: additive versioned migrations — repeated application,
upgrade from the previous schema, and preservation of opt-outs/holds across rollback.
All in disposable databases."""
import sqlite3

import pytest

import app.ses as ses
import app.outreach as outreach


def _old_schema_db(tmp_path):
    """Simulate the pre-release-verification schema: core tables WITHOUT the new columns/tables."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("""CREATE TABLE send_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT,
        recipient TEXT, subject TEXT, body TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER DEFAULT 0, scheduled_at TEXT, status TEXT DEFAULT 'pending',
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT)""")
    conn.execute("""CREATE TABLE sent_messages(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT,
        recipient TEXT, subject TEXT, body TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER, provider_message_id TEXT, status TEXT, error TEXT, created_at TEXT)""")
    conn.execute("CREATE TABLE outreach_leads(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT UNIQUE, status TEXT)")
    conn.execute("CREATE TABLE blocklist(id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT UNIQUE, kind TEXT, reason TEXT, created_at TEXT)")
    # pre-existing suppression + hold that must survive any migration/rollback cycle
    conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('optout@x.com','email','unsubscribe','2026-12-01')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('status_hold_active','legacy hold','2026-12-01')")
    conn.commit()
    conn.close()
    return db


def test_repeated_migration_is_idempotent(tmp_path, monkeypatch):
    db = _old_schema_db(tmp_path)
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db, raising=False)
    for _ in range(3):
        conn = ses.connect()
        ses._ensure_schema(conn)
        conn.close()
    # third pass as clean as the first — no duplicate-column or table errors surfaced
    conn = ses.connect()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    for required in ("send_attempts", "recipient_permissions", "opportunity_events", "recruiting_facts"):
        assert required in tables, f"migration missing {required}"


def test_optouts_and_holds_survive_upgrade(tmp_path, monkeypatch):
    db = _old_schema_db(tmp_path)
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db, raising=False)
    conn = ses.connect()
    ses._ensure_schema(conn)
    row = conn.execute("SELECT value, reason FROM blocklist WHERE value='optout@x.com'").fetchone()
    hold = conn.execute("SELECT value FROM settings WHERE key='status_hold_active'").fetchone()
    conn.close()
    assert row and row[1] == "unsubscribe", "opt-out lost in migration"
    assert hold and hold[0] == "legacy hold", "operator hold lost in migration"


def test_new_tables_accept_records_after_upgrade(tmp_path, monkeypatch):
    """The upgraded schema is fully functional: permission ledger writes land and read back."""
    db = _old_schema_db(tmp_path)
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db, raising=False)
    conn = ses.connect()
    ses._ensure_schema(conn)
    ses.permission_withdraw(conn, "w@x.com", "email", "test withdrawal")
    conn.commit()
    rec = ses.permission_record(conn, "w@x.com", "email")
    conn.close()
    assert rec and rec["status"] == "withdrawn"


def test_rollback_preserves_suppressions(tmp_path, monkeypatch):
    """Rollback simulation: additive-only migrations mean a code rollback never requires a
    schema rollback — new tables are inert to old code, and suppression data is untouched."""
    db = _old_schema_db(tmp_path)
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db, raising=False)
    conn = ses.connect()
    ses._ensure_schema(conn)
    conn.close()
    # 'rolled back' old-code view: the core tables carry exactly what they carried before
    conn = sqlite3.connect(str(db))
    n = conn.execute("SELECT count(*) FROM blocklist WHERE value='optout@x.com'").fetchone()[0]
    conn.close()
    assert n == 1, "suppression record lost across rollback boundary"
