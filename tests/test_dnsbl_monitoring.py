"""DNSBL blacklist monitoring regression tests (synthetic, deterministic, no network)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    sqlite3.connect(str(fdb)).close()

    import app.outreach as outreach
    import app.ses as ses
    import app.alerts as alerts

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    conn.commit()
    conn.close()

    # isolation: never touch real network/provider notifications
    monkeypatch.setattr(alerts, "fire_alert", lambda *a, **k: False)
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)
    monkeypatch.setattr(ses, "ses_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    return {"odb": odb, "ses": ses, "alerts": alerts}


def _db(env):
    c = env["ses"].connect()
    c.row_factory = sqlite3.Row
    return c


def _seed_domain(env, domain="bad.example", enabled=1):
    conn = _db(env)
    conn.execute(
        "INSERT INTO sender_accounts(sender_email,sender_name,provider,enabled,daily_limit,created_at) VALUES(?,?,?,?,?,?)",
        (f"a@{domain}", "A", "ses", enabled, 100, "2026-01-01 00:00:00"),
    )
    conn.commit()
    conn.close()


def test_blacklisted_domain_surfaces_in_health_output(env, monkeypatch):
    ses = env["ses"]
    _seed_domain(env, "bad.example")

    def fake_dnsbl(domain, zone):
        return domain == "bad.example" and zone == "dbl.spamhaus.org"
    monkeypatch.setattr(ses, "dnsbl_check", fake_dnsbl)

    result = ses.check_blacklists()
    assert result["any_listed"] is True
    row = next(r for r in result["results"] if r["domain"] == "bad.example")
    assert row["listed_on"] == ["dbl.spamhaus.org"]

    summary = ses.ses_analytics("30d")
    dom = next(d for d in summary["per_domain"] if d["domain"] == "bad.example")
    assert dom["blacklisted_on"] == ["dbl.spamhaus.org"]


def test_clearing_blacklist_removes_from_health_output(env, monkeypatch):
    ses = env["ses"]
    _seed_domain(env, "cleanme.example")

    state = {"listed": True}
    monkeypatch.setattr(ses, "dnsbl_check", lambda domain, zone: state["listed"] and zone == "multi.surbl.org")

    first = ses.check_blacklists()
    assert first["any_listed"] is True
    dom = next(d for d in ses.ses_analytics("30d")["per_domain"] if d["domain"] == "cleanme.example")
    assert dom["blacklisted_on"] == ["multi.surbl.org"]

    # clear listing and re-check
    state["listed"] = False
    second = ses.check_blacklists()
    assert second["any_listed"] is False
    assert next(r for r in second["results"] if r["domain"] == "cleanme.example")["listed_on"] == []

    dom2 = next(d for d in ses.ses_analytics("30d")["per_domain"] if d["domain"] == "cleanme.example")
    assert dom2["blacklisted_on"] == []


def test_check_results_cached_persisted(env, monkeypatch):
    ses = env["ses"]
    _seed_domain(env, "persist.example")

    calls = []
    def fake_dnsbl(domain, zone):
        calls.append((domain, zone))
        return zone == "multi.uribl.com"
    monkeypatch.setattr(ses, "dnsbl_check", fake_dnsbl)

    res = ses.check_blacklists()
    assert res["results"][0]["listed_on"] == ["multi.uribl.com"]
    assert len(calls) == len(ses.BLACKLISTS)  # checked each configured zone

    conn = _db(env)
    rows = conn.execute(
        "SELECT domain, list_name, listed, checked_at FROM blacklist_checks WHERE domain=? ORDER BY list_name",
        ("persist.example",),
    ).fetchall()
    conn.close()
    assert [(r["domain"], r["list_name"], r["listed"]) for r in rows] == [
        ("persist.example", "dbl.spamhaus.org", 0),
        ("persist.example", "multi.surbl.org", 0),
        ("persist.example", "multi.uribl.com", 1),
    ]
    assert all(r["checked_at"] for r in rows)

    # persisted result remains visible in health output without re-running check
    dom = next(d for d in ses.ses_analytics("30d")["per_domain"] if d["domain"] == "persist.example")
    assert dom["blacklisted_on"] == ["multi.uribl.com"]


def test_maybe_check_blacklists_runs_once_per_day_and_notifies_once(env, monkeypatch):
    ses = env["ses"]
    _seed_domain(env, "notify.example")

    monkeypatch.setattr(ses, "dnsbl_check", lambda domain, zone: zone == "dbl.spamhaus.org")
    notifications = []
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: notifications.append(a) or True)

    # force the daily gate: hour==12 and no stamp yet
    class FakeDT:
        @classmethod
        def utcnow(cls):
            return datetime(2026, 3, 17, 12, 0, 0)
    class FakeDate:
        @classmethod
        def today(cls):
            from datetime import date
            return date(2026, 3, 17)
    import app.ses as ses_mod
    monkeypatch.setattr(ses_mod, "datetime", FakeDT)
    # maybe_check_blacklists uses date.today() (module global) and datetime.utcnow
    import datetime as dtmod
    real_datetime = dtmod.datetime
    real_date = dtmod.date
    class _DT(real_datetime):
        @classmethod
        def utcnow(cls):
            return real_datetime(2026, 3, 17, 12, 0, 0)
    class _D(real_date):
        @classmethod
        def today(cls):
            return real_date(2026, 3, 17)
    monkeypatch.setattr(ses_mod, "datetime", _DT)
    monkeypatch.setattr(ses_mod, "date", _D)

    ses.maybe_check_blacklists()
    assert len(notifications) == 1
    conn = _db(env)
    stamp = conn.execute("SELECT value FROM settings WHERE key='last_blacklist_check'").fetchone()["value"]
    conn.close()
    assert stamp == "2026-03-17"

    # second call same day: no second check/notification
    ses.maybe_check_blacklists()
    assert len(notifications) == 1
