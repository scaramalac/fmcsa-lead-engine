"""Inventory snapshot drain adjustment (production defect dec 30): the fresh-reused snapshot
froze never-enrolled inventory at compute time while intake kept draining it through the day —
the planner allocated passes into empty pools, execution found NO_ELIGIBLE_INVENTORY, and the
held fallback never engaged. Snapshot reads must subtract per-status enrollment since computed_at."""
from test_review import audit, env  # noqa: F401 — shared fixtures


def _seed_snapshot(a, rows):
    a.db.execute(
        "CREATE TABLE IF NOT EXISTS inventory_snapshot(status TEXT PRIMARY KEY, eligible_count INTEGER NOT NULL DEFAULT 0, computed_at TEXT NOT NULL DEFAULT '')")
    a.db.execute("DELETE FROM inventory_snapshot")
    snap_ts = "2026-01-01T00:00:00Z"
    for st, cnt in rows:
        a.db.execute("INSERT INTO inventory_snapshot(status,eligible_count,computed_at) VALUES(?,?,?)",
                     (st, cnt, snap_ts))
    a.db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('inventory_snapshot_ts','2030-01-01T00:00:00+00:00','2026-01-01')")
    a.db.commit()


def _plan(a):
    a.s.ensure_fmcsa_attached(a.db)
    settings = {r["key"]: r["value"] for r in a.db.execute("SELECT key,value FROM settings").fetchall()}
    return a.s.compute_allocation_plan(a.db, settings)


def test_snapshot_subtracts_enrollment_since_computed(audit):
    a = audit
    _seed_snapshot(a, [("active", 100), ("pending", 50), ("inactive", 10), ("withdrawn", 5),
                       ("revoked", 5), ("suspended", 5), ("none", 5), ("other", 5),
                       ("discontinued", 1), ("cancelled", 1), ("unknown", 1)])
    before = _plan(a)["inventory"]["pending"]
    # enroll 2 brand-new pending carriers after the snapshot moment — inventory must drop exactly 2
    for dot in ("PDRAIN-A", "PDRAIN-B"):
        a.reg.execute(
            "INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,power_units,has_email,fit_category,authority_status) VALUES(?,?,?,1,1,'high_confidence','pending')",
            (dot, dot, dot + "@example.com"))
        a.db.execute(
            "INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES(?,'queued','2026-06-01T00:00:00Z','2026-06-01T00:00:00Z')",
            (dot,))
    a.reg.commit()
    a.db.commit()
    after = _plan(a)["inventory"]["pending"]
    assert after == before - 2, f"drain must subtract exactly the new enrollments: before={before} after={after}"


def test_planner_falls_back_when_snapshot_correctly_shows_shallow_pool_empty(audit):
    """End-to-end of the production failure mode: snapshot-corrected pending inventory is zero
    while deep active inventory is held — the plan must include held-fallback active passes
    rather than allocating into empty pending."""
    a = audit
    _seed_snapshot(a, [("active", 5000), ("pending", 0), ("inactive", 0), ("withdrawn", 0),
                       ("revoked", 0), ("suspended", 0), ("none", 0), ("other", 0),
                       ("discontinued", 0), ("cancelled", 0), ("unknown", 0)])
    a.s.save_settings({
        "status_hold_active": '{"since":"2026-12-25T00:00:00Z","auto":true}',
        "aq_share_active": "70", "aq_share_pending": "30",
    })
    plan = _plan(a)
    assert plan["inventory"]["pending"] == 0, plan["inventory"].get("pending")
    held_passes = [p for p in plan["passes"] if p.get("held_fallback") and p["status"] == "active"]
    assert held_passes, f"target={plan['target']} remaining={plan['remaining_budget']} projected={plan['total_projected']} passes={plan['passes']} inv={plan['inventory']}"
    assert sum(p["planned"] for p in held_passes) > 0
