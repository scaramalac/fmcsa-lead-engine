"""QWEN-079: placement / inbox-placement probe math proofs.

Pins ACTUAL behavior in app/ses.py:
- placement rate denominators never zero-divide (summary/report math on empty/zero windows).
- probe aggregation per-domain sums match total counts.
- warmup effective-capacity math exact (effective_daily_cap / effective_daily_capacity).

Synthetic only, no network.
"""
import sqlite3
from datetime import date, datetime, timezone

from app import ses


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _seed_placement_schema(conn):
    conn.executescript(
        """
        CREATE TABLE placement_probes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE,
            sender_account_id INTEGER,
            sender_email TEXT,
            probe_inbox TEXT,
            sent_at TEXT,
            result TEXT DEFAULT 'pending',
            folder TEXT DEFAULT '',
            checked_at TEXT
        );
        CREATE TABLE sender_accounts(
            id INTEGER PRIMARY KEY,
            sender_email TEXT,
            enabled INTEGER DEFAULT 1,
            provider TEXT,
            workspace_id INTEGER,
            daily_limit INTEGER DEFAULT 40,
            warmup_enabled INTEGER DEFAULT 0,
            ramp_start TEXT,
            created_at TEXT
        );
        """
    )


def test_placement_summary_empty_no_divide_by_zero():
    conn = _db()
    _seed_placement_schema(conn)
    conn.commit()

    out = ses.placement_summary(conn, workspace_param="")
    assert out["counts"] == {}
    assert out["recent"] == []
    assert out["by_domain"] == []

    # rate math as used in daily report: only computed when denominator > 0
    counts = out["counts"]
    inbox_n = int(counts.get("inbox", 0) or 0)
    spam_n = int(counts.get("spam", 0) or 0)
    denom = inbox_n + spam_n
    rate = round(100.0 * inbox_n / denom) if denom else 0
    assert denom == 0
    assert rate == 0


def test_placement_summary_zero_inbox_spam_denom_safe():
    conn = _db()
    _seed_placement_schema(conn)
    # only pending/lost rows -> inbox+spam denominator is zero
    conn.execute(
        "INSERT INTO placement_probes(token,sender_account_id,sender_email,probe_inbox,sent_at,result) VALUES('t1',1,'a@x.com','p@in.com','2026-01-01T00:00:00Z','pending')"
    )
    conn.execute(
        "INSERT INTO placement_probes(token,sender_account_id,sender_email,probe_inbox,sent_at,result) VALUES('t2',1,'a@x.com','p@in.com','2026-01-02T00:00:00Z','lost')"
    )
    conn.commit()

    out = ses.placement_summary(conn, workspace_param="")
    assert out["counts"] == {"pending": 1, "lost": 1}
    inbox_n = int(out["counts"].get("inbox", 0) or 0)
    spam_n = int(out["counts"].get("spam", 0) or 0)
    denom = inbox_n + spam_n
    rate = round(100.0 * inbox_n / denom) if denom else 0
    assert denom == 0
    assert rate == 0
    # per-domain still aggregates without divide-by-zero
    assert len(out["by_domain"]) == 1
    row = out["by_domain"][0]
    assert row["domain"] == "x.com"
    assert int(row["inbox_n"]) == 0
    assert int(row["spam_n"]) == 0
    assert int(row["pending_n"]) == 1


def test_probe_aggregation_per_domain_sums_match_total():
    conn = _db()
    _seed_placement_schema(conn)
    # domain a.com: 2 inbox, 1 spam, 1 pending
    rows = [
        ("a1", "s@a.com", "2026-01-01T00:00:00Z", "inbox"),
        ("a2", "s@a.com", "2026-01-02T00:00:00Z", "inbox"),
        ("a3", "s@a.com", "2026-01-03T00:00:00Z", "spam"),
        ("a4", "s@a.com", "2026-01-04T00:00:00Z", "pending"),
        # domain b.com: 1 inbox, 2 spam
        ("b1", "t@b.com", "2026-01-01T00:00:00Z", "inbox"),
        ("b2", "t@b.com", "2026-01-02T00:00:00Z", "spam"),
        ("b3", "t@b.com", "2026-01-03T00:00:00Z", "spam"),
        # domain c.com: 1 lost (not in inbox/spam/pending by_domain columns but in counts total)
        ("c1", "u@c.com", "2026-01-05T00:00:00Z", "lost"),
    ]
    for token, sender, sent_at, result in rows:
        conn.execute(
            "INSERT INTO placement_probes(token,sender_email,probe_inbox,sent_at,result) VALUES(?,?,?,?,?)",
            (token, sender, "p@in.com", sent_at, result),
        )
    conn.commit()

    out = ses.placement_summary(conn, workspace_param="")
    by_domain = out["by_domain"]
    counts = out["counts"]

    # per-domain sums match totals for each tracked result category
    assert sum(int(r["inbox_n"]) for r in by_domain) == int(counts.get("inbox", 0))
    assert sum(int(r["spam_n"]) for r in by_domain) == int(counts.get("spam", 0))
    assert sum(int(r["pending_n"]) for r in by_domain) == int(counts.get("pending", 0))

    # explicit totals
    assert counts["inbox"] == 3
    assert counts["spam"] == 3
    assert counts["pending"] == 1
    assert counts["lost"] == 1
    assert sum(counts.values()) == len(rows)

    # per-domain exactness
    dom = {r["domain"]: r for r in by_domain}
    assert (int(dom["a.com"]["inbox_n"]), int(dom["a.com"]["spam_n"]), int(dom["a.com"]["pending_n"])) == (2, 1, 1)
    assert (int(dom["b.com"]["inbox_n"]), int(dom["b.com"]["spam_n"]), int(dom["b.com"]["pending_n"])) == (1, 2, 0)
    assert (int(dom["c.com"]["inbox_n"]), int(dom["c.com"]["spam_n"]), int(dom["c.com"]["pending_n"])) == (0, 0, 0)


def test_warmup_effective_cap_math_exact(monkeypatch):
    # Fix "today" used by effective_daily_cap (imports now_utc inside function).
    import app.clock as clock

    class _FixedDT(datetime):
        pass

    fixed_now = datetime(2026, 1, 11, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed_now)

    # warmup disabled -> raw limit
    assert ses.effective_daily_cap({"daily_limit": 40, "warmup_enabled": 0, "ramp_start": "2026-01-01"}) == 40
    # warmup disabled, explicit zero -> zero (operator-disabled capacity)
    assert ses.effective_daily_cap({"daily_limit": 0, "warmup_enabled": 0, "ramp_start": "2026-01-01"}) == 0
    # missing limit defaults to 40 when warmup disabled
    assert ses.effective_daily_cap({"daily_limit": None, "warmup_enabled": 0, "ramp_start": "2026-01-01"}) == 40

    # warmup enabled: min(limit, 8 + max(0, days)*4)
    # day 0 (start today): 8
    assert ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-11", "created_at": "2026-01-11"}) == 8
    # day 1: 12
    assert ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-10", "created_at": "2026-01-10"}) == 12
    # day 5: 28
    assert ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-06", "created_at": "2026-01-06"}) == 28
    # capped by limit: day 10 would be 48 but limit 30 => 30
    assert ses.effective_daily_cap({"daily_limit": 30, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}) == 30
    # future start date clamps to day 0 => 8
    assert ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "2026-01-20", "created_at": "2026-01-20"}) == 8
    # bad/missing start falls back to created_at; bad both => days 0 => 8
    assert ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": "", "created_at": "bad"}) == 8


def test_daily_send_budget_sums_warmup_caps_and_bounds(monkeypatch):
    # daily_send_budget = sum(effective_daily_cap(enabled accounts)) bounded by global daily_limit.
    import app.clock as clock

    fixed_now = datetime(2026, 1, 11, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed_now)

    conn = _db()
    _seed_placement_schema(conn)
    # two enabled warmup accounts: day 0 => 8 each = 16
    conn.execute(
        "INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id,daily_limit,warmup_enabled,ramp_start,created_at) VALUES(1,'a@x.com',1,'ses',1,100,1,'2026-01-11','2026-01-11')"
    )
    conn.execute(
        "INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id,daily_limit,warmup_enabled,ramp_start,created_at) VALUES(2,'b@x.com',1,'ses',1,100,1,'2026-01-11','2026-01-11')"
    )
    conn.commit()
    settings = {"daily_limit": "200"}
    assert ses.daily_send_budget(conn, settings) == 16

    # bounded by global daily_limit
    settings = {"daily_limit": "10"}
    assert ses.daily_send_budget(conn, settings) == 10

    # explicit zero global limit => zero
    settings = {"daily_limit": "0"}
    assert ses.daily_send_budget(conn, settings) == 0

    # no enabled accounts => zero (no silent fallback)
    conn2 = _db()
    _seed_placement_schema(conn2)
    conn2.execute(
        "INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id,daily_limit,warmup_enabled,ramp_start,created_at) VALUES(1,'a@x.com',0,'ses',1,100,1,'2026-01-11','2026-01-11')"
    )
    conn2.commit()
    assert ses.daily_send_budget(conn2, {"daily_limit": "200"}) == 0
