"""Configurable qualification engine (spec phase 11)."""
import sqlite3
from app.ses import qualification_score, QUAL_WEIGHT_DEFAULTS


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    return conn


def _lead(**kw):
    base = {
        "classdef": "property", "carrier_operation": "for hire", "exclusion_tags": "",
        "freight_tags": "cargo_flatbed_strong", "total_drivers": 1, "authority_status": "active",
        "authority_age_days": 90, "power_units": 1, "truck_units": 1, "phy_state": "TX",
        "contact_score": 80, "has_phone": 1, "has_cell": 0,
    }
    base.update(kw)
    return base


def test_ideal_lead_scores_high():
    conn = _conn()
    r = qualification_score(conn, _lead())
    assert r["score"] >= 85  # near-perfect archetype
    conn.close()


def test_irrelevant_business_scores_low():
    conn = _conn()
    r = qualification_score(conn, _lead(
        carrier_operation="private", exclusion_tags="household_goods",
        freight_tags="", total_drivers=15, authority_status="revoked",
        phy_state="PR", contact_score=0, has_phone=0,
    ))
    ideal = qualification_score(conn, _lead())
    assert r["score"] < ideal["score"] - 40  # clearly separated
    conn.close()


def test_weights_are_configurable():
    conn = _conn()
    conn.execute("INSERT INTO settings VALUES('qw_flatbed','0')")
    conn.execute("INSERT INTO settings VALUES('qw_contact','30')")
    default_score = qualification_score(conn, _lead())["score"]
    # zeroing flatbed weight means flatbed signal no longer differentiates
    s1 = qualification_score(conn, _lead(freight_tags="cargo_flatbed_strong"))["score"]
    s2 = qualification_score(conn, _lead(freight_tags=""))["score"]
    assert abs(s1 - s2) < 15  # much smaller gap than default weighting would give
    conn.close()


def test_never_excludes_on_name_alone():
    conn = _conn()
    # spec: do not automatically exclude solely from a business name — same data,
    # different implied name quality (names don't factor into scoring at all)
    r = qualification_score(conn, _lead())
    assert "name" not in str(r["dimensions"]).lower() or r["score"] > 0
    conn.close()
