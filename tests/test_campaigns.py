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


def test_assign_campaign_respects_audience_and_limits():
    from app.ses import assign_campaign
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, campaign_id INTEGER)")
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('111','queued')")
    ensure_campaigns_schema(conn)
    # campaign for active only, limit 2
    conn.execute("INSERT INTO campaigns(name,statuses_include,enrollment_limit,active,version,created_at,updated_at) VALUES('c1','active',2,1,1,'t','t')")
    conn.commit()
    assert assign_campaign(conn, "111", "active") > 0
    assert conn.execute("SELECT campaign_id FROM outreach_leads WHERE dot_number='111'").fetchone()[0] is not None
    # wrong audience
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('222','queued')")
    assert assign_campaign(conn, "222", "inactive") == 0
    # limit enforcement: fill to limit then reject
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('333','queued')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('444','queued')")
    assign_campaign(conn, "333", "active")  # now 2 members = limit
    assert assign_campaign(conn, "444", "active") == 0
    conn.close()
