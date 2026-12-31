"""P0-B video-gated booking — server-side coverage verification, authorization
lifecycle, provider-gated slots/phone. The spec's core: never a client flag,
never 'ended' alone, never fake slots or leaked numbers."""
import os
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DURATION = 20.0  # synthetic test clip duration — short on purpose


@pytest.fixture()
def env(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    (media / "clip.mp4").write_bytes(b"\x00" * 4096)  # synthetic test clip, no real media
    (media / "transcript.txt").write_text("Synthetic transcript for the test clip.", encoding="utf-8")
    monkeypatch.setenv("BOOK_MEDIA_DIR", str(media))
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "testv1")
    monkeypatch.setenv("BOOK_VIDEO_DURATION", str(DURATION))
    monkeypatch.setenv("BOOK_VIDEO_FILE", "clip.mp4")
    monkeypatch.setenv("BOOK_TRANSCRIPT_FILE", "transcript.txt")
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.delenv("CALENDLY_API_TOKEN", raising=False)
    monkeypatch.delenv("CALENDLY_EVENT_TYPE", raising=False)
    monkeypatch.delenv("CALLRAIL_TRACKING_NUMBER", raising=False)
    # booking module reads env at call time, but MEDIA_DIR is module-level — rebind
    import app.fleetscore.booking as bk
    from pathlib import Path
    monkeypatch.setattr(bk, "MEDIA_DIR", Path(str(media)))
    app = FastAPI()
    app.include_router(bk.router)
    return TestClient(app, base_url="https://testserver")


def full_coverage():
    return [[0.0, 10.0], [10.0, 20.0]]


def _session(client):
    r = client.post("/book/api/session", json={})
    assert r.status_code == 200, r.text
    return r.json()["session"]


def _backdate(sid, seconds=3600):
    """Simulate elapsed wall-clock watching time — honest viewers always have it,
    so completion-logic tests backdate rather than tripping the pacing guard."""
    import sqlite3
    conn = sqlite3.connect(os.environ["SCORE_DB"], timeout=10)
    conn.execute("UPDATE book_session SET created = created - ? WHERE id=?", (seconds, sid))
    conn.commit()
    conn.close()


def _complete(client, sid):
    _backdate(sid)
    r = client.post("/book/api/progress", json={"session": sid, "ranges": full_coverage(), "ended": True})
    assert r.status_code == 200, r.text
    return r.json().get("authorization")


# ---------------- session + media gating ----------------

def test_session_unavailable_without_media(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "s.db"))
    for k in ("BOOK_VIDEO_VERSION", "BOOK_VIDEO_DURATION", "BOOK_VIDEO_FILE"):
        monkeypatch.delenv(k, raising=False)
    import app.fleetscore.booking as bk
    app = FastAPI(); app.include_router(bk.router)
    c = TestClient(app)
    assert c.post("/book/api/session", json={}).status_code == 503


def test_session_boot_payload(env):
    r = env.post("/book/api/session", json={})
    data = r.json()
    assert data["videoVersion"] == "testv1" and data["duration"] == DURATION
    assert data["videoUrl"].endswith("clip.mp4")
    assert data["transcriptUrl"]


# ---------------- coverage verification ----------------

def test_full_coverage_plus_ended_authorizes(env):
    sid = _session(env)
    token = _complete(env, sid)
    assert token and len(token) > 20


def test_ended_alone_never_authorizes(env):
    """Spec: do not rely on a client flag, a timeout or ended alone."""
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [], "ended": True})
    assert r.status_code == 200
    assert "authorization" not in r.json()


def test_coverage_without_ended_not_complete(env):
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": full_coverage(), "ended": False})
    assert "authorization" not in r.json()


def test_seek_gap_breaks_completion(env):
    """Skipping ahead: watched 0-8 then jumped to 18-20 — gap means no coverage."""
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [[0.0, 8.0], [18.0, 20.0]], "ended": True})
    assert "authorization" not in r.json()


def test_tail_tolerance_allows_small_end_gap(env):
    sid = _session(env)
    _backdate(sid)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [[0.0, 19.0]], "ended": True})
    # 19 of 20s — within the 1.5s end tolerance, one contiguous span
    assert r.json().get("authorization")


def test_incremental_coverage_accumulates(env):
    """Pausing/resuming across many progress posts still completes."""
    sid = _session(env)
    _backdate(sid)
    env.post("/book/api/progress", json={"session": sid, "ranges": [[0.0, 5.0]], "ended": False})
    env.post("/book/api/progress", json={"session": sid, "ranges": [[5.0, 12.0]], "ended": False})
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [[12.0, 20.0]], "ended": True})
    assert r.json().get("authorization")


def test_rewind_replay_still_counts_once(env):
    """Replayed segments don't double-count but don't hurt either."""
    sid = _session(env)
    _backdate(sid)
    env.post("/book/api/progress", json={"session": sid, "ranges": [[0.0, 10.0], [2.0, 8.0]], "ended": False})
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [[10.0, 20.0]], "ended": True})
    assert r.json().get("authorization")


@pytest.mark.parametrize("bad", [
    [[-1.0, 5.0]], [[5.0, 4.0]], [[0.0, 99.0]], [[0.0, 31.0]],
    [["a", 5.0]], [[0.0]], "notalist", [{"start": 1}],
])
def test_implausible_ranges_rejected(env, bad):
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": bad, "ended": False})
    assert r.status_code == 400, (bad, r.status_code)


def test_unknown_or_expired_session_rejected(env):
    r = env.post("/book/api/progress", json={"session": "forged-session-id", "ranges": full_coverage(), "ended": True})
    assert r.status_code == 403


def test_video_replacement_invalidates(env, monkeypatch):
    sid = _session(env)
    token = _complete(env, sid)
    assert token
    # operator replaces the video — everything tied to the old version dies
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "testv2")
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [[0.0, 1.0]], "ended": False})
    assert r.status_code == 409
    r2 = env.post("/book/api/slots", json={"authorization": token, "timezone": "America/Chicago"})
    assert r2.status_code == 403


# ---------------- authorization-gated endpoints ----------------

def test_slots_require_authorization(env):
    assert env.post("/book/api/slots", json={"timezone": "America/Chicago"}).status_code == 403
    assert env.post("/book/api/slots", json={"authorization": "forged", "timezone": "America/Chicago"}).status_code == 403


def test_slots_honest_unavailable_without_provider(env):
    sid = _session(env)
    token = _complete(env, sid)
    r = env.post("/book/api/slots", json={"authorization": token, "timezone": "America/Chicago"})
    assert r.status_code == 503
    assert "slots" not in r.json() or not r.json().get("slots"), "never fake slots"


def test_slots_bad_timezone_rejected(env):
    sid = _session(env)
    token = _complete(env, sid)
    for tz in ("", "Mars/Olympus", "not-a-tz", "America/Chicago; DROP TABLE"):
        r = env.post("/book/api/slots", json={"authorization": token, "timezone": tz})
        assert r.status_code == 400, tz


def test_booking_requires_authorization_and_validation(env):
    assert env.post("/book/api/book", json={"name": "Test Person", "email": "t@w.example"}).status_code == 403
    sid = _session(env)
    token = _complete(env, sid)
    assert env.post("/book/api/book", json={"authorization": token, "name": "x", "email": "t@w.example"}).status_code == 400
    assert env.post("/book/api/book", json={"authorization": token, "name": "Test Person", "email": "not-an-email"}).status_code == 400
    # valid complete payload, provider unconfigured → honest 503 (slot validation added in P0
    # booking completion — the payload must now be fully valid to reach the provider check)
    r = env.post("/book/api/book", json={"authorization": token, "name": "Test Person", "email": "t@w.example",
                                          "slot": "2027-01-06T15:00:00Z", "timezone": "America/Chicago"})
    assert r.status_code == 503 and r.json()["booked"] is False  # honest: provider not configured


def test_phone_hidden_when_unconfigured(env):
    sid = _session(env)
    token = _complete(env, sid)
    r = env.post("/book/api/phone", json={"authorization": token})
    assert r.status_code == 404
    assert env.post("/book/api/phone", json={}).status_code == 403


def test_phone_disclosed_after_auth_when_configured(env, monkeypatch):
    monkeypatch.setenv("CALLRAIL_TRACKING_NUMBER", "+13125550199")
    sid = _session(env)
    token = _complete(env, sid)
    r = env.post("/book/api/phone", json={"authorization": token})
    assert r.status_code == 200 and r.json()["number"] == "+13125550199"


def test_page_never_contains_phone_or_booking_url(env):
    """No number in page source or prequalification data; no reusable booking URL."""
    import app.main as main
    c = TestClient(main.app, base_url="https://testserver")
    r = c.get("/book")
    assert r.status_code == 200
    assert "tel:" not in r.text and "calendly.com" not in r.text.lower()
    assert "autoplay" not in r.text.lower()


# ---------------- wall-clock pacing (OC-6 finding hardening) ----------------

def test_instant_fabricated_coverage_denied_by_pacing(env):
    """The OC-6 attack: single POST with full fabricated coverage seconds after
    session creation must NOT complete — coverage cannot accrue faster than real time."""
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": full_coverage(), "ended": True})
    assert r.status_code == 200
    data = r.json()
    assert data["complete"] is False
    assert "authorization" not in data


def test_pacing_boundary(env):
    """Elapsed >= 80% of duration passes; less does not."""
    sid = _session(env)
    _backdate(sid, seconds=int(DURATION * 0.79))  # just under — still denied
    r = env.post("/book/api/progress", json={"session": sid, "ranges": full_coverage(), "ended": True})
    assert r.json().get("complete") is False
    sid2 = _session(env)
    _backdate(sid2, seconds=int(DURATION * 0.81) + 2)  # over — allowed
    r2 = env.post("/book/api/progress", json={"session": sid2, "ranges": full_coverage(), "ended": True})
    assert r2.json().get("complete") is True
    assert r2.json().get("authorization")


def test_honest_elapsed_completion_unaffected(env):
    sid = _session(env)
    token = _complete(env, sid)  # _complete backdates — honest elapsed path
    assert token and len(token) > 20
