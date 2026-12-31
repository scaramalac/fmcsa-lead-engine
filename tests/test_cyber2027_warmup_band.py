"""Warmup-aware fleet band — operator directive Dec 31 (evening): during sender
warmup the cyber intake targets 10-14 truck fleets as the test cohort; after
warmup the band is 15+. Key semantics:
- warmup: <10 excluded, 10-14 eligible, 15+ HELD (deferred — they become eligible
  post-warmup, so they must not be burned as exclusions)
- standard (post-warmup): <15 excluded, 15+ eligible
- recheck mode (warmup_active=None): no size gate — the intake band is a
  point-in-time funnel policy, never a continuing-eligibility invariant, so a
  12-truck fleet enrolled during warmup finishes its series after warmup ends.
"""
import sqlite3
from datetime import date

import pytest

from app import cyber2027 as c27
from tests.test_cyber2027 import _lead  # noqa: F401 — shared fixture builder


D = date(2026, 12, 31)


def _eval(trucks, warmup):
    return c27.evaluate_eligibility(_lead(truck_units=trucks, power_units=trucks), D, warmup_active=warmup)


# ---------- warmup band ----------

@pytest.mark.parametrize("trucks,verdict", [(1, "excluded"), (9, "excluded"), (10, "eligible"), (12, "eligible"), (14, "eligible")])
def test_warmup_band_boundaries(trucks, verdict):
    d = _eval(trucks, True)
    assert d["verdict"] == verdict, d["reasons"]


@pytest.mark.parametrize("trucks", [15, 16, 50, 5000])
def test_warmup_defers_larger_fleets_never_excludes(trucks):
    d = _eval(trucks, True)
    assert d["verdict"] == "held", d["reasons"]
    assert any("deferred until warmup" in r for r in d["reasons"]), d["reasons"]


# ---------- standard band unchanged ----------

@pytest.mark.parametrize("trucks,verdict", [(14, "excluded"), (15, "eligible"), (100, "eligible")])
def test_standard_band_unchanged(trucks, verdict):
    d = _eval(trucks, False)
    assert d["verdict"] == verdict, d["reasons"]


# ---------- recheck mode: no size gate ----------

@pytest.mark.parametrize("trucks", [5, 12, 14, 15, 500])
def test_recheck_mode_never_gates_on_size(trucks):
    d = _eval(trucks, None)
    assert d["verdict"] == "eligible", d["reasons"]
    assert not any("below" in r or "deferred" in r for r in d["reasons"])


# ---------- warmup state helper ----------

@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    return c


def test_warmup_unset_defaults_active(conn):
    assert c27.warmup_is_active(conn, D) is True


def test_warmup_until_in_future_is_active(conn):
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','2027-01-28')")
    assert c27.warmup_is_active(conn, D) is True


def test_warmup_until_today_inclusive(conn):
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','2026-12-31')")
    assert c27.warmup_is_active(conn, D) is True


def test_warmup_until_past_is_inactive(conn):
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','2026-12-30')")
    assert c27.warmup_is_active(conn, D) is False


def test_warmup_malformed_defaults_active(conn):
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','garbage')")
    assert c27.warmup_is_active(conn, D) is True


# ---------- deferral upgrade path — held-during-warmup businesses enroll post-warmup ----------

def _biz_conn():
    import sqlite3 as s
    c = s.connect(":memory:")
    c.row_factory = s.Row
    c.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    return c


def test_deferred_business_enrolls_when_warmup_ends():
    """The lifecycle pin: a 25-truck fleet scanned during warmup is recorded held-deferred;
    when warmup ends the SAME canonical business must enroll — the held row must not
    act as a permanent dedupe bar, or the entire 15+ population would be lost."""
    conn = _biz_conn()
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','2027-01-28')")
    lead = _lead(truck_units=25, power_units=25)
    r1 = c27.enroll_business(conn, 2, lead, "documented permission", "test", "2027-01-05T00:00:00Z", on_date=date(2027, 1, 5))
    assert r1["outcome"] == "held", r1
    assert any("deferred" in r for r in r1["reasons"])
    # warmup ends (date passes the until date)
    r2 = c27.enroll_business(conn, 2, lead, "documented permission", "test", "2027-01-30T00:00:00Z", on_date=date(2027, 1, 30))
    assert r2["outcome"] == "enrolled", r2
    assert r2["business_id"] == r1["business_id"]
    row = conn.execute("SELECT status, arm FROM cyber2027_business WHERE id=?", (r1["business_id"],)).fetchone()
    assert row["status"] == "active" and row["arm"] in ("A", "B")
    series = conn.execute("SELECT count(*) c FROM cyber2027_series WHERE business_id=?", (r1["business_id"],)).fetchone()
    assert series["c"] == 1


def test_active_enrollment_never_replaced_by_upgrade_path():
    conn = _biz_conn()
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','2020-01-01')")  # post-warmup
    lead = _lead(truck_units=25, power_units=25)
    r1 = c27.enroll_business(conn, 2, lead, "documented permission", "test", "2027-01-05T00:00:00Z", on_date=date(2027, 1, 5))
    assert r1["outcome"] == "enrolled", r1
    r2 = c27.enroll_business(conn, 2, lead, "documented permission", "test", "2027-01-06T00:00:00Z", on_date=date(2027, 1, 6))
    assert r2["outcome"] == "duplicate", r2


def test_warmup_cohort_12_trucks_enrolls_during_warmup():
    conn = _biz_conn()
    conn.execute("INSERT INTO settings VALUES('cyber2027_warmup_until','2027-06-01')")
    lead = _lead(truck_units=12, power_units=12)
    r = c27.enroll_business(conn, 2, lead, "documented permission", "test", "2027-01-05T00:00:00Z", on_date=date(2027, 1, 5))
    assert r["outcome"] == "enrolled", r
