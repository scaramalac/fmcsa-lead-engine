"""Spec 07B/07C: profitability math, CSV validation, dedupe, unmatched handling,
preview-vs-commit, cohort maturity honesty."""
import sqlite3

import pytest
from test_lifecycle_e2e import env  # noqa: F401

from app.profitability import validate_csv_rows, import_facts, profitability_report


@pytest.fixture()
def prof(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    yield {"s": s, "db": db}
    db.close()


def test_csv_validation_rejects_bad_rows_not_good_ones(prof):
    text = "dot_number,event_kind,event_date,amount\nA1,signed,2026-12-01,\n,badkind,2026-12-01,\nA2,signed,12/01/2026,\n"
    rows, errors = validate_csv_rows(text)
    assert len(rows) == 1 and rows[0]["dot_number"] == "A1"
    assert len(errors) == 2, errors


def test_preview_is_side_effect_free(prof):
    conn = prof["db"]
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','x','x')")
    conn.commit()
    rows, _ = validate_csv_rows("dot_number,event_kind,event_date\nA1,signed,2026-12-01\n")
    res = import_facts(conn, rows, commit=False)
    assert res["rows_matched"] == 1 and not res["committed"]
    assert conn.execute("SELECT count(*) FROM recruiting_facts").fetchone()[0] == 0, "preview wrote facts"


def test_commit_dedupes_and_reports_unmatched(prof):
    conn = prof["db"]
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','x','x')")
    conn.commit()
    rows, _ = validate_csv_rows("dot_number,event_kind,event_date\nA1,signed,2026-12-01\nZZZ,nope,2026-12-01\n".replace("nope", "signed"))
    res = import_facts(conn, rows, commit=True)
    assert res["committed"] and res["rows_matched"] == 1 and res["rows_unmatched"] == 1
    assert "ZZZ" in res["unmatched_dots"]
    res2 = import_facts(conn, rows, commit=True)
    assert res2["rows_duplicate"] >= 1, "re-import must dedupe"
    assert conn.execute("SELECT count(*) FROM recruiting_facts").fetchone()[0] == 1


def test_profitability_math_and_null_honesty(prof):
    conn = prof["db"]
    conn.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('A1','queued','x','x')")
    conn.commit()
    for kind, dt, amt in [("signed", "2026-11-01", None), ("activated", "2026-11-11", None),
                          ("revenue", "2026-11-20", 4000.0), ("cost", "2026-11-20", 1200.0),
                          ("spend", "2026-11-01", 500.0), ("retention_30", "2026-12-01", None)]:
        conn.execute(
            "INSERT INTO recruiting_facts(dot_number,event_kind,event_date,amount,source,dedupe_key,created_at) VALUES('A1',?,?,?,?,?,?)",
            (kind, dt, amt, "test", f"A1|{kind}|{dt}|{amt}", "2026-12-01"),
        )
    conn.commit()
    rep = profitability_report(conn)
    assert rep["signed"] == 1 and rep["activated"] == 1
    assert rep["contribution_margin"] == 2800.0
    assert rep["cost_per_activated_truck"] == 500.0
    assert rep["median_activation_days"] == 10
    assert rep["roi_ratio"] == round(2800 / 500, 3)
    # honest nulls: empty report has no fake-zero unit costs
    empty = profitability_report(conn, since="2020-01-01", until="2020-01-02")
    assert empty["cost_per_activated_truck"] is None
    assert empty["roi_ratio"] is None


def test_immature_cohort_marked(prof):
    conn = prof["db"]
    from datetime import date, timedelta
    recent = (date.today() - timedelta(days=10)).isoformat()
    rep = profitability_report(conn, since=recent)
    assert rep["cohort_maturity"] == "immature"
    old = (date.today() - timedelta(days=90)).isoformat()
    rep2 = profitability_report(conn, since=old)
    assert rep2["cohort_maturity"] != "immature"
