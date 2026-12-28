"""OC-12: response-envelope contract proofs for key GET endpoints.

Pins required keys and stable JSON types for /api/leads, /api/ses/replies
(inbox), and /api/opportunities, plus the JSON error shape (detail).
"""
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def api(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa_leads.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_SECRET", raising=False)

    import app.main as main
    import app.outreach as outreach
    import app.ses as ses
    import app.workspace_api as wapi
    import app.workspaces as ws
    from app.opportunities import ensure_opportunities_schema

    monkeypatch.setattr(main, "DB_PATH", fdb)
    monkeypatch.setattr(main, "OUTREACH_DB_PATH", out)
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", out)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", out)
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ws, "FMCSA_DB_PATH", str(fdb))

    reg = sqlite3.connect(str(fdb))
    reg.execute(
        """CREATE TABLE leads(
            dot_number TEXT PRIMARY KEY, legal_name TEXT, dba_name TEXT, docket_number TEXT,
            email_address TEXT, phone TEXT, cell_phone TEXT, company_officer TEXT,
            qualifying_date TEXT, power_units INTEGER, phy_state TEXT, phy_country TEXT,
            fit_category TEXT, authority_status TEXT, usdot_status TEXT,
            has_email INTEGER, has_phone INTEGER, has_cell INTEGER,
            freight_tags TEXT, qualifying_source TEXT, contact_score REAL,
            cargo_types TEXT, exclusion_tags TEXT, authority_grant_date TEXT)"""
    )
    reg.execute(
        """INSERT INTO leads VALUES(
            '12345','SYNTHETIC CARRIER INC','','D123','ops@synthetic.test','5550100','',
            'A OFFICER',?,3,'TX','US','high_confidence','Active','',1,1,0,'[]','dot',1.0,'[]','[]','')""",
        (date.today().isoformat(),),
    )
    reg.commit()
    reg.close()

    outreach.init_outreach_db()
    conn = sqlite3.connect(str(out))
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    ws.ensure_workspace_schema(conn)
    ws.bootstrap_base_workspaces(conn, operator_email="owner@synthetic.test")
    ensure_opportunities_schema(conn)
    ws_ids = [r["id"] for r in conn.execute("SELECT id FROM workspaces ORDER BY id").fetchall()]
    conn.execute(
        "INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'owner@synthetic.test','owner','2026-01-01')",
        (ws_ids[0],),
    )
    conn.execute(
        """INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification)
           VALUES(1,'12345','reply@synthetic.test','subj','body','body','sender@synthetic.test','2026-01-01T10:00:00Z','positive')"""
    )
    conn.execute(
        """INSERT INTO opportunities(workspace_id,dot_number,stage,value_cents,created_at,updated_at,opened_at)
           VALUES(?,'12345','open',50000,'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')""",
        (ws_ids[0],),
    )
    conn.commit()
    conn.close()

    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@synthetic.test")
    return TestClient(main.app), ws_ids


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _assert_error(response, expected_status):
    assert response.status_code == expected_status, response.text[:300]
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert isinstance(body, dict)
    assert "detail" in body
    detail = body["detail"]
    assert isinstance(detail, (str, list)) and detail
    if isinstance(detail, list):
        assert all(isinstance(item, dict) and "msg" in item for item in detail)


def test_leads_envelope_stable(api):
    client, _ = api
    response = client.get("/api/leads")
    assert response.status_code == 200, response.text[:300]
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert isinstance(body, dict)
    assert set(body) == {"rows", "total", "page", "page_size", "pages"}
    assert isinstance(body["rows"], list)
    assert all(_is_int(body[k]) for k in ("total", "page", "page_size", "pages"))
    assert body["pages"] == max((body["total"] + body["page_size"] - 1) // body["page_size"], 1)
    assert len(body["rows"]) == 1
    row = body["rows"][0]
    assert isinstance(row, dict)
    assert {"dot_number", "legal_name", "power_units", "qualifying_date", "outreach_status"} <= set(row)
    assert isinstance(row["dot_number"], str)
    assert isinstance(row["legal_name"], str)
    assert row["power_units"] is None or _is_int(row["power_units"])
    assert row["qualifying_date"] is None or isinstance(row["qualifying_date"], str)
    assert row["outreach_status"] is None or isinstance(row["outreach_status"], str)


def test_inbox_envelope_stable(api):
    client, _ = api
    response = client.get("/api/ses/replies?limit=100")
    assert response.status_code == 200, response.text[:300]
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert isinstance(body, dict)
    assert set(body) == {"rows", "recent_count"}
    assert isinstance(body["rows"], list)
    assert _is_int(body["recent_count"])
    assert len(body["rows"]) == 1
    row = body["rows"][0]
    assert isinstance(row, dict)
    assert {
        "id", "dot_number", "sender", "subject", "snippet", "account_email",
        "created_at", "classification", "company_name", "opens", "sends", "positive_unworked",
    } <= set(row)
    assert _is_int(row["id"])
    assert isinstance(row["dot_number"], str)
    assert isinstance(row["sender"], str)
    assert isinstance(row["classification"], str)
    assert all(_is_int(row[k]) for k in ("opens", "sends", "positive_unworked"))
    if "sla" in row:
        assert isinstance(row["sla"], dict)


def test_opportunities_list_envelope_stable(api):
    client, ws_ids = api
    response = client.get(f"/api/opportunities?workspace={ws_ids[0]}")
    assert response.status_code == 200, response.text[:300]
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert isinstance(body, dict)
    assert set(body) == {"opportunities", "summary", "stages"}
    assert isinstance(body["opportunities"], list)
    assert isinstance(body["stages"], list)
    assert body["stages"] == ["open", "qualified", "proposal", "won", "lost"]
    summary = body["summary"]
    assert isinstance(summary, dict)
    assert set(summary) == {"stages", "stale_count", "total_count", "total_value_cents"}
    assert all(_is_int(summary[k]) for k in ("stale_count", "total_count", "total_value_cents"))
    assert isinstance(summary["stages"], dict)
    assert set(summary["stages"]) == set(body["stages"])
    for stage_summary in summary["stages"].values():
        assert isinstance(stage_summary, dict)
        assert set(stage_summary) == {"count", "value_cents"}
        assert all(_is_int(v) for v in stage_summary.values())
    assert len(body["opportunities"]) == 1
    opp = body["opportunities"][0]
    assert isinstance(opp, dict)
    assert {
        "id", "workspace_id", "dot_number", "stage", "value_cents",
        "opened_at", "created_at", "updated_at",
    } <= set(opp)
    assert _is_int(opp["id"]) and _is_int(opp["workspace_id"])
    assert isinstance(opp["dot_number"], str) and isinstance(opp["stage"], str)
    assert opp["value_cents"] is None or _is_int(opp["value_cents"])
    assert isinstance(opp["created_at"], str) and isinstance(opp["updated_at"], str)


def test_validation_errors_are_json_with_detail(api):
    client, ws_ids = api
    _assert_error(client.get("/api/leads?page=notanint"), 422)
    _assert_error(client.get("/api/ses/replies?limit=notanint"), 422)
    _assert_error(client.get("/api/opportunities?workspace=notanint"), 422)


def test_leads_missing_db_error_is_json_with_detail(api, tmp_path, monkeypatch):
    client, _ = api
    import app.main as main
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "missing.db")
    _assert_error(client.get("/api/leads"), 503)


def test_opportunities_auth_errors_are_json_with_detail(api, monkeypatch):
    client, ws_ids = api
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: None)
    _assert_error(client.get(f"/api/opportunities?workspace={ws_ids[0]}"), 401)
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@synthetic.test")
    _assert_error(client.get(f"/api/opportunities?workspace={ws_ids[1]}"), 403)
