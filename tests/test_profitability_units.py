"""Unit tests for app.profitability pure calculation logic.

Hand-computed expectations only (no golden-copy from function output).
"""
import sqlite3

import pytest

from app.profitability import profitability_report, validate_csv_rows, import_facts


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE outreach_leads (
            dot_number TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'queued',
            assigned_campaign TEXT NOT NULL DEFAULT 'default',
            notes TEXT NOT NULL DEFAULT '',
            next_follow_up TEXT,
            last_contacted_at TEXT,
            sequence_id INTEGER,
            current_step INTEGER NOT NULL DEFAULT 0,
            campaign_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE recruiting_facts(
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
            created_at TEXT NOT NULL DEFAULT '',
            UNIQUE(dedupe_key)
        )"""
    )
    conn.execute(
        """CREATE TABLE import_batches(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL DEFAULT '',
            imported_at TEXT NOT NULL DEFAULT '',
            rows_total INTEGER NOT NULL DEFAULT 0,
            rows_imported INTEGER NOT NULL DEFAULT 0,
            rows_unmatched INTEGER NOT NULL DEFAULT 0,
            rows_duplicate INTEGER NOT NULL DEFAULT 0,
            provenance TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'preview'
        )"""
    )
    return conn


def _fact(conn, dot, kind, dt, amount=None, campaign_id=None, recruiter="", batch="b1"):
    key = f"{dot}|{kind}|{dt}|{amount if amount is not None else ''}"
    conn.execute(
        """INSERT INTO recruiting_facts(dot_number,event_kind,event_date,amount,source,
           campaign_id,sequence_id,recruiter,import_batch,dedupe_key,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (dot, kind, dt, amount, "test", campaign_id, None, recruiter, batch, key, "2026-12-01T00:00:00Z"),
    )


def test_empty_input_returns_zeroed_totals_not_exception():
    conn = _conn()
    rep = profitability_report(conn)
    # No rows => every count is 0, money totals are 0.0, contribution_margin 0 - 0 = 0.0
    assert rep["carriers_with_facts"] == 0
    assert rep["applications"] == 0
    assert rep["approvals"] == 0
    assert rep["signed"] == 0
    assert rep["activated"] == 0
    assert rep["first_load"] == 0
    assert rep["retention_30"] == 0
    assert rep["retention_60"] == 0
    assert rep["retention_90"] == 0
    assert rep["revenue_total"] == 0.0
    assert rep["direct_costs_total"] == 0.0
    assert rep["recruiting_spend_total"] == 0.0
    assert rep["contribution_margin"] == 0.0
    # denominators are zero => unit economics must be None (honest null), not exception
    assert rep["cost_per_application"] is None
    assert rep["cost_per_activated_truck"] is None
    assert rep["median_activation_days"] is None
    assert rep["contribution_to_spend_multiple"] is None
    assert rep["net_recruiting_roi"] is None
    assert rep["roi_ratio"] is None
    assert rep["eligible_carriers"] == 0
    assert rep["contribution_per_1000_eligible"] is None
    conn.close()


def test_single_send_revenue_combination_exact_margin_arithmetic():
    conn = _conn()
    # One carrier (A1) with: signed, activated, revenue 4000.00, cost 1200.00, spend 500.00.
    # Hand math:
    #   revenue_total = 4000.00
    #   direct_costs_total = 1200.00
    #   recruiting_spend_total = 500.00
    #   contribution_margin = revenue_total - direct_costs_total = 4000.00 - 1200.00 = 2800.00
    #   cost_per_application = spend / applications = 500.00 / 0 = None (no application fact)
    #   cost_per_activated_truck = spend / activated = 500.00 / 1 = 500.00
    #   contribution_to_spend_multiple = contribution_margin / spend = 2800.00 / 500.00 = 5.6
    #   net_recruiting_roi = (contribution_margin - spend) / spend = (2800.00 - 500.00) / 500.00 = 2300.00 / 500.00 = 4.6
    #   roi_ratio legacy alias = contribution_to_spend_multiple = 5.6
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "signed", "2026-11-01")
    _fact(conn, "A1", "activated", "2026-11-11")
    _fact(conn, "A1", "revenue", "2026-11-20", 4000.0)
    _fact(conn, "A1", "cost", "2026-11-20", 1200.0)
    _fact(conn, "A1", "spend", "2026-11-01", 500.0)
    conn.commit()

    rep = profitability_report(conn)
    assert rep["carriers_with_facts"] == 1
    assert rep["signed"] == 1
    assert rep["activated"] == 1
    assert rep["applications"] == 0
    assert rep["revenue_total"] == 4000.0
    assert rep["direct_costs_total"] == 1200.0
    assert rep["recruiting_spend_total"] == 500.0
    assert rep["contribution_margin"] == 2800.0
    assert rep["cost_per_application"] is None
    assert rep["cost_per_activated_truck"] == 500.0
    assert rep["contribution_to_spend_multiple"] == 5.6
    assert rep["net_recruiting_roi"] == 4.6
    assert rep["roi_ratio"] == 5.6
    assert rep["roi_ratio_semantics"] == "legacy alias of contribution_to_spend_multiple, NOT net ROI"
    # median activation days: signed 2026-11-01 to activated 2026-11-11 = 10 days
    assert rep["median_activation_days"] == 10
    # eligible carriers: 1 outreach_lead row inserted above, no filters => 1
    # contribution_per_1000_eligible = contribution_margin / eligible * 1000 = 2800.0 / 1 * 1000 = 2800000.0
    assert rep["eligible_carriers"] == 1
    assert rep["contribution_per_1000_eligible"] == 2800000.0
    conn.close()
def test_aggregation_across_multiple_rows_sums_correctly_no_double_counting():
    conn = _conn()
    # Two carriers, A1 and A2. Each has its own facts. Also A1 has TWO revenue rows
    # (two distinct event_date/dedupe keys) which must both be summed (real revenue events),
    # and A1 has the same logical event_kind appearing as a second row for a DIFFERENT date
    # to confirm per-row summing is by row not by kind. Same dot appearing in two rows
    # must NOT be double-counted for carrier counts (carriers_with_facts/applications/etc
    # are per-dot, not per-row).
    #
    # A1: application 2026-10-01, signed 2026-10-10, activated 2026-10-20
    #     revenue 2026-10-25 = 1000.00, revenue 2026-10-26 = 500.00 (two rows, same dot/kind family different date)
    #     cost 2026-10-25 = 200.00, spend 2026-10-01 = 100.00
    # A2: application 2026-10-02, signed 2026-10-12, activated 2026-10-22
    #     revenue 2026-10-27 = 2000.00, cost 2026-10-27 = 300.00, spend 2026-10-02 = 150.00
    #
    # Hand math:
    #   carriers_with_facts = 2 (A1, A2)
    #   applications = 2 (one per dot)
    #   signed = 2, activated = 2
    #   revenue_total = 1000.00 + 500.00 + 2000.00 = 3500.00
    #   direct_costs_total = 200.00 + 300.00 = 500.00
    #   recruiting_spend_total = 100.00 + 150.00 = 250.00
    #   contribution_margin = 3500.00 - 500.00 = 3000.00
    #   cost_per_application = 250.00 / 2 = 125.00
    #   cost_per_activated_truck = 250.00 / 2 = 125.00
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A2','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "application", "2026-10-01")
    _fact(conn, "A1", "signed", "2026-10-10")
    _fact(conn, "A1", "activated", "2026-10-20")
    _fact(conn, "A1", "revenue", "2026-10-25", 1000.0)
    _fact(conn, "A1", "revenue", "2026-10-26", 500.0)  # second revenue row, distinct key
    _fact(conn, "A1", "cost", "2026-10-25", 200.0)
    _fact(conn, "A1", "spend", "2026-10-01", 100.0)

    _fact(conn, "A2", "application", "2026-10-02")
    _fact(conn, "A2", "signed", "2026-10-12")
    _fact(conn, "A2", "activated", "2026-10-22")
    _fact(conn, "A2", "revenue", "2026-10-27", 2000.0)
    _fact(conn, "A2", "cost", "2026-10-27", 300.0)
    _fact(conn, "A2", "spend", "2026-10-02", 150.0)
    conn.commit()

    rep = profitability_report(conn)
    assert rep["carriers_with_facts"] == 2
    assert rep["applications"] == 2
    assert rep["signed"] == 2
    assert rep["activated"] == 2
    assert rep["revenue_total"] == 3500.0
    assert rep["direct_costs_total"] == 500.0
    assert rep["recruiting_spend_total"] == 250.0
    assert rep["contribution_margin"] == 3000.0
    assert rep["cost_per_application"] == 125.0
    assert rep["cost_per_activated_truck"] == 125.0
    conn.close()


def test_same_logical_entity_in_two_rows_no_double_count_for_carrier():
    conn = _conn()
    # A1 has application recorded twice as two distinct dedupe rows (different dates) -
    # this is a pathological/duplicate-data case. The implementation counts applications
    # as "any dot that has an application fact" (has() checks any), so carrier-level
    # funnel count should be 1, not 2. Revenue rows are summed (each is a real row).
    # This documents the conservative reading: funnel counts are per-carrier, money is per-row.
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "application", "2026-10-01")
    _fact(conn, "A1", "application", "2026-10-02")  # same dot, same kind, different date => different dedupe key
    _fact(conn, "A1", "revenue", "2026-10-25", 1000.0)
    _fact(conn, "A1", "revenue", "2026-10-26", 1000.0)
    conn.commit()
    rep = profitability_report(conn)
    # Per-carrier funnel count: A1 has application => 1 (not 2)
    assert rep["carriers_with_facts"] == 1
    assert rep["applications"] == 1
    # Money sums per-row: 1000 + 1000 = 2000
    assert rep["revenue_total"] == 2000.0
    conn.close()
def test_date_window_filtering_excludes_outside_and_includes_boundaries():
    conn = _conn()
    # Three facts for same carrier at different dates.
    # Window: since=2026-10-05, until=2026-10-15
    # Implementation uses: event_date >= since AND event_date <= until (inclusive both ends).
    #
    # Row A: 2026-10-04 (day before since) -> EXCLUDED
    # Row B: 2026-10-05 (exactly since)    -> INCLUDED (boundary)
    # Row C: 2026-10-10 (middle)            -> INCLUDED
    # Row D: 2026-10-15 (exactly until)     -> INCLUDED (boundary)
    # Row E: 2026-10-16 (day after until)   -> EXCLUDED
    #
    # Revenue amounts: A=100, B=200, C=300, D=400, E=500
    # Expected revenue_total in window = B+C+D = 200 + 300 + 400 = 900
    # Expected carriers_with_facts = 1 (A1 still appears in window)
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "revenue", "2026-10-04", 100.0)
    _fact(conn, "A1", "revenue", "2026-10-05", 200.0)
    _fact(conn, "A1", "revenue", "2026-10-10", 300.0)
    _fact(conn, "A1", "revenue", "2026-10-15", 400.0)
    _fact(conn, "A1", "revenue", "2026-10-16", 500.0)
    conn.commit()

    rep = profitability_report(conn, since="2026-10-05", until="2026-10-15")
    assert rep["carriers_with_facts"] == 1
    assert rep["revenue_total"] == 900.0
    # contribution_margin = revenue_total - direct_costs_total = 900.0 - 0.0 = 900.0
    assert rep["direct_costs_total"] == 0.0
    assert rep["contribution_margin"] == 900.0
    conn.close()


def test_date_window_excludes_all_when_entirely_outside():
    conn = _conn()
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "revenue", "2026-10-01", 100.0)
    _fact(conn, "A1", "cost", "2026-10-01", 50.0)
    conn.commit()
    rep = profitability_report(conn, since="2026-11-01", until="2026-11-30")
    assert rep["carriers_with_facts"] == 0
    assert rep["revenue_total"] == 0.0
    assert rep["direct_costs_total"] == 0.0
    assert rep["contribution_margin"] == 0.0
    conn.close()


def test_division_by_zero_zero_spend_nonzero_revenue_no_exception():
    conn = _conn()
    # Zero spend, but nonzero revenue and a signed/activated funnel.
    # Hand math:
    #   revenue_total = 1000.00, direct_costs_total = 0.0, recruiting_spend_total = 0.0
    #   contribution_margin = 1000.00 - 0.0 = 1000.00
    #   cost_per_application = spend / applications = 0 / 1 = 0.0? Wait - check implementation.
    # Implementation: unit(num, den) returns round(num/den, 2) if den else None.
    # So when den (applications) is 1 and num (spend) is 0 => 0.0/1 = 0.0.
    # When den (spend) is 0 for ROI => None.
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "application", "2026-10-01")
    _fact(conn, "A1", "activated", "2026-10-10")
    _fact(conn, "A1", "revenue", "2026-10-20", 1000.0)
    # no spend fact, no cost fact
    conn.commit()
    rep = profitability_report(conn)
    assert rep["revenue_total"] == 1000.0
    assert rep["direct_costs_total"] == 0.0
    assert rep["recruiting_spend_total"] == 0.0
    assert rep["contribution_margin"] == 1000.0
    # spend is 0, applications is 1 => cost_per_application = 0.0 / 1 = 0.0
    assert rep["cost_per_application"] == 0.0
    # spend is 0, activated is 1 => cost_per_activated_truck = 0.0 / 1 = 0.0
    assert rep["cost_per_activated_truck"] == 0.0
    # ROI denominators are spend (0) => None, never exception
    assert rep["contribution_to_spend_multiple"] is None
    assert rep["net_recruiting_roi"] is None
    assert rep["roi_ratio"] is None
    conn.close()


def test_division_by_zero_nonzero_spend_zero_activations_no_exception():
    conn = _conn()
    # Spend exists but no activated/application facts => unit costs with zero den are None.
    # Hand math:
    #   recruiting_spend_total = 500.00
    #   activated = 0, applications = 0
    #   cost_per_application = 500.00 / 0 => None
    #   cost_per_activated_truck = 500.00 / 0 => None
    #   revenue_total = 0.0, direct_costs_total = 0.0, contribution_margin = 0.0
    #   contribution_to_spend_multiple = 0.0 / 500.00 = 0.0
    #   net_recruiting_roi = (0.0 - 500.00) / 500.00 = -500.00 / 500.00 = -1.0
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "spend", "2026-10-01", 500.0)
    conn.commit()
    rep = profitability_report(conn)
    assert rep["recruiting_spend_total"] == 500.0
    assert rep["applications"] == 0
    assert rep["activated"] == 0
    assert rep["cost_per_application"] is None
    assert rep["cost_per_activated_truck"] is None
    assert rep["contribution_margin"] == 0.0
    assert rep["contribution_to_spend_multiple"] == 0.0
    assert rep["net_recruiting_roi"] == -1.0
    assert rep["roi_ratio"] == 0.0
    conn.close()


def test_division_by_zero_zero_sends_zero_revenue_no_exception():
    conn = _conn()
    # A carrier exists with only a non-monetary, non-denominator fact (e.g. first_load)
    # so carriers_with_facts is 1 but all money/denom fields are zero.
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','2026-01-01','2026-01-01')")
    _fact(conn, "A1", "first_load", "2026-10-01")
    conn.commit()
    rep = profitability_report(conn)
    assert rep["carriers_with_facts"] == 1
    assert rep["first_load"] == 1
    assert rep["revenue_total"] == 0.0
    assert rep["direct_costs_total"] == 0.0
    assert rep["recruiting_spend_total"] == 0.0
    assert rep["contribution_margin"] == 0.0
    assert rep["cost_per_application"] is None
    assert rep["cost_per_activated_truck"] is None
    assert rep["contribution_to_spend_multiple"] is None
    assert rep["net_recruiting_roi"] is None
    assert rep["roi_ratio"] is None
    conn.close()
