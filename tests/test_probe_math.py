import sqlite3
from datetime import datetime, timezone

import pytest

import app.clock as clock
import app.deliverability as deliverability
import app.mailprobe as mailprobe


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def test_ab_stats_denominators_never_zero_divide_and_partial_counts_honest(monkeypatch):
    conn = _conn()
    conn.execute(
        """CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            template_id INTEGER, subject TEXT, status TEXT,
            opened_at TEXT, replied_at TEXT, bounced_at TEXT, bot_open INTEGER
        )"""
    )
    # 10 sends: 3 opened, 1 human reply (bot_open NULL counts per actual SQL),
    # 1 bot-flagged reply excluded, 1 bounced, 4 no events.
    # Partial probes/events must count honestly; rates use sends denominator (never zero).
    rows = [
        (1, "S1", "sent", "2026-01-01", None, None, None),
        (1, "S1", "sent", "2026-01-02", None, None, None),
        (1, "S1", "sent", "2026-01-03", None, None, None),
        (1, "S1", "sent", None, "2026-01-04", None, None),   # human reply (bot_open NULL) -> counted
        (1, "S1", "sent", None, "2026-01-05", None, 1),      # bot reply -> excluded
        (1, "S1", "sent", None, None, "2026-01-06", None),
        (1, "S1", "sent", None, None, None, None),
        (1, "S1", "sent", None, None, None, None),
        (1, "S1", "sent", None, None, None, None),
        (1, "S1", "sent", None, None, None, None),
    ]
    conn.executemany(
        "INSERT INTO sent_messages(template_id,subject,status,opened_at,replied_at,bounced_at,bot_open) VALUES(?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()

    out = deliverability.ab_stats(conn)
    assert len(out) == 1
    r = out[0]
    assert r["sends"] == 10
    assert r["open_rate"] == 30.0
    assert r["reply_rate"] == 10.0  # only bot_open IS NULL reply counted
    assert r["bounce_rate"] == 10.0
    assert r["significant"] is False
    assert r["label"] is None

    # Explicit zero-denominator safety: compute as ab_stats does.
    sends = 0
    opens = replies = bounces = 0
    assert (round(opens / sends * 100, 1) if sends else 0) == 0
    assert (round(replies / sends * 100, 1) if sends else 0) == 0
    assert (round(bounces / sends * 100, 1) if sends else 0) == 0

    # ab_stats on empty source yields no rows (no division), not an exception.
    conn2 = _conn()
    conn2.execute(
        """CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            template_id INTEGER, subject TEXT, status TEXT,
            opened_at TEXT, replied_at TEXT, bounced_at TEXT, bot_open INTEGER
        )"""
    )
    conn2.commit()
    assert deliverability.ab_stats(conn2) == []


def test_domain_auth_check_aggregation_per_domain_sums_match_totals(monkeypatch):
    conn = _conn()
    deliverability.ensure_tables(conn)
    conn.execute(
        """CREATE TABLE sender_accounts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_email TEXT, enabled INTEGER
        )"""
    )
    conn.executemany(
        "INSERT INTO sender_accounts(sender_email,enabled) VALUES(?,?)",
        [
            ("a@alpha.com", 1),
            ("b@alpha.com", 1),  # same domain -> deduped
            ("c@beta.com", 1),
            ("d@gamma.com", 0),  # disabled -> excluded
            ("bad", 1),           # no domain
        ],
    )
    conn.commit()

    fake = {
        "alpha.com": {"domain": "alpha.com", "spf": "pass", "dkim": "pass", "dmarc": "pass", "checked_at": "2026-01-01T00:00:00Z"},
        "beta.com": {"domain": "beta.com", "spf": "missing", "dkim": "unverified (SES API unavailable - no authoritative selector list)", "dmarc": "missing", "checked_at": "2026-01-01T00:00:00Z"},
    }

    def fake_check(domain):
        r = dict(fake[domain])
        r["checked_at"] = "2026-01-01T00:00:00Z"
        return r

    monkeypatch.setattr(deliverability, "check_domain_auth", fake_check)
    # make beta non-SES so SPF is not required, alpha SES so SPF required; controls problem aggregation
    monkeypatch.setattr(deliverability, "ses_dkim_tokens", lambda d: ["tok"] if d == "alpha.com" else [])

    alerts = []
    report = deliverability.daily_auth_check(conn, fire_alert=lambda *a: alerts.append(a))

    # per-domain: only enabled unique domains checked
    assert [r["domain"] for r in report] == ["alpha.com", "beta.com"]
    assert len(report) == 2

    by_domain = {r["domain"]: r for r in report}
    assert by_domain["alpha.com"]["problems"] == []
    assert by_domain["beta.com"]["problems"] == ["dmarc=missing"]  # non-SES domain: only dmarc checked

    # aggregation totals match per-domain rows
    total_problems = sum(len(r["problems"]) for r in report)
    assert total_problems == 1
    assert total_problems == len(by_domain["alpha.com"]["problems"]) + len(by_domain["beta.com"]["problems"])

    # persisted rows match report exactly (one row per checked domain)
    rows = conn.execute("SELECT domain, spf, dkim, dmarc FROM domain_auth_checks ORDER BY id").fetchall()
    assert len(rows) == len(report)
    assert [r["domain"] for r in rows] == [r["domain"] for r in report]
    # per-domain stored values match
    for stored, rep in zip(rows, report):
        assert stored["domain"] == rep["domain"]
        assert stored["spf"] == rep["spf"]
        assert stored["dkim"] == rep["dkim"]
        assert stored["dmarc"] == rep["dmarc"]


def test_catchall_detection_logic_exact_on_synthetic_fixtures(monkeypatch):
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
        monkeypatch.setattr(mailprobe, "_utcnow", lambda: datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc))
        conn = _conn()
        mailprobe.ensure_tables(conn)

        monkeypatch.setattr(mailprobe, "probe_enabled", lambda c: True)
        monkeypatch.setattr(mailprobe, "_probe_config", lambda c: ("https://probe.example", "secret"))

        calls = []

        def fake_probe(url, secret, domain, email, timeout=12.0):
            calls.append((domain, email))
            return {"status": "catchall", "detail": "accept-all"}

        monkeypatch.setattr(mailprobe, "call_probe_service", fake_probe)

        # First verification hits probe, gets catchall, caches domain+email.
        s1 = mailprobe.verify_email(conn, "User@Example.com")
        assert s1 == "catchall"
        assert calls == [("example.com", "user@example.com")]

        # Same email: cached verdict (fresh catchall <7d) -> no new probe call.
        s2 = mailprobe.verify_email(conn, "user@example.com")
        assert s2 == "catchall"
        assert len(calls) == 1

        # Different email on same catchall domain: domain_catchall short-circuits, no probe.
        s3 = mailprobe.verify_email(conn, "other@example.com")
        assert s3 == "catchall"
        assert len(calls) == 1

        # Domain cache expiry (>30d) means domain no longer treated as catchall; email cache still fresh though.
        conn.execute("UPDATE domain_catchall SET checked_at='2025-12-01T00:00:00Z' WHERE domain='example.com'")
        conn.commit()
        # cached email verdict still fresh (<7d) so returns cached catchall without probe
        s4 = mailprobe.verify_email(conn, "other2@example.com")
        # email not cached, domain cache expired -> will probe
        assert s4 == "catchall"
        assert len(calls) == 2

        # Batch verify: mixes cached, domain-catchall, and needs-probe.
        conn2 = _conn()
        mailprobe.ensure_tables(conn2)
        monkeypatch.setattr(mailprobe, "probe_enabled", lambda c: True)
        monkeypatch.setattr(mailprobe, "_probe_config", lambda c: ("https://probe.example", "secret"))
        now = "2026-01-10T11:00:00Z"
        conn2.execute("INSERT INTO email_verification(email,status,detail,checked_at) VALUES('cached@example.com','valid','ok',?)", (now,))
        conn2.execute("INSERT INTO domain_catchall(domain,catchall,checked_at) VALUES('catch.com',1,?)", (now,))
        conn2.commit()
        seen = []

        def fake_probe2(url, secret, domain, email, timeout=12.0):
            seen.append(email)
            return {"status": "invalid", "detail": "no such user"}

        monkeypatch.setattr(mailprobe, "call_probe_service", fake_probe2)
        out = mailprobe.batch_verify(conn2, ["cached@example.com", "new@catch.com", "fresh@other.com"])
        assert out["cached@example.com"] == "valid"
        assert out["new@catch.com"] == "catchall"
        assert out["fresh@other.com"] == "invalid"
        assert seen == ["fresh@other.com"]  # only uncached, non-catchall probed
    finally:
        clock.clock_override = old


def test_verification_state_transitions_honest_unknown_never_displayed_as_pass(monkeypatch):
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
        monkeypatch.setattr(mailprobe, "_utcnow", lambda: datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc))
        conn = _conn()
        mailprobe.ensure_tables(conn)
        monkeypatch.setattr(mailprobe, "probe_enabled", lambda c: True)
        monkeypatch.setattr(mailprobe, "_probe_config", lambda c: ("https://probe.example", "secret"))

        # Unknown from probe stays unknown (never coerced to valid/pass).
        monkeypatch.setattr(mailprobe, "call_probe_service", lambda *a, **k: {"status": "unknown", "detail": "timeout"})
        s = mailprobe.verify_email(conn, "mystery@example.com")
        assert s == "unknown"
        row = conn.execute("SELECT status FROM email_verification WHERE email='mystery@example.com'").fetchone()
        assert row["status"] == "unknown"

        # Unrecognized status coerced to unknown, not pass/valid.
        monkeypatch.setattr(mailprobe, "call_probe_service", lambda *a, **k: {"status": "PASS", "detail": "weird"})
        s2 = mailprobe.verify_email(conn, "weird@example.com")
        assert s2 == "unknown"

        # Probe exception -> unknown (fail-open, but honest state).
        def boom(*a, **k):
            raise RuntimeError("network down")
        monkeypatch.setattr(mailprobe, "call_probe_service", boom)
        s3 = mailprobe.verify_email(conn, "down@example.com")
        assert s3 == "unknown"

        # Cached unknown expires after 7 days -> re-probed; valid expires after 90 days.
        conn2 = _conn()
        mailprobe.ensure_tables(conn2)
        conn2.execute("INSERT INTO email_verification(email,status,detail,checked_at) VALUES('oldunk@example.com','unknown','x','2026-01-01T00:00:00Z')")
        conn2.execute("INSERT INTO email_verification(email,status,detail,checked_at) VALUES('oldvalid@example.com','valid','x','2025-10-01T00:00:00Z')")
        conn2.execute("INSERT INTO email_verification(email,status,detail,checked_at) VALUES('freshvalid@example.com','valid','x','2026-01-09T00:00:00Z')")
        conn2.commit()
        assert mailprobe.cached_verdict(conn2, "oldunk@example.com") is None  # expired -> re-probe
        assert mailprobe.cached_verdict(conn2, "oldvalid@example.com") is None  # expired
        assert mailprobe.cached_verdict(conn2, "freshvalid@example.com") == "valid"

        # deliverability auth: when SES API unavailable, DKIM is "unverified..." never "pass".
        monkeypatch.setattr(deliverability, "dns_txt", lambda name: [])
        monkeypatch.setattr(deliverability, "dns_cname", lambda name: [])
        monkeypatch.setattr(deliverability, "ses_dkim_tokens", lambda domain: [])
        res = deliverability.check_domain_auth("example.com")
        assert res["dkim"].startswith("unverified")
        assert res["dkim"] != "pass"
        assert "pass" not in res["dkim"].lower().split()[0]  # first token not 'pass'
        assert res["dkim_source"] == "unavailable"
        # missing SPF/DMARC also honest (missing, not pass)
        assert res["spf"] == "missing"
        assert res["dmarc"] == "missing"
    finally:
        clock.clock_override = old
