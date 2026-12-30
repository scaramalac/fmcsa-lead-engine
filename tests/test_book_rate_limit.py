"""Dedicated abuse-throttle tests for /book session + progress endpoints (OC-5 finding)."""
import importlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def _mk(tmp_path, duration=10.0):
    for k in ("BOOK_VIDEO_VERSION", "BOOK_VIDEO_DURATION", "BOOK_VIDEO_FILE", "BOOK_MEDIA_DIR"):
        os.environ.pop(k, None)
    media = Path(tmp_path) / "media"
    media.mkdir(parents=True, exist_ok=True)
    (media / "v.mp4").write_bytes(b"fake")
    os.environ["BOOK_MEDIA_DIR"] = str(media)
    os.environ["BOOK_VIDEO_VERSION"] = "v1"
    os.environ["BOOK_VIDEO_DURATION"] = str(duration)
    os.environ["BOOK_VIDEO_FILE"] = "v.mp4"
    os.environ["SCORE_DB"] = str(Path(tmp_path) / "score.db")
    import app.main as main, app.fleetscore.booking as booking
    importlib.reload(booking)
    importlib.reload(main)
    return TestClient(main.app, base_url="https://testserver"), booking


def test_session_creation_capped_per_ip(tmp_path):
    c, booking = _mk(tmp_path)
    codes = [c.post("/book/api/session").status_code for _ in range(booking.SESSION_CAP + 3)]
    assert 429 in codes
    assert codes.count(200) <= booking.SESSION_CAP


def test_progress_posts_capped_per_ip(tmp_path):
    c, booking = _mk(tmp_path)
    s = c.post("/book/api/session").json()["session"]
    codes = [
        c.post("/book/api/progress", json={"session": s, "ranges": [[0, 1]], "ended": False}).status_code
        for _ in range(booking.PROGRESS_CAP + 5)
    ]
    assert 429 in codes


def test_under_cap_unaffected(tmp_path):
    c, booking = _mk(tmp_path)
    r = c.post("/book/api/session")
    assert r.status_code == 200
    s = r.json()["session"]
    for _ in range(3):
        rp = c.post("/book/api/progress", json={"session": s, "ranges": [[0, 1]], "ended": False})
        assert rp.status_code == 200
