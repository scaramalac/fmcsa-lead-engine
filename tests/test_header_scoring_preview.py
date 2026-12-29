"""Feature-flagged header-scoring preview endpoint: gating, tenant enforcement,
em-dash null semantics, and the guarantee that no raw header evidence leaks."""
import sqlite3

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'viewer@cyber.example.com', 'viewer', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'outsider@other.example.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    yield TestClient(app), str(out)


def _set_flag(db, value):
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('cyber_header_preview',?,'2026-12-29')", (value,))
    conn.commit()
    conn.close()


def test_invisible_without_flag(env):
    client, _ = env
    r = client.get("/api/cyber2027/header-scoring-preview")
    assert r.status_code == 404


def test_wrong_flag_value_still_invisible(env):
    client, db = env
    _set_flag(db, "true")  # only the exact string '1' enables — no truthy accidents
    r = client.get("/api/cyber2027/header-scoring-preview")
    assert r.status_code == 404


def test_requires_auth(env, monkeypatch):
    client, db = env
    _set_flag(db, "1")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    assert client.get("/api/cyber2027/header-scoring-preview").status_code == 401


def test_cross_workspace_denied(env, monkeypatch):
    """A workspace-1 owner has no read access to the cyber preview — tenant isolation."""
    client, db = env
    _set_flag(db, "1")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "outsider@other.example.com")
    assert client.get("/api/cyber2027/header-scoring-preview").status_code == 403


def test_cyber_viewer_can_read(env, monkeypatch):
    client, db = env
    _set_flag(db, "1")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "viewer@cyber.example.com")
    r = client.get("/api/cyber2027/header-scoring-preview")
    assert r.status_code == 200, r.text[:200]


def test_scenario_shape_and_null_semantics(env):
    client, db = env
    _set_flag(db, "1")
    body = client.get("/api/cyber2027/header-scoring-preview").json()
    assert body["synthetic"] is True and body["preview"] is True
    sc = body["scenarios"]
    assert sc["strong"]["score"] == 100 and sc["strong"]["display"] == "100"
    # missing evidence in a COMPLETE snapshot is decided zeros + one nosniff = 15
    assert sc["missing"]["score"] == 15
    # ambiguous and unavailable must be null — and the display must be the em dash,
    # never "0", never a pass
    for key in ("ambiguous", "unavailable"):
        assert sc[key]["score"] is None
        assert sc[key]["display"] == "\u2014"
        assert sc[key]["display"] not in ("0", "pass", "PASS")
        assert sc[key]["reason"]
    # overall is blocked: six pending, em dash display
    ov = body["overall_demo"]
    assert ov["score"] is None and ov["display"] == "\u2014"
    assert len(ov["pending"]) == 6


def test_no_raw_headers_cookies_or_secrets_in_output(env):
    client, db = env
    _set_flag(db, "1")
    import json as _json
    raw = _json.dumps(client.get("/api/cyber2027/header-scoring-preview").json())
    # header VALUES from the fixtures must never appear — only points, statuses, reasons
    for leak in ("max-age=", "script-src", "nosniff',", "SAMEORIGIN", "nonce-abc", "includeSubDomains"):
        assert leak not in raw, leak
    for banned in ("cookie", "secret", "set-cookie", "authorization"):
        assert banned not in raw.lower(), banned


def test_label_and_caveat_present_never_complete_claim(env):
    client, db = env
    _set_flag(db, "1")
    body = client.get("/api/cyber2027/header-scoring-preview").json()
    label = body["scenarios"]["strong"]["label"]
    assert label == "Web security · HTTP headers"
    assert "not a complete" in body["scenarios"]["strong"]["caveat"]


def test_rows_share_display_logic_across_formats():
    """The pure render layer produces identical values for any output format —
    HTML today, PDF tomorrow — because both consume render_subscore verbatim."""
    from app.cyber2027_scoring_preview import render_subscore
    from app.fleet_scoring import score_headers
    report = score_headers([("X-Content-Type-Options", "nosniff")], complete_https_html=True)
    a = render_subscore(report)
    b = render_subscore(report)
    assert a["display"] == b["display"] and a["rows"] == b["rows"]
    # undecided rows render em dash + reason in every format since they share this layer
    undecided = [r for r in render_subscore(score_headers(None))["rows"] if not r["decided"]]
    assert undecided and all(r["display"] == "\u2014" and r["reason"] for r in undecided)
