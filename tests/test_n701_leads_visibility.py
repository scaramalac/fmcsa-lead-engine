"""n7-01 spec: workspace pipeline views must surface legacy outreach_leads alongside
enrollments (production defect dec 31 — leads vanished from search, sidebar counts
disagreed with the list). operator impact class: 'dashboard info incorrect'."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401 — fixture


def _seed(env):
    s = env["ses"]
    db = s.connect()
    import sqlite3
    reg = sqlite3.connect(env["fdb"])
    reg.row_factory = sqlite3.Row
    existing = {r[1] for r in reg.execute("PRAGMA table_info(leads)")}
    for col in ("dba_name", "company_officer", "phone", "cell_phone", "phy_city", "phy_state", "qualifying_date"):
        if col not in existing:
            reg.execute(f"ALTER TABLE leads ADD COLUMN {col} TEXT")
    reg.execute("DELETE FROM leads")
    reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('L1','legacy co','l1@example.com',1,'qualified',1,'active')")
    reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('E1','enrolled co','e1@example.com',5,'qualified',1,'active')")
    reg.commit()
    db.execute("DELETE FROM outreach_leads")
    db.execute("INSERT INTO outreach_leads(dot_number,status,tags,created_at,updated_at) VALUES('L1','nurture','clicked',datetime('now'),datetime('now'))")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, workspace_id INTEGER, dot_number TEXT, status TEXT, contact_email TEXT, campaign_id INTEGER, enrolled_at TEXT)")
    except Exception:
        pass
    db.execute("DELETE FROM enrollments")
    db.execute("INSERT INTO enrollments(workspace_id,dot_number,status,contact_email,enrolled_at) VALUES(2,'E1','active','e1@example.com',datetime('now'))")
    db.commit()
    return db, reg


def test_workspace_pipeline_surfaces_legacy_leads(env):
    _seed(env)
    from app.outreach import list_outreach_leads
    out = list_outreach_leads(workspace="2", page=1, page_size=100)
    dots = {r["dot_number"] for r in out["rows"]}
    assert "E1" in dots, "enrollment rows must appear"
    assert "L1" in dots, "legacy outreach_leads must surface in workspace pipeline (n7-01)"


def test_workspace_search_finds_legacy_by_dot_and_name(env):
    _seed(env)
    from app.outreach import list_outreach_leads
    by_dot = list_outreach_leads(workspace="2", page=1, page_size=100, q="L1")
    assert any(r["dot_number"] == "L1" for r in by_dot["rows"]), "dot search must find legacy leads"
    by_name = list_outreach_leads(workspace="2", page=1, page_size=100, q="legacy")
    assert any(r["dot_number"] == "L1" for r in by_name["rows"]), "name search must find legacy leads"


def test_workspace_tag_filter_applies_to_legacy(env):
    _seed(env)
    from app.outreach import list_outreach_leads
    out = list_outreach_leads(workspace="2", page=1, page_size=100, tag="clicked")
    dots = {r["dot_number"] for r in out["rows"]}
    assert "L1" in dots, "tag filter must match legacy lead tags"
    assert "E1" not in dots, "untagged enrollment rows must not match a tag filter"


def test_workspace_count_agrees_with_list(env):
    _seed(env)
    from app.outreach import list_outreach_leads
    out = list_outreach_leads(workspace="2", page=1, page_size=100)
    assert out["total"] == len(out["rows"]) == 2


def test_enrollment_row_not_duplicated_when_also_legacy(env):
    """a dot present in BOTH enrollments (this workspace) and outreach_leads appears once —
    the enrollment row wins."""
    db, reg = _seed(env)
    db.execute("INSERT INTO enrollments(workspace_id,dot_number,status,contact_email,enrolled_at) VALUES(2,'L1','active','l1@example.com',datetime('now'))")
    db.commit()
    from app.outreach import list_outreach_leads
    out = list_outreach_leads(workspace="2", page=1, page_size=100)
    l1_rows = [r for r in out["rows"] if r["dot_number"] == "L1"]
    assert len(l1_rows) == 1
    assert l1_rows[0]["status"] == "active"
