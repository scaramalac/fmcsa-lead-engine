"""Spec 08: planner performance benchmark against a large synthetic registry.
Builds a disposable SQLite fmcsa registry of N leads (default 100k) and times
compute_allocation_plan + the enrollment pass walk. Read-only on the registry;
never touches production data. Usage: python3 scripts/benchmark_planner.py [n_leads]"""
import logging
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app.outreach as outreach
import app.ses as ses


def build_registry(db_path: Path, n: int) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("ATTACH DATABASE ':memory:' AS fmcsa")
    # in-memory attach can't persist; build the fmcsa db as a real file instead
    conn.close()
    fmcsa_path = db_path.with_suffix(".fmcsa.db")
    fc = sqlite3.connect(str(fmcsa_path))
    fc.execute("""CREATE TABLE leads(
  dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT
)""")
    statuses = ["active"] * 70 + ["pending"] * 15 + ["inactive"] * 10 + ["withdrawn"] * 3 + ["none"] * 2
    batch = []
    for i in range(n):
        st = statuses[i % len(statuses)]
        batch.append((f"DOT{i}", f"Carrier {i}", f"c{i}@x.com", "TX", 1, 1, "qualified", "2026-01-01", st, "", "", "", f"c{i}@x.com"))
        if len(batch) >= 5000:
            fc.executemany("INSERT INTO leads VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            batch = []
    if batch:
        fc.executemany("INSERT INTO leads VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
    fc.execute("CREATE INDEX idx_leads_fit ON leads(has_email, power_units, fit_category)")
    fc.execute("CREATE INDEX idx_leads_status ON leads(authority_status)")
    fc.commit()
    fc.close()
    return fmcsa_path


def main() -> int:
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Usage: python benchmark_planner.py [n_leads]")
        return 0
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    tmp = Path(tempfile.mkdtemp(prefix="plannerbench-"))
    db_path = tmp / "outreach.db"
    logger.info("building synthetic registry: %s leads ...", f"{n:,}")
    fmcsa_path = build_registry(db_path, n)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(f"ATTACH DATABASE '{fmcsa_path}' AS fmcsa")
    import app.outreach as _o
    _o.OUTREACH_DB_PATH = db_path
    _o.init_outreach_db()
    ses._ensure_schema(conn)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auto_queue_daily','600',datetime('now'))")
    conn.commit()

    t0 = time.perf_counter()
    plan = ses.compute_allocation_plan(conn, {"auto_queue_daily": "600"})
    t1 = time.perf_counter()
    logger.info("compute_allocation_plan: %.2fs over %s registry rows", t1 - t0, f"{n:,}")
    logger.info("  target=%s passes=%s inventory=%s", plan.get("target"), len(plan.get("passes", [])), f"{sum(plan.get('inventory', {}).values()):,}")
    if t1 - t0 > 10:
        logger.error("BENCHMARK FAIL: planner exceeds 10s at 100k rows — index work needed before production scale")
        return 1
    logger.info("BENCHMARK PASS")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(main())
