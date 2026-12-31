"""Autofill commit-phase proofs: mass enrollment under the blanket-attestation model.

Pins: per-business evidence recording, confirm/evidence validation, role enforcement,
repeat-safety through canonical dedupe, and that non-eligible verdicts never get series.
"""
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
from tests.test_cyber2027_api_surface import env as env_fixture  # noqa: F401
from tests.test_cyber2027_api_surface import _registry
from tests.test_cyber2027_autofill_plan import _row, _wait_job

EVIDENCE = "cold B2B opt-out regime — no prior relationship, batch attestation 2026-12-28"


def _commit(client, **overrides):
    payload = {"permission_evidence": EVIDENCE, "confirm": True}
    payload.update(overrides)
    return client.post("/api/cyber2027/autofill/commit", json=payload)


def test_commit_enrolls_with_per_business_evidence(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [
        _row("100", "Alpha Freight LLC", 60),
        _row("101", "Bravo Freight LLC", 75),
        _row("102", "No Email Freight LLC", 80, email=""),
    ])
    r = _commit(client)
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["counts"]["enrolled"] == 2, job["counts"]
    assert job["counts"]["excluded"] >= 1
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM cyber2027_business WHERE status='active'").fetchall()
    assert len(rows) == 2
    for row in rows:
        assert row["permission_evidence"] == EVIDENCE
        assert row["source"] == "autofill-batch"
    # each enrolled business has exactly one series at intro step 1
    for row in rows:
        s = conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (row["id"],)).fetchone()
        assert s is not None and s["intro_step"] == 1
    conn.close()


def test_commit_repeat_is_safe_no_duplicates(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("200", "Repeat Freight LLC", 60)])
    r1 = _commit(client)
    _wait_job(client, r1.json()["job_id"])
    r2 = _commit(client)
    job2 = _wait_job(client, r2.json()["job_id"])
    assert job2["counts"].get("enrolled", 0) == 0
    assert job2["counts"]["duplicate"] == 1
    conn = sqlite3.connect(dbp)
    n = conn.execute("SELECT count(*) FROM cyber2027_business WHERE status='active'").fetchone()[0]
    conn.close()
    assert n == 1


def test_commit_requires_confirm_true(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("300", "Confirm Freight LLC", 60)])
    assert _commit(client, confirm=False).status_code == 400
    assert _commit(client, confirm="yes").status_code == 400
    conn = sqlite3.connect(dbp)
    n = conn.execute("SELECT count(*) FROM cyber2027_business").fetchone()[0]
    conn.close()
    assert n == 0


def test_commit_requires_meaningful_evidence(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("400", "Evidence Freight LLC", 60)])
    assert _commit(client, permission_evidence="").status_code == 400
    assert _commit(client, permission_evidence="short").status_code == 400


def test_commit_requires_campaign_manager(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("500", "Role Freight LLC", 60)])
    conn = sqlite3.connect(dbp)
    conn.execute("UPDATE workspace_memberships SET role='analyst' WHERE workspace_id=2 AND user_email='stan@truckprovider.com'")
    conn.commit()
    conn.close()
    r = _commit(client)
    assert r.status_code == 403


def test_commit_multi_dot_business_enrolled_once(env_fixture, tmp_path, monkeypatch):
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [
        _row("600", "Multi Terminal Freight LLC", 60),
        _row("601", "Multi Terminal Freight LLC", 60),
    ])
    r = _commit(client)
    job = _wait_job(client, r.json()["job_id"])
    assert job["counts"]["enrolled"] + job["counts"]["duplicate"] == 2
    conn = sqlite3.connect(dbp)
    n = conn.execute("SELECT count(*) FROM cyber2027_business WHERE status='active'").fetchone()[0]
    conn.close()
    assert n == 1


def test_commit_creates_no_queue_rows(env_fixture, tmp_path, monkeypatch):
    """Enrollment is not sending — the commit must never dispatch or enqueue mail."""
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [_row("700", "Queue Freight LLC", 60)])
    r = _commit(client)
    _wait_job(client, r.json()["job_id"])
    conn = sqlite3.connect(dbp)
    n = conn.execute("SELECT count(*) FROM send_queue").fetchone()[0]
    conn.close()
    assert n == 0


def test_commit_enrolls_smallest_fleets_first(env_fixture, tmp_path, monkeypatch):
    """Operator directive Dec 31: smaller fleets are worked first, largest last.
    The scan order is fleet-ascending, so enrollment insertion order must be
    ascending power_units regardless of dot_number ordering."""
    client, dbp = env_fixture
    _registry(tmp_path, monkeypatch, [
        _row("300", "Huge Fleet LLC", 500),
        _row("301", "Small Fleet LLC", 20),
        _row("302", "Mid Fleet LLC", 100),
    ])
    r = _commit(client)
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["job_id"])
    assert job["status"] == "completed", job
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    names = [row["legal_name"] for row in conn.execute("SELECT legal_name FROM cyber2027_business ORDER BY id")]
    conn.close()
    assert names == ["Small Fleet LLC", "Mid Fleet LLC", "Huge Fleet LLC"], names
