"""P07: workspace brand identity — CAN-SPAM postal must be the sending business's own."""
import sqlite3
import pytest
from app import workspaces as ws
from app.ses import apply_compliance_footer, workspace_postal_for_account


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE workspaces(id INTEGER PRIMARY KEY, slug TEXT, name TEXT, status TEXT DEFAULT 'active', configured INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE workspace_memberships(id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER, user_email TEXT, role TEXT, created_at TEXT, UNIQUE(workspace_id, user_email))")
    c.execute("CREATE TABLE campaign_workspace_link(campaign_id INTEGER PRIMARY KEY, workspace_id INTEGER, lifecycle TEXT DEFAULT 'draft', sending_enabled INTEGER DEFAULT 0, auto_enroll_enabled INTEGER DEFAULT 0, purpose TEXT DEFAULT '', approved_revision INTEGER, approval_confirmed_at TEXT, created_at TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, workspace_id INTEGER)")
    c.execute("CREATE TABLE campaigns(id INTEGER PRIMARY KEY, name TEXT, active INTEGER DEFAULT 0)")
    ws.ensure_workspace_schema(c)
    c.execute("INSERT INTO workspaces(id, slug, name) VALUES (1, 'truck-provider', 'Truck Provider'), (2, 'cybersecurity', 'Cybersecurity')")
    c.commit()
    yield c
    c.close()


def test_postal_resolution_per_workspace(conn):
    conn.execute("UPDATE workspaces SET postal_address='CyberSec LLC, 1 Security Way, Austin, TX 78701' WHERE id=2")
    conn.commit()
    assert ws.workspace_postal(conn, 2) == 'CyberSec LLC, 1 Security Way, Austin, TX 78701'
    # unconfigured workspace resolves empty — caller falls back to global
    assert ws.workspace_postal(conn, 1) == ""
    assert ws.workspace_postal(conn, None) == ""


def test_footer_uses_workspace_override():
    settings = {"postal_address": "Truck Provider, 601 N East, Gardner, IL 60424"}
    body = apply_compliance_footer("Hello body", settings, "", "CyberSec LLC, 1 Security Way, Austin, TX 78701")
    assert "CyberSec LLC" in body
    assert "Truck Provider" not in body


def test_footer_falls_back_to_global_when_no_override():
    settings = {"postal_address": "Truck Provider, 601 N East, Gardner, IL 60424"}
    body = apply_compliance_footer("Hello body", settings, "", "")
    assert "Truck Provider" in body


def test_account_resolution_reads_workspace(conn):
    conn.execute("UPDATE workspaces SET postal_address='CyberSec LLC, 1 Security Way' WHERE id=2")
    conn.commit()
    assert workspace_postal_for_account(conn, {"workspace_id": 2}) == 'CyberSec LLC, 1 Security Way'
    assert workspace_postal_for_account(conn, {"workspace_id": 1}) == ""
    assert workspace_postal_for_account(conn, None) == ""
    assert workspace_postal_for_account(conn, {}) == ""


def test_placeholder_postal_never_appended():
    settings = {"postal_address": "[Add your postal address]"}
    body = apply_compliance_footer("Hello body", settings, "")
    assert "[Add your postal address]" not in body
    assert body.strip() == "Hello body"
