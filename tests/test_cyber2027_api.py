"""Endpoint integration: tenant enforcement, dry-run preview, enrollment policy,
status surface — through the real FastAPI stack."""
import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import cyber2027 as c27


@pytest.fixture(autouse=True)
def _post_warmup_policy_mode(monkeypatch):
    """These modules pin behavior under the standard post-warmup fleet policy
    (15+ band) they were written for. The warmup band itself — 10-14 eligible,
    15+ held-deferred, recheck never size-gated — is pinned explicitly in
    tests/test_cyber2027_warmup_band.py (operator directive Dec 31)."""
    monkeypatch.setattr(c27, "warmup_is_active", lambda conn, on_date=None: False)
from tests.test_cyber2027 import _manifest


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
    seed.commit()
    seed.close()
    yield TestClient(app), str(out)


def test_status_requires_auth(env, monkeypatch):
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    r = client.get("/api/cyber2027/status")
    assert r.status_code == 401


def test_status_authorized_shape(env):
    client, _ = env
    r = client.get("/api/cyber2027/status")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["program_key"] == c27.PROGRAM_KEY
    assert "business_counts" in body and "content_complete" in body


def test_import_validates_counts(env):
    client, _ = env
    m = _manifest()
    m["newsletters"] = m["newsletters"][:10]
    r = client.post("/api/cyber2027/import", json={"manifest": m})
    assert r.status_code == 200  # import endpoint returns ok:False in body, not 4xx
    assert not r.json()["ok"]


def test_import_full_manifest(env):
    client, db = env
    m = _manifest()
    r = client.post("/api/cyber2027/import", json={"manifest": m, "manifest_text": json.dumps(m, ensure_ascii=False)})
    assert r.status_code == 200 and r.json()["ok"], r.text[:300]
    conn = sqlite3.connect(db)
    n = conn.execute("SELECT count(*) FROM cyber2027_content").fetchone()[0]
    conn.close()
    assert n == 35


def test_import_viewer_denied(env, monkeypatch):
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "viewer@cyber.example.com")
    r = client.post("/api/cyber2027/import", json={"manifest": _manifest()})
    assert r.status_code == 403


def test_enroll_missing_dot_404s_or_holds(env):
    client, _ = env
    r = client.post("/api/cyber2027/enroll", json={"dot_number": "99999999", "permission_evidence": "doc"})
    assert r.status_code in (404, 503), r.text[:200]  # 503 acceptable pre-registry


def test_approvals_recorded(env):
    client, _ = env
    r = client.post("/api/cyber2027/approvals", json={"c3_pricing_confirmed": True})
    assert r.status_code == 200 and r.json()["approvals"]["c3_pricing_confirmed"] is True
    r2 = client.post("/api/cyber2027/approvals", json={"c2a_forecast_verified": True})
    # approvals accumulate, never clobber
    assert r2.json()["approvals"]["c3_pricing_confirmed"] is True


def test_preview_requires_dots(env):
    client, _ = env
    r = client.post("/api/cyber2027/preview", json={"dot_numbers": []})
    assert r.status_code == 422


def _registry(tmp_path, monkeypatch, rows):
    """Synthetic fmcsa registry with controlled fleet evidence."""
    reg_path = str(tmp_path / "fmcsa.db")
    reg = sqlite3.connect(reg_path)
    reg.execute(
        "CREATE TABLE leads (dot_number TEXT, legal_name TEXT, email_address TEXT, truck_units INTEGER,"
        " power_units INTEGER, usdot_status TEXT, carrier_operation TEXT, authority_status TEXT,"
        " authority_type TEXT, cargo_types TEXT, mcs150_date TEXT, phy_state TEXT, phy_country TEXT, classdef TEXT)"
    )
    for r in rows:
        reg.execute("INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", r)
    reg.commit()
    reg.close()
    monkeypatch.setenv("FMCSA_DB_PATH", reg_path)


def test_direct_api_cannot_lower_the_15(env, tmp_path, monkeypatch):
    """Spec proof: a direct API caller supplying doctored fleet numbers in the payload
    cannot enroll a sub-15 carrier — eligibility reads registry evidence only."""
    client, _ = env
    _registry(tmp_path, monkeypatch, [
        ("555001", "Small Carrier LLC", "small@example.org", 10, 10, "active", "interstate",
         "active", "common", "general freight", "2026-06-01", "IL", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
    ])
    r = client.post("/api/cyber2027/enroll", json={
        "dot_number": "555001",
        "permission_evidence": "signed engagement letter 2026-12-27",
        "truck_units": 99, "power_units": 99, "fleet_override": 99, "force": True,
    })
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body.get("outcome") in ("excluded", "held"), body
    assert "series_id" not in body or body.get("series_id") is None


def test_eligible_50_truck_carrier_enrolls_with_evidence(env, tmp_path, monkeypatch):
    """Positive control: a genuinely eligible carrier WITH documented permission enrolls."""
    client, _ = env
    _registry(tmp_path, monkeypatch, [
        ("555002", "Big Carrier LLC", "big@example.org", 55, 60, "active", "interstate",
         "active", "common", "general freight", "2026-06-01", "IL", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
    ])
    r = client.post("/api/cyber2027/enroll", json={
        "dot_number": "555002",
        "permission_evidence": "signed engagement letter 2026-12-27",
    })
    assert r.status_code == 200, r.text[:300]
    assert r.json().get("outcome") == "enrolled", r.json()


def test_enroll_without_permission_evidence_refused(env, tmp_path, monkeypatch):
    """Never create permission from silence: even an eligible carrier cannot enroll
    without documented explicit permission evidence."""
    client, _ = env
    _registry(tmp_path, monkeypatch, [
        ("555003", "Big Carrier 2 LLC", "big2@example.org", 55, 60, "active", "interstate",
         "active", "common", "general freight", "2026-06-01", "IL", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
    ])
    for evidence in ("", "   ", None):
        payload = {"dot_number": "555003", "permission_evidence": evidence}
        r = client.post("/api/cyber2027/enroll", json=payload)
        body = r.json()
        assert r.status_code in (200, 422), r.text[:200]
        assert body.get("outcome") != "enrolled", f"enrolled with evidence={evidence!r}: {body}"
