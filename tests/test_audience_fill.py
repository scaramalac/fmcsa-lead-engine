"""Audience fill: biggest-fleets-first enrollment, capacity-proportional, idempotent,
suppression-aware, enrollment-only (never sends)."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    # seed a fake registry with mixed fleet sizes
    fc = sqlite3.connect(str(fdb))
    fc.execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, power_units INTEGER, phy_state TEXT)")
    rows = [
        ("BIG1", "Mega Fleet One", "ops@mega1.com", 500),
        ("BIG2", "Mega Fleet Two", "ops@mega2.com", 300),
        ("MID1", "Mid Fifty", "ops@mid50.com", 50),
        ("MID2", "Mid Fiftynoemail", "", 60),
        ("SMALL1", "Small Five", "ops@small.com", 5),
        ("BIG3", "Mega Fleet Three", "ops@mega3.com", 200),
    ]
    fc.executemany("INSERT INTO leads VALUES(?,?,?,?,?)", [(d, n, e, p, "TX") for d, n, e, p in rows])
    fc.commit()
    fc.close()
    # point the workspace api at the disposable db pair
    import app.workspace_api as wapi
    import app.workspaces as ws
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, label TEXT, enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40, workspace_id INTEGER, created_at TEXT)")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0, sequence_id INTEGER, updated_at TEXT)")
    seed.execute("CREATE TABLE IF NOT EXISTS suppressions(email TEXT, created_at TEXT)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    from app.main import app
    client = TestClient(app)
    yield client, out


def test_fill_biggest_first_idempotent(env, monkeypatch):
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    # 4 carriers at 50+ with email (MID2 has none, SMALL1 too small)
    assert body["inserted"] == 4
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    got = conn.execute("SELECT dot_number FROM enrollments WHERE campaign_id=2 ORDER BY dot_number").fetchall()
    assert sorted(g[0] for g in got) == ["BIG1", "BIG2", "BIG3", "MID1"]
    # biggest-first ordering is by insertion order
    order = conn.execute("SELECT dot_number FROM enrollments WHERE campaign_id=2 ORDER BY id").fetchall()
    assert [o[0] for o in order] == ["BIG1", "BIG2", "BIG3", "MID1"]
    conn.close()
    # idempotent: second fill adds nothing
    r2 = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    assert r2.json()["inserted"] == 0


def test_fill_respects_suppressions(env, monkeypatch):
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    try:
        conn.execute("INSERT INTO suppressions(email, created_at) VALUES ('ops@mega1.com', '2026-01-01')")
    except Exception:
        pass
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    conn = sqlite3.connect(str(out))
    try:
        n = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=2 AND dot_number='BIG1'").fetchone()[0]
        supp_exists = conn.execute("SELECT count(*) FROM sqlite_master WHERE name='suppressions'").fetchone()[0]
        if supp_exists:
            assert n == 0, "suppressed contact must never be enrolled"
    finally:
        conn.close()

def test_auto_fill_only_active_auto_enroll(env, monkeypatch):
    """the worker pass fills campaigns whose link is active + auto_enroll, and nothing else."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    # campaign 2: active + auto — should fill. campaign 3: draft — must not. campaign 4: active but auto off — must not.
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Auto Campaign', 0)")
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (3, 'Draft Campaign', 0)")
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (4, 'Manual Campaign', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_autofill, created_at, updated_at) VALUES (2, ?, 'active', 0, 1, 1, '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_autofill, created_at, updated_at) VALUES (3, ?, 'draft', 0, 1, 1, '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_autofill, created_at, updated_at) VALUES (4, ?, 'active', 0, 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    conn.commit()
    conn.close()
    import app.workspace_api as wapi
    monkeypatch.setattr(wapi, "connect", lambda: sqlite3.connect(str(out)))
    r = wapi.auto_fill_due_campaigns()
    filled_ids = [f["campaign_id"] for f in r["filled"]]
    assert filled_ids == [2], f"only the active+auto campaign should fill, got {filled_ids}"
    conn = sqlite3.connect(str(out))
    n2 = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=2").fetchone()[0]
    n3 = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=3").fetchone()[0]
    n4 = conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=4").fetchone()[0]
    conn.close()
    assert n2 == 4  # the 4 registry carriers at 50+ with email
    assert n3 == 0 and n4 == 0
    # idempotent on re-run
    r2 = wapi.auto_fill_due_campaigns()
    assert r2["filled"] == []


def test_auto_fill_uses_warmup_effective_capacity(env, monkeypatch):
    """capacity sizing must be warmup-effective, not nominal — Stan's spec is
    'based on sending capability', and capability during warmup is the ramp cap."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Auto Campaign', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_autofill, created_at, updated_at) VALUES (2, ?, 'active', 0, 1, 1, '2026-01-01', '2026-01-01')", (wsid,))
    # enabled sender at warmup day 0: nominal 100 but effective 8
    from datetime import date
    today = date.today().isoformat()
    try:
        conn.execute("ALTER TABLE sender_accounts ADD COLUMN warmup_enabled INTEGER NOT NULL DEFAULT 0")
    except Exception:
        pass
    try:
        conn.execute("ALTER TABLE sender_accounts ADD COLUMN ramp_start TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass
    conn.execute("INSERT INTO sender_accounts(sender_email, enabled, daily_limit, workspace_id, warmup_enabled, ramp_start, created_at) VALUES ('w@cyber.example.com', 1, 100, ?, 1, ?, ?)", (wsid, today, today))
    conn.commit()
    conn.close()
    import app.workspace_api as wapi
    monkeypatch.setattr(wapi, "connect", lambda: sqlite3.connect(str(out)))
    r = wapi.auto_fill_due_campaigns()
    assert r["filled"], "campaign should have filled"
    assert r["filled"][0]["capacity_per_day"] == 8, f"expected warmup-effective 8/day, got {r['filled'][0]['capacity_per_day']}"

def test_autofill_config_endpoint_owner_only(env, monkeypatch):
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Cfg Campaign', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-autofill", json={"enabled": True, "min_trucks": 75})
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["audience_autofill"] is True and body["min_trucks"] == 75
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT audience_autofill, audience_min_trucks FROM campaign_workspace_link WHERE campaign_id=2").fetchone()
    conn.close()
    assert int(row["audience_autofill"]) == 1 and int(row["audience_min_trucks"]) == 75
    # off again
    r2 = client.post("/api/campaigns/2/audience-autofill", json={"enabled": False})
    assert r2.json()["audience_autofill"] is False

def test_fill_tag_exclude_removes_tagged(env, monkeypatch):
    """P17: an exclude tag on the campaign spec drops tagged contacts from the fill —
    identical semantics to the preview, so what the operator saw is what enrolls."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_tags_exclude, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, 'bad-fit', '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("CREATE TABLE IF NOT EXISTS contact_tags(workspace_id INTEGER, email TEXT, tag TEXT)")
    conn.execute("INSERT INTO contact_tags VALUES(?, 'ops@mega1.com', 'bad-fit')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    assert r.status_code == 200, r.text[:200]
    conn = sqlite3.connect(str(out))
    emails = {row[0] for row in conn.execute("SELECT contact_email FROM enrollments WHERE campaign_id=2").fetchall()}
    conn.close()
    assert "ops@mega1.com" not in emails, emails  # the tagged mega-fleet is excluded
    assert "ops@mega2.com" in emails and "ops@mega3.com" in emails


def test_fill_tag_include_requires_membership(env, monkeypatch):
    """P17: with include tags configured, only contacts carrying at least one include tag
    enroll — the tiered-campaign primitive (e.g. a warm-leads-only second pass)."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Warm Pass', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_tags_include, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, 'opened-no-reply', '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("CREATE TABLE IF NOT EXISTS contact_tags(workspace_id INTEGER, email TEXT, tag TEXT)")
    conn.execute("INSERT INTO contact_tags VALUES(?, 'ops@mega2.com', 'opened-no-reply')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-fill?min_trucks=50")
    assert r.status_code == 200, r.text[:200]
    conn = sqlite3.connect(str(out))
    emails = {row[0] for row in conn.execute("SELECT contact_email FROM enrollments WHERE campaign_id=2").fetchall()}
    conn.close()
    assert emails == {"ops@mega2.com"}, emails  # only the tagged contact qualifies


def test_autofill_config_stores_tag_spec(env, monkeypatch):
    """the config endpoint persists the tag spec on the link, cleaned and bounded."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Spec Camp', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, created_at, updated_at) VALUES (2, ?, 'draft', '2026-01-01', '2026-01-01')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.post("/api/campaigns/2/audience-autofill", json={"enabled": True, "min_trucks": 100, "tags_include": "Warm, ,warm,, HOT-LEAD", "tags_exclude": ["Bad-Fit"]})
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["tags_include"] == "warm,hot-lead", body  # deduped, lowercased, blanks dropped
    assert body["tags_exclude"] == "bad-fit"
    conn = sqlite3.connect(str(out))
    row = conn.execute("SELECT audience_tags_include, audience_tags_exclude FROM campaign_workspace_link WHERE campaign_id=2").fetchone()
    conn.close()
    assert row[0] == "warm,hot-lead" and row[1] == "bad-fit"

def test_preview_applies_explicit_tag_params(env, monkeypatch):
    """browser-verified gap fix: the preview HTTP endpoint was structurally tag-blind while
    fill applied tags. explicit query params must now filter the preview counts."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("CREATE TABLE IF NOT EXISTS contact_tags(workspace_id INTEGER, email TEXT, tag TEXT)")
    conn.execute("INSERT INTO contact_tags VALUES(?, 'ops@mega1.com', 'bad-fit')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r_all = client.get("/api/campaigns/2/audience-preview?min_power_units=50")
    assert r_all.status_code == 200, r_all.text[:200]
    r_exc = client.get("/api/campaigns/2/audience-preview?min_power_units=50&tags_exclude=bad-fit")
    assert r_exc.status_code == 200, r_exc.text[:200]
    a, x = r_all.json()["delta"]["new_records"], r_exc.json()["delta"]["new_records"]
    assert isinstance(a, int) and isinstance(x, int), (r_all.json(), r_exc.json())
    assert x == a - 1, (a, x)  # exactly mega1 excluded — mega2 remains


def test_preview_falls_back_to_stored_spec(env, monkeypatch):
    """with no explicit params the preview must reflect the link's stored autofill spec —
    what a fill would do right now."""
    client, out = env
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.execute("INSERT OR IGNORE INTO campaigns(id, name, active) VALUES (2, 'Carrier Security Services', 0)")
    conn.execute("INSERT OR IGNORE INTO campaign_workspace_link(campaign_id, workspace_id, lifecycle, sending_enabled, auto_enroll_enabled, audience_tags_exclude, created_at, updated_at) VALUES (2, ?, 'draft', 0, 0, 'bad-fit', '2026-01-01', '2026-01-01')", (wsid,))
    conn.execute("CREATE TABLE IF NOT EXISTS contact_tags(workspace_id INTEGER, email TEXT, tag TEXT)")
    conn.execute("INSERT INTO contact_tags VALUES(?, 'ops@mega1.com', 'bad-fit')", (wsid,))
    conn.commit()
    conn.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.get("/api/campaigns/2/audience-preview?min_power_units=50")
    assert r.status_code == 200, r.text[:200]
    # mega1 is the only bad-fit carrier — the stored spec must exclude it even with no
    # explicit params. the unfiltered baseline is 5 (proven in the sibling test), so the
    # stored-spec count must be exactly one less, and lower than the unfiltered probe.
    assert r.json()["delta"]["new_records"] == 4, r.json()["delta"]

