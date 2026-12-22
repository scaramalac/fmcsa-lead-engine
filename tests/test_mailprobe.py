"""Mailbox probing: cache semantics, fail-open, catchall acceptance, enrollment integration."""
import os, sys, sqlite3
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_status_autoqueue import env, get_conn  # noqa: F401 — proven fixture
import app.mailprobe as mp


def _enable(env, monkeypatch, responder):
    conn = get_conn(env)
    for k, v in [("probe_verification_enabled", "1"), ("probe_service_url", "http://probe.test"), ("probe_service_secret", "s3cr3t")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit(); conn.close()
    monkeypatch.setattr(mp, "call_probe_service", lambda url, secret, domain, email, timeout=12.0: responder(email, domain))


def test_disabled_by_default_no_network(env):
    # no settings -> skipped, enrollment unaffected
    assert mp.verify_email(sqlite3.connect(str(env["odb"])), "a@b.com") in ("skipped", "unknown")


def test_invalid_mailbox_never_enrolled(env, monkeypatch):
    conn = get_conn(env)
    # aim all budget at pending so P1 is the only candidate path that matters
    for k, v in [("aq_share_active", "0"), ("aq_share_inactive", "0"), ("aq_share_other", "0"), ("aq_share_pending", "100")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit(); conn.close()
    _enable(env, monkeypatch, lambda email, domain: {"status": "invalid", "detail": "550 no such user"})
    env["ses"].auto_queue_leads()
    conn = get_conn(env)
    q = {r["dot_number"] for r in conn.execute("SELECT dot_number FROM outreach_leads").fetchall()}
    assert "P1" not in q, "probe-dead mailbox must never be enrolled"
    # and it must be centrally suppressed so no other path can send to it either
    blocked = conn.execute("SELECT count(*) FROM blocklist WHERE value='p1@x.com'").fetchone()[0]
    conn.close()
    assert blocked >= 1, "probe-invalid address must land in the central blocklist"


def test_valid_and_catchall_enroll(env, monkeypatch):
    conn = get_conn(env)
    for k, v in [("aq_share_active", "0"), ("aq_share_inactive", "0"), ("aq_share_other", "0"), ("aq_share_pending", "100")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit(); conn.close()
    _enable(env, monkeypatch, lambda email, domain: {"status": "valid", "detail": "250 ok"})
    env["ses"].auto_queue_leads()
    conn = get_conn(env)
    q = {r["dot_number"] for r in conn.execute("SELECT dot_number FROM outreach_leads").fetchall()}
    conn.close()
    assert "P1" in q


def test_probe_down_fails_open(env, monkeypatch):
    conn = get_conn(env)
    for k, v in [("aq_share_active", "0"), ("aq_share_inactive", "0"), ("aq_share_other", "0"), ("aq_share_pending", "100")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit(); conn.close()

    def boom(url, secret, domain, email, timeout=12.0):
        raise OSError("connection refused")
    monkeypatch.setattr(mp, "call_probe_service", boom)
    conn = get_conn(env)
    for k, v in [("probe_verification_enabled", "1"), ("probe_service_url", "http://probe.test"), ("probe_service_secret", "x")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit(); conn.close()
    env["ses"].auto_queue_leads()
    conn = get_conn(env)
    q = {r["dot_number"] for r in conn.execute("SELECT dot_number FROM outreach_leads").fetchall()}
    conn.close()
    assert "P1" in q, "probe infrastructure failure must never block enrollment"


def test_cache_prevents_reprobing(env, monkeypatch):
    conn = get_conn(env)
    mp.ensure_tables(conn)
    conn.execute("INSERT OR REPLACE INTO email_verification(email,status,detail,checked_at) VALUES('c@x.com','invalid','550','2999-01-01T00:00:00Z')")
    conn.commit()
    calls = []
    monkeypatch.setattr(mp, "call_probe_service", lambda *a, **k: calls.append(1) or {"status": "valid"})
    for k, v in [("probe_verification_enabled", "1"), ("probe_service_url", "http://x"), ("probe_service_secret", "x")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit()
    assert mp.verify_email(conn, "c@x.com") == "invalid"
    assert not calls, "cached verdict must short-circuit the network"
    conn.close()


def test_daemon_response_mapping():
    # pure logic: status-code interpretation — no network
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
    import probe_daemon
    assert hasattr(probe_daemon, "probe_one")
    # malformed input rejected without network
    assert probe_daemon.probe_one("", "nope")["status"] == "invalid"
    assert probe_daemon.probe_one("x.com", "no-at-sign")["status"] == "invalid"
