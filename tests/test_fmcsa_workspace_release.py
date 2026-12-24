"""Independent FMCSA release checks for master f1b3b878fa34db2727d5688aa04587af2d2845a6.

Place this file in tests/ beside test_review.py in a disposable checkout.
Install requirements.txt, then run from the repository root with no live credentials.

    AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_fmcsa_workspace_release.py --tb=short

The test_review fixture uses fake providers, synthetic permission and temporary
SQLite databases. Failures document required behavior to preserve after repair.
The application under test is unmodified. Only operator identity, test database
paths and the existing fixture's external service boundaries are substituted.

Also check the portal with a synthetic admin who owns both businesses.
1. On a fresh page, open Campaigns before visiting Settings. Confirm lifecycle
   controls are visible. Then visit Settings and return to Campaigns to compare.
2. Seed an unmistakable Truck Provider reply and switch to disabled Cybersecurity.
   Verify the Inbox and Analytics show only the selected scope or an empty state.
3. Test New campaign with the disabled business selected. Require a business
   choice and a linked draft. No state change may activate outreach.
4. Duplicate a campaign on a copy of the older schema. Expect a linked draft
   without copied contacts or delivery authorization. Verify original history.
"""
import pytest

from test_review import audit, env  # noqa: F401


ACTOR = "owner@example.org"


@pytest.fixture()
def portal(audit, monkeypatch):
    from app import google_auth, workspace_api as api, workspaces as ws

    a = audit
    db_path = a.db.execute("PRAGMA database_list").fetchone()[2]
    fmcsa_path = a.reg.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setattr(api, "OUTREACH_DB_PATH", db_path)
    monkeypatch.setattr(api, "FMCSA_DB_PATH", fmcsa_path, raising=False)
    monkeypatch.setattr(ws, "FMCSA_DB_PATH", fmcsa_path, raising=False)
    monkeypatch.setattr(google_auth, "current_email", lambda request: ACTOR)
    a.s.save_settings(dict(primary_admin=ACTOR, allowed_users=ACTOR))
    # Exercise the real legacy schema first, as on an existing deployment.
    a.s.ensure_campaigns_schema(a.db)
    ws.bootstrap_base_workspaces(a.db, ACTOR)
    return a, api


def migrate(a, api):
    return api.run_workspace_migration_api({"dry_run": False}, a.req)["migration"]


@pytest.mark.parametrize("queue_age", ["pre_migration", "new_intake"])
@pytest.mark.parametrize("action", ["running", "pause", "global_stop", "archive"])
def test_worker_respects_portal_state(portal, action, queue_age):
    a, api = portal
    if queue_age == "pre_migration":
        a.prepare()
        cid = migrate(a, api)["legacy_campaign_id"]
        row = a.db.execute("SELECT campaign_id FROM enrollments WHERE dot_number='A1'").fetchone()
    else:
        cid = migrate(a, api)["legacy_campaign_id"]
        a.prepare()
        row = a.db.execute("SELECT campaign_id FROM outreach_leads WHERE dot_number='A1'").fetchone()
    assert row[0] == cid
    if action == "pause":
        assert api.pause_campaign_api(cid, a.req)["paused"]
        assert api.campaign_context_api(cid, a.req)["campaign"]["lifecycle"] == "paused"
    elif action == "global_stop":
        a.s.save_settings({"sending_paused": "1"})
    elif action == "archive":
        assert api.archive_campaign_api(cid, a.req)["archived"]
    result = a.s.process_send_queue(1)
    assert len(a.calls) == int(action == "running"), (action, result)
    if action in ("global_stop", "pause"):
        assert a.db.execute("SELECT status FROM send_queue").fetchone()[0] == "pending"


def test_auto_intake_updates_workspace_audience(portal):
    a, api = portal
    cid = migrate(a, api)["legacy_campaign_id"]
    a.prepare()
    assert a.db.execute("SELECT campaign_id FROM outreach_leads WHERE dot_number='A1'").fetchone()[0] == cid
    assert api.campaign_context_api(cid, a.req)["audience"]["active"] == 1


def test_migration_preserves_known_registry_contact(portal):
    a, api = portal
    a.prepare()
    expected = a.reg.execute("SELECT lower(email_address) FROM leads WHERE dot_number='A1'").fetchone()[0]
    assert expected
    migrate(a, api)
    assert migrate(a, api)["enrollments_created_this_run"] == 0
    rows = a.db.execute("SELECT contact_email FROM enrollments WHERE dot_number='A1'").fetchall()
    assert [r[0] for r in rows] == [expected]


def test_migration_keeps_inactive_campaign_inactive(portal):
    a, api = portal
    a.db.execute("INSERT INTO campaigns(name,active) VALUES('Paused before upgrade',0)")
    a.db.commit()
    migrate(a, api)
    flags = a.db.execute("""
        SELECT c.active, l.lifecycle, l.sending_enabled, l.auto_enroll_enabled
        FROM campaigns c JOIN campaign_workspace_link l ON c.id=l.campaign_id
        WHERE c.name='Paused before upgrade'
    """).fetchone()
    assert flags is not None
    assert flags[0] == 0 and flags[1] != "active" and not flags[2] and not flags[3], tuple(flags)


def test_duplicate_on_upgraded_schema_creates_disabled_draft(portal):
    a, api = portal
    cid = migrate(a, api)["legacy_campaign_id"]
    copy_id = api.duplicate_campaign_api(cid, a.req)["campaign_id"]
    copy = api.campaign_context_api(copy_id, a.req)
    assert copy["campaign"]["lifecycle"] == "draft"
    assert not copy["campaign"]["sending_enabled"]
    assert not copy["campaign"]["auto_enroll_enabled"]
    assert copy["audience"]["total"] == 0


def test_portal_legacy_create_cannot_silently_activate(portal):
    from fastapi import HTTPException

    a, api = portal
    migrate(a, api)
    # This is the route invoked by the visible New campaign button on f1b3b87.
    # Refusing an unscoped create is also a valid repair.
    name = "Synthetic new business"
    try:
        a.s.create_campaign({"name": name, "objective": "security services"}, a.req)
    except HTTPException as exc:
        assert exc.status_code in (400, 403, 404, 409, 410, 422)
        assert not a.db.execute("SELECT 1 FROM campaigns WHERE name=?", (name,)).fetchone()
        return
    result = a.db.execute("""
        SELECT c.active,l.workspace_id,l.lifecycle,l.sending_enabled,l.auto_enroll_enabled
        FROM campaigns c LEFT JOIN campaign_workspace_link l ON l.campaign_id=c.id
        WHERE c.name=?
    """, (name,)).fetchone()
    assert result is not None
    assert not result[0] and result[1] and result[2] == "draft" and not result[3] and not result[4], tuple(result)
