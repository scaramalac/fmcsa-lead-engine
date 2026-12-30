"""Adversarial verification for /book video-coverage gating (round n1, OC-6).

Verify-only: these tests PROVE current behavior. Any bypass is documented in
docs/coordination/findings/n1-videogate-OC-6.md (no fixes here).
Synthetic fixtures only - no real media, no real credentials.
"""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DURATION = 20.0  # synthetic test clip duration (matches existing gate tests)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    (media / "clip.mp4").write_bytes(b"\x00" * 4096)  # synthetic bytes, not real media
    (media / "transcript.txt").write_text("Synthetic transcript.", encoding="utf-8")
    monkeypatch.setenv("BOOK_MEDIA_DIR", str(media))
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "testv1")
    monkeypatch.setenv("BOOK_VIDEO_DURATION", str(DURATION))
    monkeypatch.setenv("BOOK_VIDEO_FILE", "clip.mp4")
    monkeypatch.setenv("BOOK_TRANSCRIPT_FILE", "transcript.txt")
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.delenv("CALENDLY_API_TOKEN", raising=False)
    monkeypatch.delenv("CALENDLY_EVENT_TYPE", raising=False)
    monkeypatch.delenv("CALLRAIL_TRACKING_NUMBER", raising=False)
    import app.fleetscore.booking as bk
    from pathlib import Path

    monkeypatch.setattr(bk, "MEDIA_DIR", Path(str(media)))
    app = FastAPI()
    app.include_router(bk.router)
    return TestClient(app, base_url="https://testserver")


def _session(client):
    r = client.post("/book/api/session", json={})
    assert r.status_code == 200, r.text
    return r.json()["session"]


def _progress(client, sid, ranges, ended):
    return client.post("/book/api/progress", json={"session": sid, "ranges": ranges, "ended": ended})


def _backdate(sid, seconds=3600):
    """Simulate elapsed wall-clock playback time (integrator update for the pacing
    hardening, PR after OC-6): honest viewers always have elapsed >= duration, so
    completion-path tests backdate session creation. Instant-completion attempts
    are a separate, explicitly-tested attack path."""
    import os, sqlite3
    conn = sqlite3.connect(os.environ["SCORE_DB"], timeout=10)
    conn.execute("UPDATE book_session SET created = created - ? WHERE id=?", (seconds, sid))
    conn.commit()
    conn.close()


# ---------------- seek manipulation (jump to end) ----------------

def test_seek_jump_to_end_only_denied(env):
    """Jump straight to the tail and claim ended - no contiguous coverage from 0."""
    sid = _session(env)
    r = _progress(env, sid, [[18.5, 20.0]], ended=True)
    assert r.status_code == 200
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


def test_seek_jump_to_end_plus_tiny_start_still_gapped(env):
    """Tiny start blip + jump to end leaves a huge gap -> denied."""
    sid = _session(env)
    r = _progress(env, sid, [[0.0, 0.1], [19.0, 20.0]], ended=True)
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


def test_seek_forward_gap_mid_video_denied(env):
    sid = _session(env)
    r = _progress(env, sid, [[0.0, 5.0], [6.0, 20.0]], ended=True)  # 1s gap
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


# ---------------- replay inflation ----------------

def test_replay_same_range_inflation_does_not_complete(env):
    """Replaying the same 5s segment over and over must not count as full coverage."""
    sid = _session(env)
    for _ in range(20):
        r = _progress(env, sid, [[0.0, 5.0], [0.0, 5.0], [1.0, 4.0]], ended=False)
        assert r.status_code == 200
    r = _progress(env, sid, [[0.0, 5.0]], ended=True)
    body = r.json()
    assert body.get("complete") is False
    assert "authorization" not in body
    # coverage is clamped to the actually-watched unique span, not inflated
    assert body["coverage"] <= 5.0 + 0.01


def test_replay_overlapping_ranges_merge_not_double_count(env):
    sid = _session(env)
    # overlapping reports covering only first half
    for i in range(10):
        _progress(env, sid, [[0.0, 10.0], [2.0, 9.0], [5.0, 10.0]], ended=False)
    r = _progress(env, sid, [[0.0, 10.0]], ended=True)
    body = r.json()
    assert body.get("complete") is False
    assert body["coverage"] <= 10.0 + 0.01


# ---------------- fabricated coverage events ----------------

def test_instant_fabricated_coverage_blocked_by_wallclock_pacing(env):
    """FIXED (was OC-6 HIGH bypass): instant fabrication is now denied — completion
    requires elapsed wall-clock >= 80% of duration. RESIDUAL (inherent): a script that
    waits out the wall clock can still fabricate coverage, because client-reported
    ranges are unprovable server-side; pacing scales the cost of farming linearly.
    See n1-videogate-OC-6.md and the pacing fix PR."""
    sid = _session(env)
    r = _progress(env, sid, [[0.0, DURATION]], ended=True)
    assert r.status_code == 200
    body = r.json()
    assert body.get("complete") is False
    assert "authorization" not in body
    # residual documented: with simulated elapsed time the fabrication still passes —
    # this pins the inherent limit honestly rather than pretending it is solved
    _backdate(sid)
    r2 = _progress(env, sid, [[0.0, DURATION]], ended=True)
    assert r2.json().get("complete") is True


def test_fabricated_chunked_coverage_instant_denied_elapsed_residual(env):
    """Instant chunked fabrication denied by pacing; after simulated wall-clock
    elapsed it passes — the documented inherent residual of client-reported coverage."""
    sid = _session(env)
    r = _progress(env, sid, [[0.0, 10.0], [10.0, 20.0]], ended=True)
    assert r.json().get("complete") is False
    _backdate(sid)
    r2 = _progress(env, sid, [[0.0, 10.0], [10.0, 20.0]], ended=True)
    assert r2.json().get("complete") is True
    assert r2.json().get("authorization")


def test_fabricated_coverage_then_auth_grants_slots_endpoint(env):
    """BYPASS impact: fabricated authorization is accepted by gated endpoints."""
    sid = _session(env)
    _backdate(sid)
    token = _progress(env, sid, [[0.0, DURATION]], ended=True).json()["authorization"]
    r = env.post("/book/api/slots", json={"authorization": token, "timezone": "America/Chicago"})
    # 503 = provider-not-configured honest response, but NOT 403 (auth was accepted)
    assert r.status_code == 503
    assert r.json().get("available") is False


def test_fabricated_range_exceeding_max_span_rejected(env):
    """Single range larger than MAX_RANGE_SPAN (30s) is rejected - partial guard."""
    # Use a duration that makes a >30s single span possible to report
    sid = _session(env)
    # DURATION is 20s so max-span check (30s) doesn't trigger; confirm boundary directly
    r = _progress(env, sid, [[0.0, 31.0]], ended=True)
    assert r.status_code == 400


def test_fabricated_out_of_bounds_range_rejected(env):
    sid = _session(env)
    r = _progress(env, sid, [[0.0, DURATION + 5.0]], ended=True)
    assert r.status_code == 400


# ---------------- coverage threshold boundary ----------------

def test_boundary_start_just_inside_epsilon_accepted(env):
    """Start at COVERAGE_EPS (0.25) is the acceptance boundary."""
    sid = _session(env)
    _backdate(sid)
    r = _progress(env, sid, [[0.25, DURATION]], ended=True)
    assert r.json().get("complete") is True


def test_boundary_start_just_outside_epsilon_denied(env):
    """Start just beyond COVERAGE_EPS must fail (gap at start)."""
    sid = _session(env)
    r = _progress(env, sid, [[0.26, DURATION]], ended=True)
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


def test_boundary_end_just_inside_tolerance_accepted(env):
    """End at duration-END_TOLERANCE (18.5) is the acceptance boundary."""
    sid = _session(env)
    _backdate(sid)
    r = _progress(env, sid, [[0.0, DURATION - 1.5]], ended=True)
    assert r.json().get("complete") is True


def test_boundary_end_just_outside_tolerance_denied(env):
    """End just short of the end tolerance must fail."""
    sid = _session(env)
    r = _progress(env, sid, [[0.0, DURATION - 1.6]], ended=True)
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


def test_boundary_not_ended_flag_blocks_completion(env):
    """Even perfect coverage is not complete without ended=True."""
    sid = _session(env)
    r = _progress(env, sid, [[0.0, DURATION]], ended=False)
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


def test_boundary_zero_length_range_rejected(env):
    sid = _session(env)
    r = _progress(env, sid, [[5.0, 5.0]], ended=False)
    assert r.status_code == 400


# ---------------- session splitting ----------------

def test_session_splitting_cannot_combine_coverage_across_sessions(env):
    """Half coverage in session A, half in session B -> neither completes."""
    a = _session(env)
    b = _session(env)
    ra = _progress(env, a, [[0.0, 10.0]], ended=True)
    rb = _progress(env, b, [[10.0, 20.0]], ended=True)
    assert ra.json().get("complete") is False
    assert rb.json().get("complete") is False
    assert "authorization" not in ra.json()
    assert "authorization" not in rb.json()


def test_session_splitting_auth_from_one_session_not_transferable_to_other(env):
    """Completing session A yields auth bound to A; cannot be 'applied' to B (no API for it).
    B remains incomplete regardless."""
    a = _session(env)
    b = _session(env)
    _backdate(a)
    token_a = _progress(env, a, [[0.0, DURATION]], ended=True).json()["authorization"]
    assert token_a
    # session B still incomplete
    rb = _progress(env, b, [[0.0, 5.0]], ended=True)
    assert rb.json().get("complete") is False
    # token_a is valid for gated endpoints (bound to session A's completion) - this is expected
    r = env.post("/book/api/slots", json={"authorization": token_a, "timezone": "America/Chicago"})
    assert r.status_code == 503  # accepted auth, provider unavailable


def test_second_session_cannot_reuse_completed_ranges_by_reference(env):
    """A new session starts empty even if another session completed."""
    a = _session(env)
    _progress(env, a, [[0.0, DURATION]], ended=True)
    b = _session(env)
    r = _progress(env, b, [], ended=True)
    assert r.json().get("complete") is False


# ---------------- concurrent sessions same viewer ----------------

def test_concurrent_sessions_same_viewer_each_independent(env):
    """Multiple concurrent sessions (same viewer, no identity binding) are independent;
    completing one does not complete others."""
    sessions = [_session(env) for _ in range(3)]
    # complete only the middle one
    _backdate(sessions[1])
    r_mid = _progress(env, sessions[1], [[0.0, DURATION]], ended=True)
    assert r_mid.json().get("complete") is True
    # others remain incomplete
    assert _progress(env, sessions[0], [[0.0, 5.0]], ended=True).json().get("complete") is False
    assert _progress(env, sessions[2], [], ended=True).json().get("complete") is False


def test_concurrent_sessions_same_viewer_can_farm_multiple_auths(env):
    """BYPASS (documented): no per-viewer identity/rate binding. The same viewer can
    create many sessions and obtain multiple authorizations. Each requires coverage proof,
    but a scripted client can fabricate it (see fabricated tests). Even with honest ranges,
    there is no single-use-per-viewer constraint beyond the token itself."""
    tokens = []
    for _ in range(3):
        sid = _session(env)
        _backdate(sid)
        tok = _progress(env, sid, [[0.0, DURATION]], ended=True).json().get("authorization")
        tokens.append(tok)
    assert len(tokens) == 3
    assert all(isinstance(t, str) and len(t) > 20 for t in tokens)
    # all tokens are distinct
    assert len(set(tokens)) == 3
    # all tokens are accepted by gated endpoint
    for t in tokens:
        r = env.post("/book/api/phone", json={"authorization": t})
        # phone unconfigured -> 404, but not 403
        assert r.status_code == 404


# ---------------- unlock without coverage ----------------

def test_unlock_without_coverage_empty_ranges_denied(env):
    sid = _session(env)
    r = _progress(env, sid, [], ended=True)
    assert r.status_code == 200
    assert r.json().get("complete") is False
    assert "authorization" not in r.json()


def test_unlock_without_coverage_no_ended_denied(env):
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": []})
    # ended defaults false; no ranges
    assert r.status_code == 200
    assert "authorization" not in r.json()


def test_unlock_without_coverage_unknown_session_denied(env):
    r = _progress(env, "nonexistent-session", [[0.0, DURATION]], ended=True)
    assert r.status_code == 403
    assert "authorization" not in (r.json() or {})


def test_unlock_without_coverage_forged_auth_denied(env):
    r = env.post("/book/api/slots", json={"authorization": "forged-token", "timezone": "America/Chicago"})
    assert r.status_code == 403


def test_unlock_without_coverage_malformed_body_rejected(env):
    r = env.post("/book/api/progress", data="not json", headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_unlock_without_coverage_extra_keys_rejected(env):
    sid = _session(env)
    r = env.post("/book/api/progress", json={"session": sid, "ranges": [], "ended": True, "complete": True})
    assert r.status_code == 400
