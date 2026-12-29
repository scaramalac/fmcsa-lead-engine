"""Campaign attribution at enqueue time (Stan's Dec 29 approval, item 3a refined + item 5):
sequence-driven queue rows carry campaigns.id resolved relationally through
campaigns.sequence_id — not the assigned_campaign text label, which production data showed
is a lifecycle marker ('auto'/'default'/'suppression'), never a campaign name."""
import sqlite3

from app.ses import campaign_id_for_sequence


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence_id INTEGER, active INTEGER DEFAULT 1)")
    return conn


def test_resolves_active_campaign_by_sequence():
    conn = _conn()
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Truck Provider', 2, 1)")
    assert campaign_id_for_sequence(conn, 2) == 1


def test_inactive_campaign_never_claims_attribution():
    conn = _conn()
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Dormant', 2, 0)")
    assert campaign_id_for_sequence(conn, 2) is None


def test_unmapped_sequence_is_honest_null():
    conn = _conn()
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Other', 5, 1)")
    assert campaign_id_for_sequence(conn, 2) is None
    assert campaign_id_for_sequence(conn, 99) is None


def test_none_and_zero_sequence_is_null():
    conn = _conn()
    assert campaign_id_for_sequence(conn, None) is None
    assert campaign_id_for_sequence(conn, 0) is None


def test_ambiguity_resolves_to_lowest_active_id_deterministically():
    conn = _conn()
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('First', 2, 1)")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Second', 2, 1)")
    assert campaign_id_for_sequence(conn, 2) == 1
    # and it stays stable across repeated resolution
    assert campaign_id_for_sequence(conn, 2) == 1


def test_inactive_lower_id_does_not_shadow_active_higher():
    """An inactive older campaign must not win by ordering — active is a hard filter."""
    conn = _conn()
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Old inactive', 2, 0)")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('New active', 2, 1)")
    assert campaign_id_for_sequence(conn, 2) == 2


def test_missing_campaigns_table_degrades_to_null_not_crash():
    conn = sqlite3.connect(":memory:")  # no campaigns table at all
    assert campaign_id_for_sequence(conn, 2) is None


def test_workspace_resolution_active_in_workspace():
    from app.ses import campaign_id_for_workspace
    conn = _conn()
    conn.execute("ALTER TABLE campaigns ADD COLUMN workspace_id INTEGER")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active, workspace_id) VALUES('Cyber Camp', NULL, 1, 2)")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active, workspace_id) VALUES('Truck Camp', NULL, 1, 1)")
    assert campaign_id_for_workspace(conn, 2) == 1
    assert campaign_id_for_workspace(conn, 1) == 2


def test_workspace_resolution_inactive_and_missing():
    from app.ses import campaign_id_for_workspace
    conn = _conn()
    conn.execute("ALTER TABLE campaigns ADD COLUMN workspace_id INTEGER")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active, workspace_id) VALUES('Dormant', NULL, 0, 2)")
    assert campaign_id_for_workspace(conn, 2) is None  # inactive never claims
    assert campaign_id_for_workspace(conn, 99) is None  # unknown workspace honest null
    assert campaign_id_for_workspace(conn, None) is None


def test_workspace_resolution_never_crosses_workspaces():
    """A campaign in workspace 1 must never claim workspace 2's mail — cross-tenant
    attribution would corrupt per-campaign analytics worse than none."""
    from app.ses import campaign_id_for_workspace
    conn = _conn()
    conn.execute("ALTER TABLE campaigns ADD COLUMN workspace_id INTEGER")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active, workspace_id) VALUES('Truck', NULL, 1, 1)")
    assert campaign_id_for_workspace(conn, 2) is None
