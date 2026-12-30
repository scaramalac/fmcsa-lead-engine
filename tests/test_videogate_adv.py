"""Round n1-06 (OC-19) — adversarial verification of the /book video gate.

Verify-only lane: these tests characterise what the CURRENT implementation
(app/fleetscore/booking.py @ df2ef4f) actually does under attack. Bypass
characterisations assert the bypass currently SUCCEEDS (and will fail loudly
if the gate is ever fixed); control tests assert defences that hold today.
Findings with exact repros: docs/coordination/findings/n1-videogate-OC-19.md.
Synthetic fixtures only — no real media, no provider credentials.
"""
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DURATION = 20.0
FULL = [[0.0, 10.0], [10.0, 20.0]]
PHONE = "+13125550199"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    (media / "clip.mp4").write_bytes(b"\x00" * 4096)
    (media / "transcript.txt").write_text("Synthetic transcript.", encoding="utf-8")
    monkeypatch.setenv("BOOK_MEDIA_DIR", str(media))
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "testv1")
    monkeypatch.setenv("BOOK_VIDEO_DURATION", str(DURATION))
    monkeypatch.setenv("BOOK_VIDEO_FILE", "clip.mp4")
    monkeypatch.setenv("BOOK_TRANSCRIPT_FILE", "transcript.txt")
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.delenv("CALENDLY_API_TOKEN", raising=False)
    monkeypatch.delenv("CALENDLY_EVENT_TYPE", raising=False)
    # Phone configured on purpose: /book/api/phone 200 == auth passed AND number
    # disclosed; 403 == denied. Makes every gate assertion below unambiguous.
    monkeypatch.setenv("CALLRAIL_TRACKING_NUMBER", PHONE)
    import app.fleetscore.booking as bk
    from pathlib import Path
    monkeypatch.setattr(bk, "MEDIA_DIR", Path(str(media)))
    app = FastAPI()
    app.include_router(bk.router)

    class NS:
        pass

    ns = NS()
    ns.app = app
    ns.client = TestClient(app, base_url="https://testserver")
    ns.db = str(tmp_path / "score.db")
    ns.bk = bk
    return ns


def session(env):
    r = env.client.post("/book/api/session", json={})
    assert r.status_code == 200, r.text
    return r.json()["session"]


def progress(env, sid, ranges, ended=True):
    return env.client.post(
        "/book/api/progress", json={"session": sid, "ranges": ranges, "ended": ended}
    )


def complete(env, sid=None):
    sid = sid or session(env)
    r = progress(env, sid, FULL, True)
    assert r.status_code == 200, r.text
    tok = r.json().get("authorization")
    assert tok, r.text
    return sid, tok


def phone(env, tok):
    return env.client.post("/book/api/phone", json={"authorization": tok})


def db_query(env, sql, params=(), default=None):
    conn = sqlite3.connect(env.db)
    try:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else default
    finally:
        conn.close()


def db_exec(env, sql, params=()):
    conn = sqlite3.connect(env.db)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


# ---------------- controls: defences that HOLD today ----------------

@pytest.mark.parametrize("ended_val", [1, "true", None])
def test_control_ended_truthy_non_bool_never_completes(env, ended_val):
    """booking.py:213 `body.get("ended") is True` — strict identity, no truthiness."""
    sid = session(env)
    r = env.client.post(
        "/book/api/progress",
        json={"session": sid, "ranges": FULL, "ended": ended_val},
    )
    assert r.status_code == 200
    assert "authorization" not in r.json()


def test_control_ended_missing_never_completes(env):
    sid = session(env)
    r = env.client.post("/book/api/progress", json={"session": sid, "ranges": FULL})
    assert "authorization" not in r.json()


def test_control_seek_to_end_tail_only_no_auth(env):
    """Jump-to-end plus the tail segment alone still fails (gap breaks coverage)."""
    sid = session(env)
    r = progress(env, sid, [[15.0, 20.0]], True)
    assert "authorization" not in r.json()


def test_control_split_halves_across_sessions_do_not_combine(env):
    """Session splitting cannot pool coverage: each session stands alone."""
    sa, sb = session(env), session(env)
    ra = progress(env, sa, [[0.0, 10.0]], True)
    rb = progress(env, sb, [[10.0, 20.0]], True)
    assert "authorization" not in ra.json()
    assert "authorization" not in rb.json()


def test_control_unlock_without_coverage_all_gates_403(env):
    for bad in (None, "", "forged-token", 123, ["x"], {"t": 1}, "x" * 300):
        assert env.client.post(
            "/book/api/slots", json={"authorization": bad, "timezone": "America/Chicago"}
        ).status_code == 403, bad
        assert env.client.post("/book/api/book", json={
            "authorization": bad, "name": "Test Person", "email": "t@w.example",
            "slot": "2030-01-01T15:00:00Z",
        }).status_code == 403, bad
        assert phone(env, bad).status_code == 403, bad


def test_control_extra_progress_keys_rejected(env):
    sid = session(env)
    r = env.client.post("/book/api/progress", json={
        "session": sid, "ranges": FULL, "ended": True, "authorization": "forged",
    })
    assert r.status_code == 400  # booking.py:192-193 key whitelist


def test_control_replay_same_segment_no_coverage_inflation(env):
    """Merged-unique accounting: replaying 0-10s three times is still 10.0s."""
    sid = session(env)
    for _ in range(3):
        r = progress(env, sid, [[0.0, 10.0]], False)
        assert r.json()["coverage"] == 10.0
        assert "authorization" not in r.json()


def test_control_expired_session_and_expired_auth_rejected(env):
    sid, tok = complete(env)
    db_exec(env, "UPDATE book_session SET expires=0 WHERE id=?", (sid,))
    assert progress(env, sid, FULL, True).status_code == 403
    db_exec(env, "UPDATE book_auth SET expires=0")
    assert phone(env, tok).status_code == 403
    assert env.client.post(
        "/book/api/slots", json={"authorization": tok, "timezone": "America/Chicago"}
    ).status_code == 403


def test_control_version_bump_invalidates_token(env, monkeypatch):
    _, tok = complete(env)
    assert phone(env, tok).status_code == 200
    monkeypatch.setenv("BOOK_VIDEO_VERSION", "testv2")
    assert phone(env, tok).status_code == 403


# ---------------- threshold boundaries (unit + HTTP) ----------------

def test_boundary_validate_ranges_span_and_overrun(env):
    bk = env.bk
    # Span limit is 30.0s (booking.py:36,138): exactly 30 accepted, 30.01 rejected.
    # (Needs duration >= 30 to isolate span from the over-duration rule.)
    assert bk.validate_ranges([[0.0, 30.0]], 60.0) is None
    assert bk.validate_ranges([[0.0, 30.01]], 60.0) == "implausible range"
    # Overrun: e may reach duration + END_TOLERANCE (21.5), not beyond.
    assert bk.validate_ranges([[0.0, 21.5]], DURATION) is None
    assert bk.validate_ranges([[0.0, 21.51]], DURATION) == "implausible range"
    assert bk.validate_ranges([[0.0, float("inf")]], DURATION) == "implausible range"
    # Malformed shapes the validator is documented to reject.
    assert bk.validate_ranges([[0.0, 5.0]] * 201, DURATION) == "malformed ranges"
    assert bk.validate_ranges([[0.0]], DURATION) == "malformed range"


def test_boundary_coverage_tolerances_unit(env):
    bk = env.bk
    # End tolerance: e >= duration - 1.5 exactly completes; 0.01 short does not.
    assert bk.coverage_complete([[0.0, 18.5]], DURATION) is True
    assert bk.coverage_complete([[0.0, 18.49]], DURATION) is False
    # Start epsilon: s <= 0.25 completes; 0.26 does not.
    assert bk.coverage_complete([[0.25, 20.0]], DURATION) is True
    assert bk.coverage_complete([[0.26, 20.0]], DURATION) is False
    # Merge epsilon: a 0.25s gap bridges into one span; 0.26s does not.
    assert bk.coverage_complete([[0.0, 10.0], [10.25, 20.0]], DURATION) is True
    assert bk.coverage_complete([[0.0, 10.0], [10.26, 20.0]], DURATION) is False


def test_boundary_range_count_http(env):
    sid = session(env)
    tiny200 = [[i * 0.09, i * 0.09 + 0.05] for i in range(200)]
    assert progress(env, sid, tiny200, False).status_code == 200
    tiny201 = [[i * 0.09, i * 0.09 + 0.05] for i in range(201)]
    assert progress(env, sid, tiny201, False).status_code == 400


@pytest.mark.parametrize("end,ok", [(18.5, True), (18.49, False)])
def test_boundary_end_tolerance_http(env, end, ok):
    sid = session(env)
    r = progress(env, sid, [[0.0, end]], True)
    assert bool(r.json().get("authorization")) is ok


# ---------------- bypasses: characterisations of CURRENT behaviour ----------------

def test_bypass_fabricated_full_coverage_single_post_no_playback(env):
    """FINDING B1: one progress POST with invented ranges mints authorization.
    No media is ever fetched, no playback occurs, no elapsed-time/speed check
    exists (MAX_SPEED booking.py:35 is defined and never referenced; the
    session `created` column is never compared against elapsed playback)."""
    sid = session(env)
    r = progress(env, sid, FULL, True)
    assert r.status_code == 200
    tok = r.json().get("authorization")
    assert tok
    assert phone(env, tok).status_code == 200  # gate fully unlocked


def test_bypass_epsilon_gap_skips_bridge_to_complete(env):
    """FINDING B2 (quantified): every 0.25s gap is bridged by merge_ranges
    (booking.py:119), so a viewer can skip 0.25s slices indefinitely:
    4 skipped slices here = 1.0s of the 20s video never reported watched."""
    sid = session(env)
    ranges = [[0.0, 4.0], [4.25, 8.0], [8.25, 12.0], [12.25, 16.0], [16.25, 20.0]]
    r = progress(env, sid, ranges, True)
    assert r.json().get("authorization")


def test_bypass_start_epsilon_plus_end_tolerance(env):
    """FINDING B2: [0.25, 18.5] leaves the first 0.25s and last 1.5s unwatched
    yet completes (booking.py:152 tolerances compose)."""
    sid = session(env)
    r = progress(env, sid, [[0.25, 18.5]], True)
    assert r.json().get("authorization")


def test_bypass_overshoot_reports_coverage_above_duration(env):
    """FINDING B3: e may exceed duration by END_TOLERANCE (booking.py:138);
    reported coverage (booking.py:220) then exceeds the video length."""
    sid = session(env)
    r = progress(env, sid, [[0.0, 21.5]], True)
    assert r.json()["coverage"] == 21.5  # > DURATION (20.0)
    assert r.json().get("authorization")


def test_bypass_numeric_string_and_bool_ranges_accepted(env):
    """FINDING B4: validate_ranges float()-coerces (booking.py:134-136), so
    JSON strings (and bools, unit-level) are accepted as range endpoints."""
    sid = session(env)
    r = progress(env, sid, [["0", "20"]], True)
    assert r.json().get("authorization")
    assert env.bk.validate_ranges([[True, 20.0]], DURATION) is None


def test_bypass_replay_completion_mints_multiple_valid_tokens(env):
    """FINDING B5: every completing progress POST INSERTs a fresh book_auth
    row (booking.py:221-227); replaying the completion request proliferates
    distinct, simultaneously-valid authorization tokens. Nothing revokes
    the earlier ones."""
    sid, tok1 = complete(env)
    r2 = progress(env, sid, FULL, True)
    tok2 = r2.json().get("authorization")
    assert tok2 and tok2 != tok1
    assert phone(env, tok1).status_code == 200
    assert phone(env, tok2).status_code == 200


def test_bypass_token_reuse_never_consumed(env):
    """FINDING B6: book_auth.used_for_booking (booking.py:67) is never checked
    or set anywhere; one token passes every gate repeatedly."""
    _, tok = complete(env)
    for _ in range(3):
        assert phone(env, tok).status_code == 200  # disclosed every time
    for _ in range(2):
        assert env.client.post(
            "/book/api/slots", json={"authorization": tok, "timezone": "America/Chicago"}
        ).status_code == 503  # 503 == auth passed, provider unconfigured
        r = env.client.post("/book/api/book", json={
            "authorization": tok, "name": "Test Person", "email": "t@w.example",
            "slot": "2030-01-01T15:00:00Z",
        })
        assert r.status_code == 503 and r.json()["booked"] is False  # auth passed
    assert db_query(env, "SELECT used_for_booking FROM book_auth") == 0


def test_bypass_complete_flag_flips_but_issued_token_survives(env):
    """FINDING B7: a later ended=False progress rewrites complete=0
    (booking.py:215-218) but the already-issued book_auth row is untouched,
    so the unlock persists after the session reports incomplete."""
    sid, tok = complete(env)
    r = progress(env, sid, [[0.0, 1.0]], False)
    assert r.json()["complete"] is False
    assert db_query(env, "SELECT complete FROM book_session WHERE id=?", (sid,)) == 0
    assert phone(env, tok).status_code == 200


def test_bypass_token_outlives_session_expiry(env):
    """FINDING B8: authorization validity is independent of its session
    (booking.py:236-251 never joins book_session). Expiring the session
    blocks new progress but not the already-minted token."""
    sid, tok = complete(env)
    db_exec(env, "UPDATE book_session SET expires=0 WHERE id=?", (sid,))
    assert progress(env, sid, FULL, True).status_code == 403
    assert phone(env, tok).status_code == 200


def test_bypass_token_survives_media_removal(env, monkeypatch):
    """FINDING B9: valid_authorization skips the version check when
    load_media_config() is None (booking.py:247 `if media is not None`),
    and /book/api/phone never consults media config at all (:354-370).
    Removing/breaking the video config does NOT kill issued tokens —
    the phone number keeps being disclosed to old-token holders."""
    _, tok = complete(env)
    assert phone(env, tok).status_code == 200
    for k in ("BOOK_VIDEO_VERSION", "BOOK_VIDEO_DURATION", "BOOK_VIDEO_FILE"):
        monkeypatch.delenv(k, raising=False)
    assert env.bk.load_media_config() is None
    r = phone(env, tok)
    assert r.status_code == 200 and r.json()["number"] == PHONE


def test_bypass_unlimited_sessions_each_mint_token(env):
    """FINDING B10: sessions are anonymous and unlimited (booking.py:159-183,
    no rate limit / identity); session-splitting consumers can mint as many
    independent authorizations as they like, concurrently valid."""
    toks = set()
    for _ in range(5):
        _, tok = complete(env)
        toks.add(tok)
    assert len(toks) == 5
    for tok in toks:
        assert phone(env, tok).status_code == 200


def test_concurrent_sessions_same_viewer_interleaved_both_unlock(env):
    """Two sessions advanced in interleaved progress posts (two tabs) both
    complete; coverage never leaks between them, both tokens stay valid."""
    sa, sb = session(env), session(env)
    progress(env, sa, [[0.0, 10.0]], False)
    progress(env, sb, [[10.0, 20.0]], False)
    progress(env, sb, [[0.0, 10.0]], False)
    ra = progress(env, sa, [[10.0, 20.0]], True)
    rb = progress(env, sb, [[10.0, 20.0]], True)
    ta, tb = ra.json().get("authorization"), rb.json().get("authorization")
    assert ta and tb and ta != tb
    assert phone(env, ta).status_code == 200
    assert phone(env, tb).status_code == 200


def test_bypass_bearer_token_works_from_fresh_client_no_cookie(env):
    """FINDING B11: no cookie/device binding anywhere — session and progress
    responses set no cookie, and the authorization is a pure bearer token
    usable from any client (e.g. shared to a second device/person)."""
    r = env.client.post("/book/api/session", json={})
    assert "set-cookie" not in {k.lower() for k in r.headers}
    _, tok = complete(env)
    fresh = TestClient(env.app, base_url="https://testserver")
    r2 = fresh.post("/book/api/phone", json={"authorization": tok})
    assert r2.status_code == 200 and r2.json()["number"] == PHONE


def test_defect_nan_range_500_and_poisons_session(env):
    """FINDING B12 (defect): NaN passes validate_ranges (all comparisons are
    False for NaN, booking.py:138), merges into a persistent span, then the
    response render crashes — coverage=NaN is not JSON-compliant
    (booking.py:220-231) — AFTER the poisoned ranges were committed
    (:215-219). Every later progress post on that session 500s too."""
    c = TestClient(env.app, base_url="https://testserver", raise_server_exceptions=False)
    sid = session(env)
    r = c.post(
        "/book/api/progress",
        content='{"session": "%s", "ranges": [[0.0, NaN]], "ended": true}' % sid,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 500
    stored = db_query(env, "SELECT ranges_json FROM book_session WHERE id=?", (sid,))
    assert "NaN" in stored  # damage persisted before the crash
    r2 = c.post(
        "/book/api/progress", json={"session": sid, "ranges": FULL, "ended": True}
    )
    assert r2.status_code == 500  # session permanently poisoned (self-DoS only)
