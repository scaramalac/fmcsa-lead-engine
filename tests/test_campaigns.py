"""Campaign entity layer (spec phase 12 v1)."""
import sqlite3
from app.ses import ensure_campaigns_schema


def test_campaigns_schema_and_membership():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT)")
    ensure_campaigns_schema(conn)
    conn.execute("INSERT INTO campaigns(name,objective,statuses_include,active,version,created_at,updated_at) VALUES('active-q4','recruit','active',1,1,'2026-12-21','2026-12-21')")
    conn.commit()
    row = conn.execute("SELECT * FROM campaigns WHERE name='active-q4'").fetchone()
    assert row["statuses_include"] == "active"
    assert row["active"] == 1
    # idempotent re-run
    ensure_campaigns_schema(conn)
    conn.close()
