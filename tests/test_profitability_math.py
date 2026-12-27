"""QWEN-084: profitability math proofs.

Pins ACTUAL app/profitability.py behavior:
- denominators never zero-divide (unit costs / ROI / per-1k-eligible) => None/zero-safe.
- revenue attribution exact (sums by fact kind, contribution margin, per-dot counts).
- per-workspace/campaign isolation via campaign_id filter and eligible denominator scoping.
- time-window filter behavior (since/until) is exact.

Synthetic only, no network.
"""
import sqlite3

from app.profitability import profitability_report


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE outreach_leads(
            dot_number TEXT,
            campaign_id INTEGER,
            sequence_id INTEGER,
            created_at TEXT
        );
        CREATE TABLE recruiting_facts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT NOT NULL,
            event_kind TEXT NOT NULL,
            event_date TEXT NOT NULL,
            amount REAL,
            source TEXT NOT NULL DEFAULT 'csv_import',
            campaign_id INTEGER,
            sequence_id INTEGER,
            authority_at_enrollment TEXT NOT NULL DEFAULT '',
            phy_state TEXT NOT NULL DEFAULT '',
            equipment TEXT NOT NULL DEFAULT '',
            recruiter TEXT NOT NULL DEFAULT '',
            import_batch TEXT NOT NULL DEFAULT '',
            dedupe_key TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        );
        """
    )
    return conn


def _fact(conn, dot, kind, dt, amount=None, campaign_id=None, recruiter="", source="csv_import"):
    conn.execute(
        """INSERT INTO recruiting_facts(dot_number,event_kind,event_date,amount,source,campaign_id,sequence_id,recruiter,import_batch,dedupe_key,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (dot, kind, dt, amount, source, campaign_id, None, recruiter, "b1", f"{dot}|{kind}|{dt}|{amount or ''}", dt + "T00:00:00Z"),
    )


def test_empty_denominators_never_divide_by_zero():
    conn = _db()
    conn.commit()
    out = profitability_report(conn)

    assert out["carriers_with_facts"] == 0
    assert out["applications"] == 0
    assert out["activated"] == 0
    assert out["eligible_carriers"] == 0
    assert out["revenue_total"] == 0.0
    assert out["direct_costs_total"] == 0.0
    assert out["recruiting_spend_total"] == 0.0
    assert out["contribution_margin"] == 0.0
    # denominators zero -> null, never exception
    assert out["cost_per_application"] is None
    assert out["cost_per_activated_truck"] is None
    assert out["median_activation_days"] is None
    assert out["contribution_to_spend_multiple"] is None
    assert out["net_recruiting_roi"] is None
    assert out["roi_ratio"] is None
    assert out["contribution_per_1000_eligible"] is None


def test_revenue_attribution_exact():
    conn = _db()
    # dot A: full funnel + revenue/cost/spend
    for kind, dt, amt in [
        ("application", "2026-01-01", None),
        ("approval", "2026-01-05", None),
        ("signed", "2026-01-10", None),
        ("activated", "2026-01-16", None),  # 6 days after signed
        ("first_load", "2026-01-20", None),
        ("retention_30", "2026-02-15", None),
        ("retention_60", "2026-03-17", None),
        ("retention_90", "2026-04-16", None),
        ("revenue", "2026-02-01", 5000.0),
        ("revenue", "2026-03-01", 1500.0),
        ("cost", "2026-02-01", 700.0),
        ("spend", "2026-01-01", 200.0),
    ]:
        _fact(conn, "A", kind, dt, amt, campaign_id=1)
    # dot B: application only, some spend
    _fact(conn, "B", "application", "2026-01-02", None, campaign_id=1)
    _fact(conn, "B", "spend", "2026-01-02", 100.0, campaign_id=1)
    # dot C: signed+activated (activation 4 days) + revenue/cost
    _fact(conn, "C", "signed", "2026-01-10", None, campaign_id=1)
    _fact(conn, "C", "activated", "2026-01-14", None, campaign_id=1)
    _fact(conn, "C", "revenue", "2026-02-01", 2000.0, campaign_id=1)
    _fact(conn, "C", "cost", "2026-02-01", 300.0, campaign_id=1)
    conn.commit()

    out = profitability_report(conn)

    assert out["carriers_with_facts"] == 3
    assert out["applications"] == 2
    assert out["approvals"] == 1
    assert out["signed"] == 2
    assert out["activated"] == 2
    assert out["first_load"] == 1
    assert out["retention_30"] == 1
    assert out["retention_60"] == 1
    assert out["retention_90"] == 1
    assert out["revenue_total"] == 8500.0
    assert out["direct_costs_total"] == 1000.0
    assert out["recruiting_spend_total"] == 300.0
    assert out["contribution_margin"] == 7500.0
    # unit economics
    assert out["cost_per_application"] == 150.0  # 300/2
    assert out["cost_per_activated_truck"] == 150.0  # 300/2
    # median activation days: [4, 6] -> midpoint 5.0 (even-cohort rule)
    assert out["median_activation_days"] == 5.0
    # ROI: contribution/spend multiple and net ROI are distinct
    assert out["contribution_to_spend_multiple"] == 25.0  # 7500/300
    assert out["net_recruiting_roi"] == 24.0  # (7500-300)/300
    assert out["roi_ratio"] == out["contribution_to_spend_multiple"]


def test_per_workspace_campaign_isolation_and_denominator_scoping():
    conn = _db()
    # campaign 1 facts
    _fact(conn, "A", "application", "2026-01-01", None, campaign_id=1)
    _fact(conn, "A", "signed", "2026-01-10", None, campaign_id=1)
    _fact(conn, "A", "activated", "2026-01-12", None, campaign_id=1)
    _fact(conn, "A", "revenue", "2026-02-01", 1000.0, campaign_id=1)
    _fact(conn, "A", "spend", "2026-01-01", 100.0, campaign_id=1)
    # campaign 2 facts (must not leak into campaign 1)
    _fact(conn, "B", "application", "2026-01-01", None, campaign_id=2)
    _fact(conn, "B", "revenue", "2026-02-01", 9999.0, campaign_id=2)
    _fact(conn, "B", "spend", "2026-01-01", 999.0, campaign_id=2)
    # outreach_leads: denominator must match campaign filter
    conn.execute("INSERT INTO outreach_leads(dot_number,campaign_id,sequence_id,created_at) VALUES('A',1,1,'2026-01-01T00:00:00Z')")
    conn.execute("INSERT INTO outreach_leads(dot_number,campaign_id,sequence_id,created_at) VALUES('A2',1,1,'2026-01-02T00:00:00Z')")
    conn.execute("INSERT INTO outreach_leads(dot_number,campaign_id,sequence_id,created_at) VALUES('B',2,1,'2026-01-01T00:00:00Z')")
    conn.commit()

    c1 = profitability_report(conn, campaign_id=1)
    c2 = profitability_report(conn, campaign_id=2)
    allr = profitability_report(conn)

    # campaign 1 isolated
    assert c1["carriers_with_facts"] == 1
    assert c1["applications"] == 1
    assert c1["activated"] == 1
    assert c1["revenue_total"] == 1000.0
    assert c1["recruiting_spend_total"] == 100.0
    assert c1["contribution_margin"] == 1000.0
    assert c1["eligible_carriers"] == 2  # only campaign 1 leads
    assert c1["contribution_per_1000_eligible"] == 500000.0  # 1000/2*1000

    # campaign 2 isolated
    assert c2["carriers_with_facts"] == 1
    assert c2["revenue_total"] == 9999.0
    assert c2["recruiting_spend_total"] == 999.0
    assert c2["eligible_carriers"] == 1

    # unfiltered sees both
    assert allr["carriers_with_facts"] == 2
    assert allr["revenue_total"] == 10999.0
    assert allr["eligible_carriers"] == 3


def test_time_window_filters_and_maturity_flag(monkeypatch):
    conn = _db()
    _fact(conn, "A", "application", "2026-01-01", None, campaign_id=1)
    _fact(conn, "A", "revenue", "2026-01-15", 500.0, campaign_id=1)
    _fact(conn, "B", "application", "2026-03-01", None, campaign_id=1)
    _fact(conn, "B", "revenue", "2026-03-15", 700.0, campaign_id=1)
    conn.execute("INSERT INTO outreach_leads(dot_number,campaign_id,sequence_id,created_at) VALUES('A',1,1,'2026-01-01T00:00:00Z')")
    conn.execute("INSERT INTO outreach_leads(dot_number,campaign_id,sequence_id,created_at) VALUES('B',1,1,'2026-03-01T00:00:00Z')")
    conn.commit()

    # Pin clock used by profitability_report (imports `date` at module scope).
    import app.profitability as prof

    class _FixedDate(prof.date.__class__ if False else object):
        pass

    real_date = prof.date

    class D(real_date):
        @classmethod
        def today(cls):
            return cls(2026, 3, 10)

    monkeypatch.setattr(prof, "date", D)

    jan = profitability_report(conn, since="2026-01-01", until="2026-01-31")
    mar = profitability_report(conn, since="2026-03-01", until="2026-03-31")

    assert jan["carriers_with_facts"] == 1
    assert jan["applications"] == 1
    assert jan["revenue_total"] == 500.0
    assert jan["eligible_carriers"] == 1  # only A created in window
    assert jan["cohort_maturity"] == "mature_or_mixed"  # 2026-01-01 is >30 days before 2026-03-10

    assert mar["carriers_with_facts"] == 1
    assert mar["revenue_total"] == 700.0
    assert mar["eligible_carriers"] == 1
    assert mar["cohort_maturity"] == "immature"  # 2026-03-01 is <30 days before 2026-03-10

    # no since => mature_or_mixed by actual code path
    nosince = profitability_report(conn)
    assert nosince["cohort_maturity"] == "mature_or_mixed"
