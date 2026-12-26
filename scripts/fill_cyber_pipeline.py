#!/usr/bin/env python3
"""One-shot server-side fill of the cybersecurity campaign pipeline from the registry,
biggest fleets first. Enrollment only �?" never sends. Idempotent."""
import logging
import sqlite3
import sys
from datetime import datetime, timezone

DB = "/home/ubuntu/fmcsa-lead-engine/data/outreach.db"
FMCSA = "/home/ubuntu/fmcsa-lead-engine/data/fmcsa_leads.db"
CAMPAIGN_ID = 2
WORKSPACE_ID = 2
if "--help" in sys.argv or "-h" in sys.argv:
    print("Usage: python fill_cyber_pipeline.py [min_trucks]")
    raise SystemExit(0)
MIN_TRUCKS = int(sys.argv[1]) if len(sys.argv) > 1 else 50

logger = logging.getLogger(__name__)


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

conn = sqlite3.connect(DB, timeout=60)
conn.row_factory = sqlite3.Row
conn.execute("ATTACH DATABASE ? AS fmcsa", (FMCSA,))
ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

avail = conn.execute(
    "SELECT count(*) FROM fmcsa.leads WHERE power_units>=? AND power_units<=50000 AND total_drivers>=power_units*0.5 AND email_address IS NOT NULL AND email_address!=''",
    (MIN_TRUCKS,),
).fetchone()[0]
logger.info("registry carriers at %s+ trucks with email: %s", MIN_TRUCKS, f"{avail:,}")

cap = 0
for r in conn.execute("SELECT daily_limit FROM sender_accounts WHERE workspace_id=? AND enabled=1", (WORKSPACE_ID,)).fetchall():
    cap += int(r["daily_limit"] or 0)
tranche = max(200, cap * 30)
already = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (CAMPAIGN_ID,)).fetchone()[0]
remaining = max(0, tranche - already)
logger.info("capacity/day: %s, tranche: %s, already enrolled: %s, filling: %s", cap, tranche, already, remaining)

rows = conn.execute(
    """
    SELECT l.dot_number, l.email_address, l.power_units, l.legal_name FROM fmcsa.leads l
    WHERE l.power_units >= ? AND l.power_units <= 50000 AND l.total_drivers >= l.power_units*0.5 AND l.email_address IS NOT NULL AND l.email_address != ''
      AND NOT EXISTS(SELECT 1 FROM enrollments e WHERE e.campaign_id=? AND e.dot_number=l.dot_number)
    ORDER BY l.power_units DESC, l.dot_number ASC
    LIMIT ?
    """,
    (MIN_TRUCKS, CAMPAIGN_ID, remaining),
).fetchall()

ins = 0
for r in rows:
    conn.execute(
        "INSERT OR IGNORE INTO enrollments(workspace_id,campaign_id,dot_number,contact_email,status,enrolled_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        (WORKSPACE_ID, CAMPAIGN_ID, r["dot_number"], (r["email_address"] or "").lower(), "active", ts, ts),
    )
    ins += 1
conn.commit()
total = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (CAMPAIGN_ID,)).fetchone()[0]
top = conn.execute(
    "SELECT e.dot_number, e.contact_email, l.legal_name, l.power_units FROM enrollments e JOIN fmcsa.leads l ON l.dot_number=e.dot_number WHERE e.campaign_id=? ORDER BY l.power_units DESC LIMIT 5",
    (CAMPAIGN_ID,),
).fetchall()
logger.info("inserted %s; total enrolled: %s", ins, total)
for t in top:
    logger.info("  top: %s %5s trucks  %s", f"{t['legal_name'][:40]:42s}", t["power_units"], t["contact_email"])
