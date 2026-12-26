"""QWEN-008: audience workspace-isolation and tag-spec regression coverage.

Synthetic fixtures only — no network, no real recipient data, deterministic temp sqlite dbs.
"""
import sqlite3
import pytest
from fastapi.testclient import TestClient

CAMPAIGN_A = 10
CAMPAIGN_B = 20
ACTOR_A = "owner-a@synthetic.example"
ACTOR_B = "owner-b@synthetic.example"
TS = "2026-01-01T00:00:00Z"

LEADS = [
    ("D001", "Alpha Synthetic", "alpha@synthetic.example", 120, "TX", "active"),
    ("D002", "Beta Synthetic", "beta@synthetic.example", 100, "TX", "active"),
    ("D003", "Gamma Synthetic", "gamma@synthetic.example", 90, "CA", "active"),
    ("D004", "Delta Synthetic", "delta@synthetic.example", 80, "CA", "pending"),
    ("D005", "Epsilon Synthetic", "epsilon@synthetic.example", 70, "TX", "inactive"),
    ("D006", "Zeta Synthetic", "zeta@synthetic.example", 60, "CA", "active"),
    ("D007", "Eta Synthetic", "eta@synthetic.example", 50, "TX", "active"),
]

WS_A_TAGS = [
    ("alpha@synthetic.example", "warm"),
    ("beta@synthetic.example", "hot-lead"),
    ("gamma@synthetic.example", "warm"),
    ("gamma@synthetic.example", "blocked"),
    ("delta@synthetic.example", "cold"),
    ("epsilon@synthetic.example", "blocked"),
]

WS_B_TAGS = [
    ("alpha@synthetic.example", "b-only"),
    ("gamma@synthetic.example", "warm"),
    ("delta@synthetic.example", "warm"),
    ("epsilon@synthetic.example", "blocked"),
    ("zeta@synthetic.example", "warm"),
]

UNFILTERED_COUNT = len(LEADS)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    fc = sqlite3.connect(str(fdb))
    fc.execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, power_units INTEGER, phy_state TEXT, authority_status TEXT)")
    fc.executemany("INSERT INTO leads VALUES(?,?,?,?,?,?)", LEADS)
    fc.commit()
    fc.close()

    import app.workspace_api as wapi
    import app.workspaces as ws
    from app.tags import ensure_tags_schema
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))

    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, label TEXT, enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40, workspace_id INTEGER, created_at TEXT)")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0, sequence_id INTEGER, updated_at TEXT)")
    seed.execute("CREATE TABLE IF NOT EXISTS suppressions(email TEXT, created_at TEXT)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email=ACTOR_A)
    ensure_tags_schema(seed)
    seed.commit()
    seed.close()

    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_A)

    from app.main import app
    client = TestClient(app)
    yield client, out, fdb


def _workspace_ids(out):
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    ids = {r["slug"]: int(r["id"]) for r in conn.execute("SELECT id, slug FROM workspaces")}
    conn.close()
    assert "truck-provider" in ids and "cybersecurity" in ids
    return ids["truck-provider"], ids["cybersecurity"]


def _seed_two_workspaces(out, spec_a=("warm,hot-lead", "blocked"), spec_b=("warm", "")):
    ws_a, ws_b = _workspace_ids(out)
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, ?, 'owner', ?)", (ws_b, ACTOR_B, TS))
    conn.execute("INSERT INTO campaigns(id, name, active) VALUES (?, 'Workspace A Campaign', 0)", (CAMPAIGN_A,))
    conn.execute("INSERT INTO campaigns(id, name, active) VALUES (?, 'Workspace B Campaign', 0)", (CAMPAIGN_B,))
    for cid, wid, spec in ((CAMPAIGN_A, ws_a, spec_a), (CAMPAIGN_B, ws_b, spec_b)):
        conn.execute(
            """INSERT INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled,
               auto_enroll_enabled, audience_tags_include, audience_tags_exclude, created_at, updated_at)
               VALUES (?, ?, 'draft', 0, 0, ?, ?, ?, ?)""",
            (cid, wid, spec[0], spec[1], TS, TS),
        )
    for email, tag in WS_A_TAGS:
        conn.execute("INSERT INTO contact_tags(workspace_id, email, tag) VALUES (?, ?, ?)", (ws_a, email, tag))
    for email, tag in WS_B_TAGS:
        conn.execute("INSERT INTO contact_tags(workspace_id, email, tag) VALUES (?, ?, ?)", (ws_b, email, tag))
    conn.commit()
    conn.close()
    return ws_a, ws_b


def _preview_direct(out, fdb, campaign_id, filters):
    import app.workspaces as ws
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fdb),))
        return ws.audience_preview(conn, campaign_id, filters)
    finally:
        conn.close()


def _preview(client, campaign_id, query=""):
    r = client.get(f"/api/campaigns/{campaign_id}/audience-preview{query}")
    assert r.status_code == 200, r.text[:300]
    return r.json()


def test_workspace_a_preview_never_counts_workspace_b_rows(env, monkeypatch):
    client, out, fdb = env
    ws_a, ws_b = _seed_two_workspaces(out)
    assert ws_a != ws_b

    import app.google_auth as ga
    baseline_a = _preview(client, CAMPAIGN_A)
    assert baseline_a["delta"]["new_records"] == 2
    assert baseline_a["candidates_evaluated"] == 2
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_B)
    baseline_b = _preview(client, CAMPAIGN_B)
    assert baseline_b["delta"]["new_records"] == 3
    assert baseline_b["candidates_evaluated"] == 3
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_A)

    conn = sqlite3.connect(str(out))
    conn.execute(
        "INSERT INTO enrollments(workspace_id, campaign_id, dot_number, contact_email, status, enrolled_at, updated_at) VALUES (?, ?, 'D003', 'gamma@synthetic.example', 'active', ?, ?)",
        (ws_b, CAMPAIGN_B, TS, TS),
    )
    conn.commit()
    conn.close()

    assert _preview(client, CAMPAIGN_A) == baseline_a
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_B)
    assert _preview(client, CAMPAIGN_B)["delta"]["new_records"] == 2
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_A)

    denied = client.get(f"/api/campaigns/{CAMPAIGN_B}/audience-preview")
    assert denied.status_code == 403, denied.text[:200]
    denied_fill = client.post(f"/api/campaigns/{CAMPAIGN_B}/audience-fill?min_trucks=50")
    assert denied_fill.status_code == 403, denied_fill.text[:200]

    conn = sqlite3.connect(str(out))
    conn.execute("DELETE FROM enrollments WHERE campaign_id=?", (CAMPAIGN_B,))
    conn.execute("DELETE FROM contact_tags WHERE workspace_id=?", (ws_b,))
    conn.execute("DELETE FROM campaign_workspace_link WHERE campaign_id=?", (CAMPAIGN_B,))
    conn.execute("DELETE FROM campaigns WHERE id=?", (CAMPAIGN_B,))
    conn.commit()
    assert conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (CAMPAIGN_A,)).fetchone()[0] == 0
    conn.close()

    assert _preview(client, CAMPAIGN_A) == baseline_a
    assert _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": "warm,hot-lead", "tags_exclude": "blocked"})["delta"] == baseline_a["delta"]


def test_tag_filtering_include_exclude_comma_string_and_list_forms(env):
    client, out, fdb = env
    ws_a, _ = _seed_two_workspaces(out)

    unfiltered = _preview_direct(out, fdb, CAMPAIGN_A, {})
    assert unfiltered["delta"]["new_records"] == UNFILTERED_COUNT

    inc_comma = _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": " WARM , , hot-lead "})
    inc_list = _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": ["warm", "hot-lead"]})
    assert inc_comma["delta"]["new_records"] == inc_list["delta"]["new_records"] == 3
    assert inc_comma["unique_companies"] == inc_list["unique_companies"] == 3

    exc_comma = _preview_direct(out, fdb, CAMPAIGN_A, {"tags_exclude": "blocked,cold"})
    exc_list = _preview_direct(out, fdb, CAMPAIGN_A, {"tags_exclude": ["blocked", "cold"]})
    assert exc_comma["delta"]["new_records"] == exc_list["delta"]["new_records"] == 4

    both_comma = _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": "warm,hot-lead", "tags_exclude": "blocked, cold"})
    both_list = _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": ["warm", "hot-lead"], "tags_exclude": ["blocked", "cold"]})
    assert both_comma["delta"]["new_records"] == both_list["delta"]["new_records"] == 2
    assert _preview(client, CAMPAIGN_A, "?tags_include=warm,hot-lead&tags_exclude=blocked,cold")["delta"] == both_comma["delta"]

    assert _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": "b-only"})["delta"]["new_records"] == 0
    assert _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": "warm", "tags_exclude": "warm"})["delta"]["new_records"] == 0
    assert _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": "no-such-tag"})["delta"]["new_records"] == 0
    assert _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": [], "tags_exclude": []})["delta"] == unfiltered["delta"]


def test_preview_without_params_applies_stored_spec(env, monkeypatch):
    client, out, fdb = env
    _seed_two_workspaces(out)

    r = client.post(
        f"/api/campaigns/{CAMPAIGN_A}/audience-autofill",
        json={"enabled": True, "min_trucks": 50, "tags_include": "Warm, , , hot-lead", "tags_exclude": "BLOCKED"},
    )
    assert r.status_code == 200, r.text[:200]
    assert r.json()["tags_include"] == "warm,hot-lead"
    assert r.json()["tags_exclude"] == "blocked"

    fallback = _preview(client, CAMPAIGN_A)
    assert fallback["delta"]["new_records"] == 2
    assert fallback["delta"] == _preview_direct(
        out, fdb, CAMPAIGN_A, {"tags_include": "warm,hot-lead", "tags_exclude": "blocked"}
    )["delta"]

    conn = sqlite3.connect(str(out))
    conn.execute("UPDATE campaign_workspace_link SET audience_tags_include='', audience_tags_exclude='' WHERE campaign_id=?", (CAMPAIGN_A,))
    conn.commit()
    conn.close()

    cleared = _preview(client, CAMPAIGN_A)
    assert cleared["delta"]["new_records"] == UNFILTERED_COUNT
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_B)
    assert _preview(client, CAMPAIGN_B)["delta"]["new_records"] == 3
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_A)

    r2 = client.post(
        f"/api/campaigns/{CAMPAIGN_A}/audience-autofill",
        json={"enabled": True, "min_trucks": 50, "tags_include": "warm, hot-lead", "tags_exclude": "blocked"},
    )
    assert r2.status_code == 200, r2.text[:200]
    assert _preview(client, CAMPAIGN_A)["delta"] == fallback["delta"]


def test_no_tags_spec_matches_unfiltered_count(env, monkeypatch):
    client, out, fdb = env
    _seed_two_workspaces(out, spec_a=("", ""))

    preview = _preview(client, CAMPAIGN_A)
    assert preview["delta"]["new_records"] == UNFILTERED_COUNT
    assert preview["candidates_evaluated"] == UNFILTERED_COUNT
    assert preview["unique_companies"] == UNFILTERED_COUNT
    assert preview["delta"] == _preview_direct(out, fdb, CAMPAIGN_A, {"tags_include": "", "tags_exclude": ""})["delta"]
    assert _preview(client, CAMPAIGN_A, "?tags_include=&tags_exclude=")["delta"] == preview["delta"]
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: ACTOR_B)
    assert _preview(client, CAMPAIGN_B)["delta"]["new_records"] == 3


def test_fill_applies_spec_and_never_inserts_cross_workspace(env):
    client, out, fdb = env
    ws_a, ws_b = _seed_two_workspaces(out)

    conn = sqlite3.connect(str(out))
    conn.execute(
        "INSERT INTO enrollments(workspace_id, campaign_id, dot_number, contact_email, status, enrolled_at, updated_at) VALUES (?, ?, 'D006', 'zeta@synthetic.example', 'active', ?, ?)",
        (ws_b, CAMPAIGN_B, TS, TS),
    )
    conn.commit()
    conn.close()

    preview = _preview(client, CAMPAIGN_A)
    assert preview["delta"]["new_records"] == 2

    r = client.post(f"/api/campaigns/{CAMPAIGN_A}/audience-fill?min_trucks=50")
    assert r.status_code == 200, r.text[:200]
    assert r.json()["inserted"] == 2
    assert r.json()["total_enrolled"] == 2

    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT workspace_id, campaign_id, dot_number, contact_email FROM enrollments ORDER BY id").fetchall()
    got = [(x["workspace_id"], x["campaign_id"], x["dot_number"], x["contact_email"]) for x in rows]
    conn.close()
    assert set(got) == {
        (ws_a, CAMPAIGN_A, "D001", "alpha@synthetic.example"),
        (ws_a, CAMPAIGN_A, "D002", "beta@synthetic.example"),
        (ws_b, CAMPAIGN_B, "D006", "zeta@synthetic.example"),
    }
    assert len(got) == 3

    again = client.post(f"/api/campaigns/{CAMPAIGN_A}/audience-fill?min_trucks=50")
    assert again.json()["inserted"] == 0
    after = _preview(client, CAMPAIGN_A)
    assert after["delta"]["new_records"] == 0
    assert after["delta"]["already_enrolled_active"] == 2
