"""Server-side sessions, allowed-users list, and audit log helpers."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime

from app.outreach import OUTREACH_DB_PATH

DEFAULT_ALLOWED = {"stan@truckprovider.com"}


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(OUTREACH_DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_auth_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, email TEXT NOT NULL, created_at TEXT, expires_at INTEGER, revoked INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, email TEXT, action TEXT, detail TEXT, ip TEXT)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at)")
    conn.commit()


def now_iso() -> str:
    from app.clock import now_iso as _clock_now_iso
    return _clock_now_iso()


def create_session(conn: sqlite3.Connection, session_id: str, email: str, expiry: int) -> None:
    ensure_auth_schema(conn)
    conn.execute(
        "INSERT INTO sessions(id,email,created_at,expires_at,revoked) VALUES(?,?,?,?,0)",
        (session_id, email.lower(), now_iso(), expiry),
    )
    conn.commit()


def session_valid(conn: sqlite3.Connection, session_id: str, email: str) -> bool:
    try:
        ensure_auth_schema(conn)
        row = conn.execute("SELECT expires_at, revoked FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not row or row["revoked"]:
            return False
        return int(row["expires_at"]) >= int(time.time())
    except Exception:
        return False


def revoke_session(conn: sqlite3.Connection, session_id: str) -> None:
    ensure_auth_schema(conn)
    conn.execute("UPDATE sessions SET revoked=1 WHERE id=?", (session_id,))
    conn.commit()


def revoke_other_sessions(conn: sqlite3.Connection, email: str, keep_id: str) -> int:
    ensure_auth_schema(conn)
    cur = conn.execute("UPDATE sessions SET revoked=1 WHERE email=? AND id!=?", (email.lower(), keep_id))
    conn.commit()
    return cur.rowcount


def allowed_emails(conn: sqlite3.Connection) -> set[str]:
    try:
        row = conn.execute("SELECT value FROM settings WHERE key='allowed_users'").fetchone()
        raw = (row["value"] if row else "") or ""
        emails = {e.strip().lower() for e in raw.split(",") if e.strip()}
        if emails:
            return emails
    except Exception:
        pass
    return set(DEFAULT_ALLOWED)


def audit(conn: sqlite3.Connection, email: str, action: str, detail: str = "", ip: str = "") -> None:
    try:
        ensure_auth_schema(conn)
        conn.execute(
            "INSERT INTO audit_log(created_at,email,action,detail,ip) VALUES(?,?,?,?,?)",
            (now_iso(), (email or "").lower(), action, (detail or "")[:2000], ip or ""),
        )
        conn.commit()
    except Exception as exc:
        print(f"AUDIT LOG ERROR: {exc}", flush=True)
