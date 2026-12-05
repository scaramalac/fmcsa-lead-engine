"""Server-side sessions, allowed-users list, and audit log."""
import os
import sqlite3
import time
import pytest

os.environ.setdefault("GOOGLE_SESSION_SECRET", "test-secret-for-pytest")

from app import authx


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(authx, "OUTREACH_DB_PATH", db)
    c = authx.connect()
    c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    c.commit()
    yield c
    c.close()


def test_default_allowlist(conn):
    assert "stan@truckprovider.com" in authx.allowed_emails(conn)
    assert "other@truckprovider.com" not in authx.allowed_emails(conn)


def test_custom_allowlist(conn):
    conn.execute("INSERT INTO settings(key,value) VALUES('allowed_users','a@truckprovider.com, b@truckprovider.com')")
    conn.commit()
    assert authx.allowed_emails(conn) == {"a@truckprovider.com", "b@truckprovider.com"}


def test_session_lifecycle(conn):
    exp = int(time.time()) + 3600
    authx.create_session(conn, "sid1", "stan@truckprovider.com", exp)
    assert authx.session_valid(conn, "sid1", "stan@truckprovider.com")
    authx.revoke_session(conn, "sid1")
    assert not authx.session_valid(conn, "sid1", "stan@truckprovider.com")


def test_expired_session_invalid(conn):
    authx.create_session(conn, "sid2", "stan@truckprovider.com", int(time.time()) - 10)
    assert not authx.session_valid(conn, "sid2", "stan@truckprovider.com")


def test_revoke_others_keeps_current(conn):
    exp = int(time.time()) + 3600
    for sid in ("a", "b", "c"):
        authx.create_session(conn, sid, "stan@truckprovider.com", exp)
    n = authx.revoke_other_sessions(conn, "stan@truckprovider.com", "b")
    assert n == 2
    assert authx.session_valid(conn, "b", "stan@truckprovider.com")
    assert not authx.session_valid(conn, "a", "stan@truckprovider.com")


def test_audit_log_appends(conn):
    authx.audit(conn, "stan@truckprovider.com", "login", "detail", "1.2.3.4")
    rows = conn.execute("SELECT * FROM audit_log").fetchall()
    assert len(rows) == 1
    assert rows[0]["action"] == "login"
    assert rows[0]["email"] == "stan@truckprovider.com"


def test_cookie_roundtrip():
    from app.google_auth import sign_session, decode_cookie
    raw = sign_session("stan@truckprovider.com", "sid123", int(time.time()) + 100)
    dec = decode_cookie(raw)
    assert dec is not None
    assert dec[0] == "stan@truckprovider.com"
    assert dec[1] == "sid123"
    assert decode_cookie(raw + "tampered") is None
    assert decode_cookie("") is None


def test_no_secret_raises(monkeypatch):
    monkeypatch.delenv("GOOGLE_SESSION_SECRET", raising=False)
    from app.google_auth import _session_secret
    with pytest.raises(RuntimeError):
        _session_secret()
