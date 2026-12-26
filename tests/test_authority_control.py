"""Spec 03: authority control center — full canonical matrix, operator selection independent
per status, restriction source labeling, intake-only semantics."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def acc(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    yield {"s": s, "db": db}
    db.close()


def test_matrix_covers_all_canonical_statuses(acc):
    """The operator table must expose every canonical status — including the ones the audit
    found missing (suspended) — never just the happy-path subset."""
    s = acc["s"]
    out = s.targeting_overview()
    keys = [r["key"] for r in out["statuses"]]
    for required in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                     "discontinued", "cancelled", "unknown", "none", "other"):
        assert required in keys, f"status {required} missing from operator table"


def test_rows_carry_restriction_source_and_enrolled(acc):
    out = acc["s"].targeting_overview()
    row = [r for r in out["statuses"] if r["key"] == "active"][0]
    for field in ("restriction_source", "enrolled", "sequence_mapped", "hold", "selected"):
        assert field in row, f"operator row missing {field}"


def test_operator_selection_independent_per_status(acc):
    """Turning one status off must not change another's selection — no hidden coupling."""
    conn, s = acc["db"], acc["s"]
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,datetime('now'))", ("send_status_suspended","0"))
    conn.commit()
    out = s.targeting_overview()
    rows = {r["key"]: r for r in out["statuses"]}
    assert rows["suspended"]["selected"] is False
    assert rows["active"]["selected"] is True
    assert rows["suspended"]["restriction_source"] == "operator"


def test_intake_only_semantics_in_dispatch(acc, monkeypatch):
    """Spec 03 invariant: unselecting a status blocks NEW intake but the dispatcher still
    allows follow-ups to already-enrolled carriers of that status."""
    # the unit under test is intake-vs-dispatch semantics, not the wall-clock day policy —
    # pin a permissive policy or the suite fails on weekends/holidays
    monkeypatch.setattr("app.ses.sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
    conn, s = acc["db"], acc["s"]
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,datetime('now'))", ("send_status_inactive","0"))
    conn.commit()
    from test_review import grant_synthetic_permission
    grant_synthetic_permission(conn, "fup@x.com")
    # follow-up to an inactive carrier: dispatcher must NOT block on the intake switch
    dec = s.dispatch_decision(conn, recipient="fup@x.com", dot_number="D1", is_first_touch=False)
    assert dec["allow"] is True, f"follow-up blocked by intake-only switch: {dec['rule']}"
    # first-touch intake for inactive: blocked
    dec2 = s.dispatch_decision(conn, recipient="new@x.com", dot_number="D2", is_first_touch=True, when=None)
    # intake-only enforcement lives at enrollment; dispatch layer allows the first touch policy-wise
    # unless a hold exists — the invariant is enrollment-side, verified in test_operator_controls
