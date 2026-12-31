"""P0 CMS — draft/publish/version/rollback. Invariants: drafts never public,
publish archives history, rollback is itself a new version, allowlist caps exposure."""
import os
import sqlite3
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.cyber2027_api as api
    monkeypatch.setattr(api, "_enforce", lambda conn, request, minimum="recruiter": ("op@test.com", 1))
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


@pytest.fixture()
def pub(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    import app.fleetscore.routes as rt
    app = FastAPI()
    app.include_router(rt.router)
    return TestClient(app)


def _write(c, key, text):
    return c.put(f"/api/cyber2027/content/{key}", json={"text": text})


def test_draft_never_public(ops, pub):
    _write(ops, "hero.A.headline", "Draft headline only")
    assert pub.get("/score/api/content").json()["content"] == {}


def test_publish_then_public(ops, pub):
    _write(ops, "hero.A.headline", "The published headline")
    r = ops.post("/api/cyber2027/content/hero.A.headline/publish")
    assert r.status_code == 200 and r.json()["version"] == 1
    content = pub.get("/score/api/content").json()["content"]
    assert content.get("hero.A.headline") == "The published headline"


def test_publish_archives_prior_version(ops):
    _write(ops, "faq.headline", "Version one text")
    ops.post("/api/cyber2027/content/faq.headline/publish")
    _write(ops, "faq.headline", "Version two text")
    ops.post("/api/cyber2027/content/faq.headline/publish")
    versions = ops.get("/api/cyber2027/content/faq.headline/versions").json()["versions"]
    assert len(versions) == 1  # v1 archived; v2 is current (not in archive)
    assert versions[0]["text"] == "Version one text"
    assert versions[0]["version"] == 1


def test_rollback_is_new_version_not_rewrite(ops, pub):
    _write(ops, "calc.headline", "Original")
    ops.post("/api/cyber2027/content/calc.headline/publish")
    _write(ops, "calc.headline", "Changed")
    ops.post("/api/cyber2027/content/calc.headline/publish")
    r = ops.post("/api/cyber2027/content/calc.headline/rollback/1")
    assert r.status_code == 200
    assert r.json()["version"] == 3  # rollback increments — audit trail complete
    content = pub.get("/score/api/content").json()["content"]
    assert content.get("calc.headline") == "Original"


def test_publish_without_draft_rejected(ops):
    assert ops.post("/api/cyber2027/content/hero.B.headline/publish").status_code == 409


def test_angle_brackets_rejected(ops):
    assert _write(ops, "hero.A.headline", "Bad <b>markup</b> here").status_code == 400


def test_key_shape_validated(ops):
    assert _write(ops, "BAD KEY!!", "some text").status_code in (400, 422)
    assert _write(ops, "x", "some text").status_code in (400, 422)


def test_non_allowlisted_key_never_public(ops, pub):
    """Even if an operator writes an internal-sounding key, the public endpoint
    only exposes keys in the allowlist — internal records can't leak."""
    _write(ops, "internal.secret-note", "operator private note")
    ops.post("/api/cyber2027/content/internal.secret-note/publish")
    content = pub.get("/score/api/content").json()["content"]
    assert "internal.secret-note" not in content


def test_rollback_missing_version_404(ops):
    _write(ops, "proof.headline", "Some text")
    ops.post("/api/cyber2027/content/proof.headline/publish")
    assert ops.post("/api/cyber2027/content/proof.headline/rollback/99").status_code == 404


def test_version_history_audit_fields(ops):
    _write(ops, "score.headline", "V1")
    ops.post("/api/cyber2027/content/score.headline/publish")
    _write(ops, "score.headline", "V2")
    ops.post("/api/cyber2027/content/score.headline/publish")
    versions = ops.get("/api/cyber2027/content/score.headline/versions").json()["versions"]
    assert versions[0]["published_by"] == "op@test.com"
    assert versions[0]["published_at"] > 0
