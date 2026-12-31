"""P0 landing video slots — config-gated media serving. Core invariants: only
operator-configured files can ever be served, traversal is impossible by construction,
missing media degrades to honest empty-states."""
import json
import os
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    (media / "fraud.mp4").write_bytes(b"\x00" * 2048)
    (media / "fraud.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:02.000\nSynthetic", encoding="utf-8")
    (media / "fraud.txt").write_text("Synthetic transcript.", encoding="utf-8")
    (media / "poster.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)
    monkeypatch.setenv("SCORE_MEDIA_DIR", str(media))
    monkeypatch.setenv("SCORE_VIDEO_SLOTS", json.dumps({
        "fraud-awareness": {"file": "fraud.mp4", "poster": "poster.jpg", "captions": "fraud.vtt",
                            "transcript": "fraud.txt", "duration": 40}
    }))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    import app.fleetscore.routes as rt
    monkeypatch.setattr(rt, "_MEDIA_DIR", media)
    app = FastAPI()
    app.include_router(rt.router)
    return TestClient(app, base_url="https://testserver")


def test_config_lists_only_existing_media(env):
    data = env.get("/score/api/video-config").json()
    assert "fraud-awareness" in data["slots"]
    slot = data["slots"]["fraud-awareness"]
    assert slot["url"] == "/score/api/media/fraud.mp4"
    assert slot["captionsUrl"].endswith("fraud.vtt")
    assert slot["duration"] == 40


def test_configured_file_serves(env):
    r = env.get("/score/api/media/fraud.mp4")
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4"


def test_unconfigured_file_never_serves(env):
    """A file present on disk but absent from operator config is invisible."""
    import app.fleetscore.routes as rt
    (rt._MEDIA_DIR / "secret.mp4").write_bytes(b"\x00" * 100)
    assert env.get("/score/api/media/secret.mp4").status_code == 404


def test_traversal_impossible(env):
    assert env.get("/score/api/media/..%2F..%2Fetc%2Fpasswd").status_code in (404, 422)
    assert env.get("/score/api/media/../routes.py").status_code in (404, 422)
    assert env.get("/score/api/media/subdir/file.mp4").status_code in (404, 422)


def test_missing_media_degrades_honestly(tmp_path, monkeypatch):
    """Config pointing at a nonexistent file → slot absent from config response,
    never a broken player."""
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SCORE_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("SCORE_VIDEO_SLOTS", json.dumps({"fraud-awareness": {"file": "ghost.mp4"}}))
    import app.fleetscore.routes as rt
    monkeypatch.setattr(rt, "_MEDIA_DIR", tmp_path)
    app = FastAPI()
    app.include_router(rt.router)
    c = TestClient(app)
    data = c.get("/score/api/video-config").json()
    assert "fraud-awareness" not in data["slots"]


def test_invalid_config_json_safe(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SCORE_VIDEO_SLOTS", "{not json")
    import app.fleetscore.routes as rt
    app = FastAPI()
    app.include_router(rt.router)
    c = TestClient(app)
    assert c.get("/score/api/video-config").json()["slots"] == {}


def test_no_config_empty_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "s.db"))
    monkeypatch.delenv("SCORE_VIDEO_SLOTS", raising=False)
    import app.fleetscore.routes as rt
    app = FastAPI()
    app.include_router(rt.router)
    c = TestClient(app)
    assert c.get("/score/api/video-config").json()["slots"] == {}
