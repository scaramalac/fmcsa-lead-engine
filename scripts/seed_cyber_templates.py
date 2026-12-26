"""Seed editable draft templates for the Cybersecurity workspace — activation prep.

Idempotent: skips any template whose name already exists in the workspace.
Spec constraints (FMCSA_Devin_Multi_Campaign.txt): offer a fraud-prevention checklist
or staff awareness conversation; NEVER imply the carrier was scanned, compromised
or has a known security issue. These are drafts for operator review — the workspace
is disabled and nothing can send regardless.
"""
import logging
import sqlite3
import sys
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

DB = "/home/ubuntu/fmcsa-lead-engine/data/outreach.db"

TEMPLATES = [
    (
        "Fleet security — fraud prevention checklist",
        "{FirstName|there}, the two fraud schemes hitting {FleetSize|mid-size} carriers this year",
        """Hi {FirstName|there},

I work with carriers on cargo-fraud and security awareness. The two schemes hitting fleets hardest this year:

1. **Double-brokered loads** — a carrier you've never heard of re-brokers your load, and the freight vanishes before anyone checks the authority chain.
2. **Fraudulent carrier takeover** — a dormant MC number gets bought or impersonated, and your brokered freight is gone within days of the pickup.

I put together a one-page checklist of the verification steps that catch both before the load moves — the same checks larger fleets run before tendering.

Want me to send it over? No cost, no signup — it's a PDF.

{SenderName}

P.S. If this isn't relevant to your operation, just say so and I won't follow up.""",
    ),
    (
        "Fleet security — same-thread bump",
        "Re: the fraud prevention checklist",
        """Hi {FirstName|there} — bumping this once in case it got buried.

The checklist covers the five verification steps that catch double-brokering and carrier-identity fraud before the load moves. Takes about four minutes to read.

Want a copy?

{SenderName}""",
    ),
    (
        "Fleet security — close the loop",
        "closing the loop",
        """Hi {FirstName|there},

Last note from me — I don't want to be noise in your inbox.

If cargo-fraud prevention is on your list for this year, the checklist is yours free. If a staff awareness conversation makes more sense for a fleet your size, happy to do 20 minutes with your ops team, no pitch.

Either way, all the best for the season.

{SenderName}""",
    ),
]


def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Usage: python seed_cyber_templates.py  # seed draft cyber templates")
        return
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    ws = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
    if not ws:
        logger.error("cybersecurity workspace not found - aborting")
        sys.exit(1)
    wsid = ws["id"]
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    created, skipped = 0, 0
    for name, subject, body in TEMPLATES:
        existing = conn.execute(
            "SELECT id FROM templates WHERE name=? AND workspace_id=?", (name, wsid)
        ).fetchone()
        if existing:
            skipped += 1
            continue
        conn.execute(
            "INSERT INTO templates(channel,name,subject,body,active,created_at,updated_at,workspace_id) VALUES('email',?,?,?,1,?,?,?)",
            (name, subject, body, ts, ts, wsid),
        )
        created += 1
    conn.commit()
    logger.info("created %s, skipped %s (already existed)", created, skipped)
    rows = conn.execute("SELECT id, name FROM templates WHERE workspace_id=? ORDER BY id", (wsid,)).fetchall()
    for r in rows:
        logger.info("  #%s: %s", r["id"], r["name"])
    conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
