"""Append-only permission ledger migration: pre-migration tables carrying
UNIQUE(contact,channel,purpose) are rebuilt without the constraint, history preserved."""
import sqlite3

from app.ses import _ensure_schema, permission_withdraw, permission_record, recipient_eligible


def _old_shape_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE recipient_permissions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact TEXT NOT NULL, channel TEXT NOT NULL DEFAULT 'email',
            purpose TEXT NOT NULL DEFAULT 'recruiting', status TEXT NOT NULL DEFAULT 'unknown',
            source TEXT NOT NULL DEFAULT '', proof_ref TEXT NOT NULL DEFAULT '',
            effective_ts TEXT NOT NULL DEFAULT '', expiry_ts TEXT NOT NULL DEFAULT '',
            withdrawn_ts TEXT NOT NULL DEFAULT '', withdrawal_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
            UNIQUE(contact, channel, purpose)
        )"""
    )
    conn.execute(
        "INSERT INTO recipient_permissions(contact,channel,purpose,status,source,created_at,updated_at) VALUES('legacy@example.invalid','email','recruiting','withdrawn','recipient','2026-01-01','2026-01-01')"
    )
    conn.commit()
    return conn


def test_migration_rebuilds_unique_constrainted_table():
    conn = _old_shape_db()
    _ensure_schema(conn)
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name='recipient_permissions'").fetchone()[0]
    assert "UNIQUE" not in ddl.upper()
    # legacy row preserved verbatim
    row = conn.execute("SELECT * FROM recipient_permissions WHERE contact='legacy@example.invalid'").fetchone()
    assert row is not None
    assert row["status"] == "withdrawn"


def test_migration_is_idempotent_on_new_shape():
    conn = _old_shape_db()
    _ensure_schema(conn)
    _ensure_schema(conn)  # second pass must not drop or duplicate anything
    n = conn.execute("SELECT count(*) c FROM recipient_permissions").fetchone()["c"]
    assert n == 1


def test_append_only_after_migration():
    conn = _old_shape_db()
    _ensure_schema(conn)
    permission_withdraw(conn, "multi@example.invalid", "email", "first", source="recipient")
    permission_withdraw(conn, "multi@example.invalid", "email", "second", source="complaint")
    conn.commit()
    n = conn.execute("SELECT count(*) c FROM recipient_permissions WHERE contact='multi@example.invalid'").fetchone()["c"]
    assert n == 2
    rec = permission_record(conn, "multi@example.invalid", "email", "recruiting")
    assert rec["withdrawal_reason"] == "second"
    assert recipient_eligible(conn, "multi@example.invalid", "email")[0] is False


def test_fresh_database_gets_append_only_shape():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_schema(conn)
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name='recipient_permissions'").fetchone()
    assert ddl is not None
    assert "UNIQUE" not in ddl[0].upper()
