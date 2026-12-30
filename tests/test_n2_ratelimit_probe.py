import os
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fleetscore import booking


def _make_media(tmp_path: Path) -> Path:
    media = tmp_path / "media"
    media.mkdir()
    # minimal config + dummy media file referenced by config
    (media / "briefing.mp4").write_bytes(b"fake")
    (media / "briefing.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:01.000\nhi\n", encoding="utf-8")
    (media / "video.json").write_text(
        '{"version":"v1","duration":120,"file":"briefing.mp4","captions":"briefing.vtt"}',
        encoding="utf-8",
    )
    return media


@pytest.fixture()
def book_client(tmp_path, monkeypatch):
    media = _make_media(tmp_path)
    db_path = tmp_path / "score.db"
    monkeypatch.setenv("SCORE_DB", str(db_path))
    monkeypatch.setenv("BOOK_MEDIA_DIR", str(media))
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "v1")
    monkeypatch.setenv("BOOK_VIDEO_DURATION", "120")
    monkeypatch.setenv("BOOK_VIDEO_FILE", "briefing.mp4")
    monkeypatch.setenv("BOOK_CAPTIONS_FILE", "briefing.vtt")
    monkeypatch.setenv("BOOK_RATE_SESSION", "20")
    monkeypatch.setenv("BOOK_RATE_PROGRESS", "90")
    # reset in-memory limiter state
    booking._BOOK_RATE.clear()
    # module-level constants computed at import time
    monkeypatch.setattr(booking, "MEDIA_DIR", media)
    monkeypatch.setattr(booking, "SESSION_CAP", 20)
    monkeypatch.setattr(booking, "SESSION_WINDOW", 600)
    monkeypatch.setattr(booking, "PROGRESS_CAP", 90)
    monkeypatch.setattr(booking, "PROGRESS_WINDOW", 60)

    app = FastAPI()
    app.include_router(booking.router)
    client = TestClient(app, base_url="https://score.invalid", raise_server_exceptions=False)
    return client, db_path


def _session_post(client):
    return client.post("/book/api/session", json={})


def _progress_post(client, sid="s1"):
    # valid shape; session may not exist but rate limit is the focus
    return client.post("/book/api/progress", json={"session": sid, "ranges": [[0, 1]], "ended": False})


# --- probe 1: X-Forwarded-For spoofing ---

def test_xff_spoofing_does_not_bypass_session_limit(book_client):
    client, _ = book_client
    # vary XFF on every request; if app trusted XFF each would look like a new IP
    codes = []
    for i in range(25):
        r = client.post(
            "/book/api/session",
            json={},
            headers={"X-Forwarded-For": f"203.0.113.{i}", "X-Real-IP": f"198.51.100.{i}"},
        )
        codes.append(r.status_code)
    # first 20 should pass (200), rest 429 because client.host is constant (testclient)
    assert codes[:20] == [200] * 20
    assert codes[20:] == [429] * 5


def test_xff_spoofing_does_not_bypass_progress_limit(book_client):
    client, _ = book_client
    codes = []
    for i in range(95):
        r = client.post(
            "/book/api/progress",
            json={"session": "nope", "ranges": [[0, 1]], "ended": False},
            headers={"X-Forwarded-For": f"203.0.113.{i % 250}"},
        )
        codes.append(r.status_code)
    # 90 allowed to reach rate check result (may be 403 for unknown session, but NOT 429), 91st+ 429
    assert all(c != 429 for c in codes[:90])
    assert codes[90:] == [429] * 5


# --- probe 5: cap exactness ---

def test_session_cap_exactness(book_client):
    client, _ = book_client
    results = [_session_post(client).status_code for _ in range(22)]
    assert results[:20] == [200] * 20
    assert results[20] == 429
    assert results[21] == 429


def test_progress_cap_exactness(book_client):
    client, _ = book_client
    results = []
    for _ in range(92):
        results.append(_progress_post(client).status_code)
    # pre-limit responses are 403 (session expired/unknown) not 429
    assert all(c == 403 for c in results[:90])
    assert results[90] == 429
    assert results[91] == 429


# --- probe 2: window boundary double-burst ---

def test_session_window_boundary_allows_double_burst(book_client, monkeypatch):
    client, _ = book_client
    t = {"now": 1000.0}
    monkeypatch.setattr(booking.time, "time", lambda: t["now"])
    # exhaust cap at t=1000
    for _ in range(20):
        assert _session_post(client).status_code == 200
    assert _session_post(client).status_code == 429
    # just before window end still blocked
    t["now"] = 1000.0 + 599.9
    assert _session_post(client).status_code == 429
    # at/after window end resets -> full cap available again
    t["now"] = 1000.0 + 600.0
    for _ in range(20):
        assert _session_post(client).status_code == 200
    assert _session_post(client).status_code == 429


def test_progress_window_boundary_allows_double_burst(book_client, monkeypatch):
    client, _ = book_client
    t = {"now": 2000.0}
    monkeypatch.setattr(booking.time, "time", lambda: t["now"])
    for _ in range(90):
        assert _progress_post(client).status_code == 403
    assert _progress_post(client).status_code == 429
    t["now"] = 2000.0 + 60.0
    for _ in range(90):
        assert _progress_post(client).status_code == 403
    assert _progress_post(client).status_code == 429


# --- probe 6: 429 side effects / leakage ---

def test_session_429_creates_no_session_rows(book_client):
    client, db_path = book_client
    for _ in range(20):
        assert _session_post(client).status_code == 200
    # 21st is rate-limited
    r = _session_post(client)
    assert r.status_code == 429
    conn = sqlite3.connect(str(db_path))
    try:
        n = conn.execute("SELECT count(*) FROM book_session").fetchone()[0]
    finally:
        conn.close()
    assert n == 20


def test_429_response_shape_no_leak(book_client):
    client, _ = book_client
    for _ in range(20):
        _session_post(client)
    r = _session_post(client)
    assert r.status_code == 429
    assert r.json() == {"error": "rate limited"}
    # no session/token/cookie leakage
    assert "set-cookie" not in {k.lower() for k in r.headers.keys()}
    body = r.text.lower()
    assert "session" not in body
    assert "token" not in body


def test_progress_429_has_no_db_side_effect(book_client):
    client, db_path = book_client
    # create one real session directly
    ok = _session_post(client)
    assert ok.status_code == 200
    sid = ok.json()["session"]
    # record baseline state after some legitimate progress posts (which DO write ranges)
    for _ in range(90):
        _progress_post(client, sid=sid)
    conn = sqlite3.connect(str(db_path))
    try:
        before = conn.execute("SELECT ranges_json, complete FROM book_session WHERE id=?", (sid,)).fetchone()
    finally:
        conn.close()
    # the 91st is rate-limited
    r = _progress_post(client, sid=sid)
    assert r.status_code == 429
    # row unchanged vs before the 429 (the 429 request must not write)
    conn = sqlite3.connect(str(db_path))
    try:
        after = conn.execute("SELECT ranges_json, complete FROM book_session WHERE id=?", (sid,)).fetchone()
    finally:
        conn.close()
    assert after == before


# --- probe 4: memory behavior of _BOOK_RATE ---

def test_book_rate_keys_bounded_under_many_ips(book_client, monkeypatch):
    """Integrator inversion: original probe pinned pre-#302 unbounded growth.
    #302 added sweep (>4096 keys) + hard shed (>8192 live) — this now pins the fix."""
    client, _ = book_client
    booking._BOOK_RATE.clear()
    t = {"now": 5000.0}
    monkeypatch.setattr(booking.time, "time", lambda: t["now"])

    # flood far past the hard-shed threshold — dict must stay bounded
    for i in range(9500):
        booking._rate_ok("session", f"10.0.{i // 256}.{i % 256}", 20, 600)
    assert len(booking._BOOK_RATE) <= 8192 + 512, len(booking._BOOK_RATE)

    # expired entries are swept: age everything out, then trigger the sweep
    for k in list(booking._BOOK_RATE):
        booking._BOOK_RATE[k] = (1, t["now"] - 700)
    t["now"] = 5000.0 + 10_000
    before = len(booking._BOOK_RATE)
    booking._rate_ok("session", "203.0.113.1", 20, 600)
    assert len(booking._BOOK_RATE) < before  # sweep removed the dead entries


# --- probe 3: interaction with global middleware ---

def test_session_flood_does_not_trip_global_for_different_ip(tmp_path, monkeypatch):
    """Session-minting from IP A counts toward A's global bucket only.
    A different IP B making unrelated requests is unaffected.

    Uses real app middleware stack. We keep within global limit to show isolation,
    and also show A's global count accumulates.
    """
    from app.main import app as main_app
    import app.main as main_mod

    media = _make_media(tmp_path)
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("BOOK_MEDIA_DIR", str(media))
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "v1")
    monkeypatch.setenv("BOOK_VIDEO_DURATION", "120")
    monkeypatch.setenv("BOOK_VIDEO_FILE", "briefing.mp4")
    monkeypatch.setenv("BOOK_CAPTIONS_FILE", "briefing.vtt")
    monkeypatch.setattr(booking, "MEDIA_DIR", media)
    monkeypatch.setattr(booking, "SESSION_CAP", 20)
    monkeypatch.setattr(booking, "SESSION_WINDOW", 600)
    booking._BOOK_RATE.clear()
    main_mod._rate_buckets.clear()

    client = TestClient(main_app, base_url="https://testserver", raise_server_exceptions=False)

    # Flood session endpoint as testclient (single IP). 20 pass book limiter, 21st is 429 from book limiter.
    for i in range(20):
        r = client.post("/book/api/session", json={})
        assert r.status_code == 200
    r21 = client.post("/book/api/session", json={})
    assert r21.status_code == 429
    assert r21.json() == {"error": "rate limited"}  # book limiter, not global

    # Global bucket for this same IP has 21 POST entries (all 21 reached global middleware).
    # key is ip (for POST) = 'testclient'
    bucket = main_mod._rate_buckets.get("testclient", [])
    assert len(bucket) == 21

    # Unrelated endpoint from same IP still works (well under global 240/min)
    r_other = client.get("/health")
    # /health is GET; uses separate ':ro' bucket
    assert r_other.status_code == 200

    # A different "IP" cannot be simulated via TestClient (client.host fixed),
    # but we can prove isolation by inspecting bucket keys: only testclient buckets exist.
    keys = list(main_mod._rate_buckets.keys())
    assert all(k.startswith("testclient") for k in keys)
