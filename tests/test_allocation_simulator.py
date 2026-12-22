"""Spec phase 3: dry-run allocation simulator math."""
from app.ses import compute_allocation


def test_requested_vs_effective_normalization():
    # active 70 + pending 20 + inactive 10 configured, but inactive disabled:
    # its share redistributes — effective active = 70/90 = 77.8%
    shares = {"active": 70, "pending": 20, "inactive": 10, "other": 0}
    enabled = {"active", "pending"}
    inv = {"active": 100000, "pending": 100000, "inactive": 100000, "other": 0}
    r = compute_allocation(shares, enabled, 500, inv)
    act = next(x for x in r["keys"] if x["key"] == "active")
    assert act["effective_pct"] == 77.8
    assert act["allocated"] == int(500 * 70 / 90)
    inact = next(x for x in r["keys"] if x["key"] == "inactive")
    assert inact["allocated"] == 0 and inact["note"] == "disabled"
    assert r["total_projected"] > 0


def test_inventory_cap_and_redistribution():
    # pending has almost no inventory — unspent budget must flow to active
    shares = {"active": 50, "pending": 50, "inactive": 0, "other": 0}
    enabled = {"active", "pending"}
    inv = {"active": 100000, "pending": 5, "inactive": 0, "other": 0}
    r = compute_allocation(shares, enabled, 100, inv)
    pend = next(x for x in r["keys"] if x["key"] == "pending")
    assert pend["projected"] == 5 and pend["note"] == "inventory-capped"
    act = next(x for x in r["keys"] if x["key"] == "active")
    assert act["projected"] > 50  # absorbed pending's unspent budget
    assert r["redistributed"] > 0


def test_nothing_selected_and_zero_shares():
    r = compute_allocation({"active": 0, "pending": 0, "inactive": 0, "other": 0},
                           {"active", "pending", "inactive", "other"}, 100, {"active": 100})
    assert r["total_projected"] == 0
    assert any("zero" in w for w in r["warnings"])
    # unknown/empty inventory never crashes
    r2 = compute_allocation({"active": 100, "pending": 0, "inactive": 0, "other": 0},
                            {"active"}, 100, {})
    assert r2["total_projected"] == 0
    assert next(x for x in r2["keys"] if x["key"] == "active")["note"] == "inventory-capped"
