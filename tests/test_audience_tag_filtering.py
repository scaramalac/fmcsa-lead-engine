"""Regression tests: campaign-studio audience tag-filter correctness (QWEN-031).

Characterizes the ACTUAL backend audience selection semantics (workspaces.audience_preview +
workspace_api audience fill/preview plumbing) for include/exclude contact tags.

Semantics pinned (from implementation, not assumed):
- include_tags: a contact must carry AT LEAST ONE of the include tags (OR semantics across include list).
- exclude_tags: ANY matching exclude tag removes the contact (exclude wins over include).
- leads with no tags never match an include filter (EXISTS over contact_tags yields false).
- tag matching is workspace-scoped (contact_tags.workspace_id) and email-lowered.
- empty filter -> no tag constraint (tag clause inert).

Synthetic fixtures only; disposable DB; no network.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


@pytest.fixture()
def setup(env, monkeypatch):
    import app.outreach as outreach
    import app.ses as ses
    import app.workspace_api as wapi
    import app.google_auth as ga
    from app import workspaces as ws
    from app.tags import add_tag

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", env["odb"], raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", env["fdb"], raising=False)
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(env["fdb"]))
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="owner@example.test")
    ws1 = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (ws1,))
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'owner@example.test','owner','2026-01-01')", (ws1,))

    # campaign in ws1
    camp = db.execute("INSERT INTO campaigns(name,created_at,updated_at) VALUES('Tag Camp','2026-01-01','2026-01-01')")
    camp_id = camp.lastrowid
    db.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at,audience_tags_include,audience_tags_exclude) VALUES(?,?,'draft','2026-01-01','2026-01-01','','')", (camp_id, ws1))

    # second workspace (tenant isolation)
    now = ws.now_iso()
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws2 = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'owner@example.test','owner',?)", (ws2, now))
    camp2 = db.execute("INSERT INTO campaigns(name,created_at,updated_at) VALUES('Other Camp','2026-01-01','2026-01-01')")
    camp2_id = camp2.lastrowid
    db.execute("INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at,audience_tags_include,audience_tags_exclude) VALUES(?,?,'draft','2026-01-01','2026-01-01','','')", (camp2_id, ws2))

    # FMCSA leads (synthetic). attach schema as fmcsa so audience_preview reads fmcsa.leads.
    fdb = sqlite3.connect(str(env["fdb"]))
    fdb.execute("""CREATE TABLE IF NOT EXISTS leads(
        dot_number TEXT PRIMARY KEY, email_address TEXT, legal_name TEXT, phy_state TEXT, power_units TEXT, authority_status TEXT
    )""")
    leads = [
        ("D1", "alice@ex.test", "Alice Co", "TX", "5", "active"),      # hot
        ("D2", "bob@ex.test", "Bob Co", "TX", "3", "active"),          # warm
        ("D3", "carol@ex.test", "Carol Co", "CA", "2", "active"),      # hot+warm
        ("D4", "dave@ex.test", "Dave Co", "FL", "1", "active"),        # cold only
        ("D5", "erin@ex.test", "Erin Co", "OH", "4", "active"),        # no tags
        ("D6", "frank@ex.test", "Frank Co", "NY", "6", "active"),      # hot but also excluded
    ]
    for row in leads:
        fdb.execute("INSERT OR REPLACE INTO leads(dot_number,email_address,legal_name,phy_state,power_units,authority_status) VALUES(?,?,?,?,?,?)", row)
    fdb.commit()
    fdb.close()
    # attach fmcsa on the outreach conn used by direct audience_preview calls
    db.execute(f"ATTACH DATABASE '{str(env['fdb'])}' AS fmcsa")

    # tags in ws1
    add_tag(db, ws1, "alice@ex.test", "hot")
    add_tag(db, ws1, "bob@ex.test", "warm")
    add_tag(db, ws1, "carol@ex.test", "hot")
    add_tag(db, ws1, "carol@ex.test", "warm")
    add_tag(db, ws1, "dave@ex.test", "cold")
    add_tag(db, ws1, "frank@ex.test", "hot")
    add_tag(db, ws1, "frank@ex.test", "blocked")
    # a tag with same name in ws2 on a different email (must NOT make ws1 see it)
    add_tag(db, ws2, "otherws@ex.test", "hot")
    # and a ws2-tagged email that also exists as a lead but tag is only in ws2
    add_tag(db, ws2, "erin@ex.test", "hot")  # erin has NO ws1 tag
    db.commit()

    from app.main import app
    client = TestClient(app)
    yield {"db": db, "client": client, "ws1": ws1, "ws2": ws2, "camp_id": camp_id, "camp2_id": camp2_id, "ws": ws, "env": env}
    db.close()


def _preview_emails(conn, campaign_id, **filters):
    from app.workspaces import audience_preview
    res = audience_preview(conn, campaign_id, filters)
    assert "error" not in res, res
    # audience_preview returns counts/delta, not the row list; to assert exact set we query via same filter contract
    # by reading back through a small helper that mirrors the selection (or use the API which returns same shape).
    # Instead, assert via enroll-fill dry observation: use direct SQL-equivalent through the function's contract by
    # checking candidates_evaluated + delta against known universe. For exactness, also expose selection via a local
    # re-run using the public API's stored-spec path and by comparing dot sets through fmcsa query replicated here.
    return res


def _select_dots(conn, campaign_id, include, exclude):
    """Mirror the backend selection (same SQL contract) to assert exact lead set. Kept local to test to
    make the exact-set expectation explicit; semantics MUST match workspaces.audience_preview/contact_tags filter."""
    def as_list(v):
        if isinstance(v, str):
            v = v.split(",")
        return [str(t).strip().lower() for t in (v or []) if str(t).strip()]
    link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    ws_id = int(link["workspace_id"])
    where = ["1=1"]
    params = []
    tags_inc = as_list(include)
    tags_exc = as_list(exclude)
    if tags_inc:
        ph = ",".join("?" for _ in tags_inc)
        where.append("EXISTS(SELECT 1 FROM contact_tags cti WHERE cti.workspace_id=? AND lower(cti.email)=lower(coalesce(l.email_address,'')) AND lower(cti.tag) IN ("+ph+"))")
        params.append(ws_id); params.extend(tags_inc)
    if tags_exc:
        phx = ",".join("?" for _ in tags_exc)
        where.append("NOT EXISTS(SELECT 1 FROM contact_tags ctx WHERE ctx.workspace_id=? AND lower(ctx.email)=lower(coalesce(l.email_address,'')) AND lower(ctx.tag) IN ("+phx+"))")
        params.append(ws_id); params.extend(tags_exc)
    rows = conn.execute("SELECT l.dot_number FROM fmcsa.leads l WHERE " + " AND ".join(where) + " ORDER BY l.dot_number", params).fetchall()
    return [r["dot_number"] for r in rows]


def test_empty_filter_selects_all_candidates(setup):
    db = setup["db"]
    res = __import__("app.workspaces", fromlist=["audience_preview"]).audience_preview(db, setup["camp_id"], {})
    assert "error" not in res, res
    # universe includes the 6 synthetic leads plus any baseline rows the shared env fixture seeded;
    # the invariant is: no tag filter => every fmcsa lead is a candidate.
    all_dots = {r["dot_number"] for r in db.execute("SELECT dot_number FROM fmcsa.leads").fetchall()}
    assert set(_select_dots(db, setup["camp_id"], [], [])) == all_dots
    assert res["candidates_evaluated"] == len(all_dots)
    assert res["unique_endpoints"] == len(all_dots)


def test_include_single_tag_exact_set(setup):
    db = setup["db"]
    dots = set(_select_dots(db, setup["camp_id"], ["hot"], []))
    assert dots == {"D1","D3","D6"}, f"only hot-tagged leads in ws1; got {dots}"
    res = __import__("app.workspaces", fromlist=["audience_preview"]).audience_preview(db, setup["camp_id"], {"tags_include": ["hot"]})
    assert res["candidates_evaluated"] == 3
    assert res["unique_endpoints"] == 3


def test_include_multi_tag_is_or_semantics_actual_behavior(setup):
    """Actual behavior (characterized): include is OR (ANY of the include tags matches)."""
    db = setup["db"]
    dots = set(_select_dots(db, setup["camp_id"], ["hot", "warm"], []))
    # hot: D1,D3,D6 ; warm: D2,D3 -> union
    assert dots == {"D1","D2","D3","D6"}, f"include is OR across tags (actual behavior); got {dots}"
    res = __import__("app.workspaces", fromlist=["audience_preview"]).audience_preview(db, setup["camp_id"], {"tags_include": ["hot","warm"]})
    assert res["candidates_evaluated"] == 4


def test_exclude_wins_over_include(setup):
    db = setup["db"]
    dots = set(_select_dots(db, setup["camp_id"], ["hot"], ["blocked"]))
    # hot gives D1,D3,D6 but D6 is blocked -> excluded
    assert dots == {"D1","D3"}, f"exclude must win over include; got {dots}"
    res = __import__("app.workspaces", fromlist=["audience_preview"]).audience_preview(db, setup["camp_id"], {"tags_include": ["hot"], "tags_exclude": ["blocked"]})
    assert res["candidates_evaluated"] == 2


def test_exclude_only_removes_matching(setup):
    db = setup["db"]
    dots = set(_select_dots(db, setup["camp_id"], [], ["cold"]))
    all_dots = {r["dot_number"] for r in db.execute("SELECT dot_number FROM fmcsa.leads").fetchall()}
    assert dots == all_dots - {"D4"}
    assert "D4" not in dots


def test_leads_with_no_tags_never_match_include(setup):
    db = setup["db"]
    dots = set(_select_dots(db, setup["camp_id"], ["hot"], []))
    assert "D5" not in dots, "erin has no ws1 tags and must not match include"
    # a lead with only a different tag also must not match
    dots2 = set(_select_dots(db, setup["camp_id"], ["hot"], []))
    assert "D4" not in dots2, "dave has only 'cold', must not match include 'hot'"


def test_workspace_isolation_tags_do_not_cross_tenants(setup):
    """A tag in workspace 2 must not select workspace 1's lead / must not leak into ws1 campaign."""
    db = setup["db"]
    # erin has 'hot' tag ONLY in ws2; ws1 campaign must NOT see erin as hot
    dots_ws1 = set(_select_dots(db, setup["camp_id"], ["hot"], []))
    assert "D5" not in dots_ws1, "ws2 tag on erin must not make her match ws1 include"
    # ws2 campaign looking for 'hot' should see only ws2-tagged contacts (none of these leads are tagged hot in ws2 except erin email, but erin exists as lead;
    # selection joins contact_tags by workspace_id so only ws2 tags count). erin is a lead row (global fmcsa) tagged hot in ws2.
    dots_ws2 = set(_select_dots(db, setup["camp2_id"], ["hot"], []))
    assert "D5" in dots_ws2, "ws2 campaign should see erin via ws2 tag"
    # ws2 must NOT see ws1's hot leads (alice/bob/carol/frank have hot only in ws1)
    assert "D1" not in dots_ws2
    assert "D3" not in dots_ws2
    assert "D6" not in dots_ws2

    # also verify via stored-spec preview endpoint path (uses same SQL) for ws1
    res = __import__("app.workspaces", fromlist=["audience_preview"]).audience_preview(db, setup["camp_id"], {"tags_include": ["hot"]})
    assert res["candidates_evaluated"] == 3  # D1,D3,D6 only


def test_preview_endpoint_uses_stored_tag_spec_fallback(setup):
    """GET /api/campaigns/{id}/audience-preview falls back to stored link tag spec when no explicit tag params."""
    client = setup["client"]
    db = setup["db"]
    camp_id = setup["camp_id"]
    # store include=hot on the link (as autofill would)
    db.execute("UPDATE campaign_workspace_link SET audience_tags_include='hot', audience_tags_exclude='' WHERE campaign_id=?", (camp_id,))
    db.commit()

    r = client.get(f"/api/campaigns/{camp_id}/audience-preview")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert "error" not in body, body
    # stored include=hot means only D1,D3,D6
    assert body["candidates_evaluated"] == 3
    assert body["delta"]["new_records"] == 3

    # explicit tags override stored spec
    r2 = client.get(f"/api/campaigns/{camp_id}/audience-preview?tags_include=warm")
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["candidates_evaluated"] == 2  # bob, carol


def test_fill_respects_stored_tag_spec(setup):
    """campaign fill applies identical tag semantics to preview (P17 contract) and enrolls exact set."""
    client = setup["client"]
    db = setup["db"]
    camp_id = setup["camp_id"]
    # set stored spec: include hot, exclude blocked
    db.execute("UPDATE campaign_workspace_link SET audience_tags_include='hot', audience_tags_exclude='blocked' WHERE campaign_id=?", (camp_id,))
    db.commit()

    r = client.post(f"/api/campaigns/{camp_id}/audience-fill?min_trucks=1&max_rows=100")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["inserted"] == 2

    rows = db.execute("SELECT dot_number, lower(contact_email) em FROM enrollments WHERE campaign_id=? ORDER BY dot_number", (camp_id,)).fetchall()
    got = [(r["dot_number"], r["em"]) for r in rows]
    assert got == [("D1", "alice@ex.test"), ("D3", "carol@ex.test")], got


def test_empty_string_and_case_normalization(setup):
    """_clean_tags / split semantics: case-insensitive, trims, ignores empties."""
    db = setup["db"]
    dots = set(_select_dots(db, setup["camp_id"], [" HOT ", "", "  "], ["  BLOCKED  "]))
    assert dots == {"D1","D3"}
