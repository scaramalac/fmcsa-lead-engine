"""Autofill plan-phase proofs: the read-only mass-eligibility scan.

Pins the safety contract — the plan scan NEVER enrolls, NEVER writes business rows —
plus counting correctness, dedupe behavior, idempotency, authz and restartability.
"""
import json
import sqlite3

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
from tests.test_cyber2027_api_surface import env as env_fixture  # noqa: F401  (shared fixture)
from tests.test_cyber2027_api_surface import _registry


def _row(dot, name, units, email="ops@example.com", state="TX", status="ACTIVE",
         authority="active", mcs="2026-06-01", cargo='["General Freight"]'):
    # column order must match tests.test_cyber2027_api_surface._registry's CREATE TABLE:
    # dot_number, legal_name, email_address, truck_units, power_units, usdot_status,
    # carrier_operation, authority_status, authority_type, cargo_types, mcs150_date, phy_state, phy_country, classdef
    return (dot, name, email, units, units, status, "property", authority, "common property",
            cargo, mcs, state, "US", "AUTHORIZED FOR HIRE - PROPERTY")


def _wait_job(client, job_id, tries=200):
    import time
    for _ in range(tries):
        r = client.get(f"/api/cyber2027/autofill/jobs/{job_id}")
        if r.status_code == 200 and r.json()["status"] in ("completed", "failed"):
            return r.json()
        time.sleep(0.05)
    raise AssertionError("job never settled")


def test_plan_counts_verdicts_and_never_enrolls(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [
        _row("100", "Alpha Freight LLC", 60),
        _row("101", "Bravo Freight LLC", 75),
        _row("102", "Tiny Carrier LLC", 14),  # warmup band (10-14) IS scanned since the warmup-fleet-band widening — but ineligible when warmup is inactive
        _row("103", "No Email Freight LLC", 80, email=""),
    ])
    r = client.post("/api/cyber2027/autofill/plan")
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["job_id"])
    assert job["status"] == "completed", job
    c = job["counts"]
    # audit/warmup-band contract: the scan shortlists power_units>=10 so warmup-band rows reach
    # the policy evaluation; the 14-truck row is scanned but ineligible outside warmup.
    assert c["scanned"] == 4
    assert c["eligible"] == 2, c
    # the no-email carrier is EXCLUDED (verified engine behavior: 'no usable business email')
    assert c.get("excluded", 0) >= 1, c
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    n = conn.execute("SELECT count(*) FROM cyber2027_business").fetchone()[0]
    conn.close()
    assert n == 0, "the plan scan must NEVER write business rows — enrollment is the commit phase only"


def test_plan_collapses_multi_dot_businesses(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    # same legal name + state, different DOTs = one business
    _registry(tmp_path, monkeypatch, [
        _row("200", "Multi Terminal Freight LLC", 60, state="TX"),
        _row("201", "Multi Terminal Freight LLC", 60, state="TX"),
        _row("202", "Other Freight LLC", 60, state="TX"),
    ])
    r = client.post("/api/cyber2027/autofill/plan")
    job = _wait_job(client, r.json()["job_id"])
    c = job["counts"]
    assert c["multi_dot_collapsed"] == 1, c
    assert c["eligible"] == 2, c


def test_plan_marks_already_enrolled_as_duplicate(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("300", "Enrolled Freight LLC", 60)])
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    c27.ensure_cyber2027_schema(conn)
    from tests.test_cyber2027_api_surface import _seed_business
    _seed_business(conn, wsid=2, dot="300", legal="Enrolled Freight LLC", email="ops@example.com")
    conn.commit()
    conn.close()
    r = client.post("/api/cyber2027/autofill/plan")
    job = _wait_job(client, r.json()["job_id"])
    assert job["counts"]["already_enrolled_duplicate"] == 1, job["counts"]
    assert job["counts"].get("eligible", 0) == 0


def test_plan_idempotency_key_returns_same_job(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("400", "Idem Freight LLC", 60)])
    r1 = client.post("/api/cyber2027/autofill/plan", headers={"x-idempotency-key": "k-1"})
    j1 = r1.json()["job_id"]
    _wait_job(client, j1)
    r2 = client.post("/api/cyber2027/autofill/plan", headers={"x-idempotency-key": "k-1"})
    assert r2.json()["job_id"] == j1
    assert r2.json().get("resumed") is True


def test_plan_requires_auth(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("500", "Auth Freight LLC", 60)])
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    r = client.post("/api/cyber2027/autofill/plan")
    assert r.status_code == 401


def test_plan_requires_membership(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("600", "Member Freight LLC", 60)])
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "outsider@example.com")
    r = client.post("/api/cyber2027/autofill/plan")
    assert r.status_code == 403


def test_plan_samples_are_capped_and_informative(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    rows = [_row(str(700 + i), f"Sample Freight {i} LLC", 60) for i in range(60)]
    _registry(tmp_path, monkeypatch, rows)
    r = client.post("/api/cyber2027/autofill/plan")
    job = _wait_job(client, r.json()["job_id"])
    samples = job["samples"].get("eligible") or []
    assert 0 < len(samples) <= 50
    assert all("dot" in s and "legal_name" in s for s in samples[:3])


def test_job_status_is_workspace_scoped(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("800", "Scoped Freight LLC", 60)])
    r = client.post("/api/cyber2027/autofill/plan")
    job_id = r.json()["job_id"]
    _wait_job(client, job_id)
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    # point the job at a different workspace — the status endpoint must 404 it
    conn.execute("UPDATE cyber2027_autofill_job SET workspace_id=3 WHERE id=?", (job_id,))
    conn.commit()
    conn.close()
    r2 = client.get(f"/api/cyber2027/autofill/jobs/{job_id}")
    assert r2.status_code == 404
