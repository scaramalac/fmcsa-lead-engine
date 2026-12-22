"""Regression locks for the two defects browser verification caught:
1. fine-grained statuses must report their OWN inventory, never the pooled other-count
2. simulator effective_pct must reflect real projected shares, never hardcoded zero"""
import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def tg(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    reg = __import__("sqlite3").connect(env["fdb"])
    reg.row_factory = __import__("sqlite3").Row
    # exactly the testing agent's synthetic distribution
    reg.execute("DELETE FROM leads")
    for i in range(3):
        reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES(?,?,?,?,1,1,'qualified','2026-01-01','DISCONTINUED')", (f"D{i}", f"d{i}", f"d{i}@x.com", "TX"))
    for i in range(2):
        reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES(?,?,?,?,1,1,'qualified','2026-01-01','CANCELLED')", (f"C{i}", f"c{i}", f"c{i}@x.com", "TX"))
    for i in range(2):
        reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES(?,?,?,?,1,1,'qualified','2026-01-01','UNKNOWN')", (f"U{i}", f"u{i}", f"u{i}@x.com", "TX"))
    for i in range(4):
        reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES(?,?,?,?,1,1,'qualified','2026-01-01','OTHERSTATE')", (f"O{i}", f"o{i}", f"o{i}@x.com", "TX"))
    reg.commit()
    yield {"s": s, "db": db, "reg": reg}
    reg.close()
    db.close()


def test_fine_statuses_report_own_inventory(tg):
    out = tg["s"].targeting_overview()
    rows = {r["key"]: r for r in out["statuses"]}
    assert rows["discontinued"]["inventory_untouched"] == 3, rows["discontinued"]["inventory_untouched"]
    assert rows["cancelled"]["inventory_untouched"] == 2
    assert rows["unknown"]["inventory_untouched"] == 2
    # other pools only truly-unmapped statuses — never the fine-grained ones
    assert rows["other"]["inventory_untouched"] == 4, rows["other"]["inventory_untouched"]


def test_simulator_effective_pct_nonzero_when_projected(tg):
    out = tg["s"].allocation_simulator()
    projected_total = sum(k["projected"] for k in out["keys"])
    if projected_total > 0:
        for k in out["keys"]:
            if k["projected"] > 0:
                assert k["effective_pct"] > 0, f"{k['key']}: projected {k['projected']} but effective 0%"
        # and effective shares sum to ~100 across projected keys
        total_eff = sum(k["effective_pct"] for k in out["keys"] if k["projected"] > 0)
        assert 95 <= total_eff <= 105, f"effective shares don't sum to ~100: {total_eff}"
