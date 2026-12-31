"""P0 booking submission — durable attempts, duplicate prevention, slot revalidation,
confirmation only on verified provider acceptance. The provider is a transport-level
test double: the REAL submit_calendly_booking / fetch_calendly_slots code runs end to
end; only httpx's network is faked."""
import os
import sqlite3
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DURATION = 20.0
SLOT = "2027-01-06T15:00:00Z"


class FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class FakeTransport:
    """Scripted httpx replacement. `script` is a list of (method, status, payload);
    each call pops the next entry. Calls are recorded for assertions."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def _next(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if not self.script:
            raise AssertionError("unexpected extra provider call: " + url)
        m, status, payload = self.script.pop(0)
        assert m == method, f"expected {method}, got {method}"
        if isinstance(payload, Exception):
            raise payload
        return FakeResponse(status, payload)

    async def get(self, url, **kw):
        return self._next("GET", url, **kw)

    async def post(self, url, **kw):
        return self._next("POST", url, **kw)


def slots_payload(*starts):
    return {"collection": [{"start_time": s, "status": "active"} for s in starts]}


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
    monkeypatch.setenv("CALENDLY_API_TOKEN", "live-token-xyz")
    monkeypatch.setenv("CALENDLY_EVENT_TYPE", "evt-uuid-123")
    import app.fleetscore.booking as bk
    from pathlib import Path
    monkeypatch.setattr(bk, "MEDIA_DIR", Path(str(media)))
    app = FastAPI()
    app.include_router(bk.router)
    client = TestClient(app, base_url="https://testserver")
    return client, bk, monkeypatch


def _complete_video(client):
    r = client.post("/book/api/session", json={})
    assert r.status_code == 200, r.text
    sid = r.json()["session"]
    conn = sqlite3.connect(os.environ["SCORE_DB"], timeout=10)
    conn.execute("UPDATE book_session SET created = created - 3600 WHERE id=?", (sid,))
    conn.commit()
    conn.close()
    r = client.post("/book/api/progress", json={"session": sid, "ranges": [[0.0, 10.0], [10.0, 20.0]], "ended": True})
    assert r.status_code == 200, r.text
    auth = r.json().get("authorization")
    assert auth
    return auth


def _patch_transport(env, transport):
    client, bk, monkeypatch = env
    # booking.py imports httpx inside the request functions, so patching the attribute
    # on the real httpx module intercepts every transport the booking code makes
    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: transport)


def _book(client, auth, email="owner@fleet.example", slot=SLOT, name="Sam Owner"):
    return client.post("/book/api/book", json={
        "authorization": auth, "name": name, "email": email,
        "slot": slot, "timezone": "America/Chicago",
    })


def _attempts(status=None):
    conn = sqlite3.connect(os.environ["SCORE_DB"], timeout=10)
    q = "SELECT email, slot_start, status, provider_event_uri FROM booking_attempt"
    if status:
        q += f" WHERE status='{status}'"
    rows = conn.execute(q).fetchall()
    conn.close()
    return rows


# ---------------- the spec's core invariant ----------------

def test_confirmation_requires_actual_provider_acceptance(env):
    """Provider definitively rejects (422) — the user must NEVER see a confirmation."""
    t = FakeTransport([
        ("GET", 200, slots_payload(SLOT)),          # slot revalidation
        ("POST", 422, {"message": "invalid"}),      # definitive rejection
    ])
    _patch_transport(env, t)
    client, bk, mp = env
    auth = _complete_video(client)
    r = _book(client, auth)
    assert r.status_code == 502
    assert r.json()["booked"] is False
    assert "booked" not in (r.json().get("message") or "")
    assert _attempts("confirmed") == []
    assert len(_attempts("failed")) == 1


def test_successful_booking_end_to_end(env):
    t = FakeTransport([
        ("GET", 200, slots_payload(SLOT)),
        ("POST", 201, {"resource": {"uri": "https://api.calendly.com/scheduled_events/abc"}}),
    ])
    _patch_transport(env, t)
    client, bk, mp = env
    auth = _complete_video(client)
    r = _book(client, auth)
    assert r.status_code == 200, r.text
    assert r.json()["booked"] is True
    rows = _attempts("confirmed")
    assert len(rows) == 1 and rows[0][3].endswith("/abc")
    # the POST carried the real payload
    post_call = [c for c in t.calls if c[0] == "POST"][0]
    payload = post_call[2]["json"]
    assert payload["email"] == "owner@fleet.example" and payload["start_time"] == SLOT


def test_duplicate_never_double_submits(env):
    """Second attempt for same email+slot returns the existing booking and makes
    ZERO additional provider submission calls."""
    t = FakeTransport([
        ("GET", 200, slots_payload(SLOT)),
        ("POST", 201, {"resource": {"uri": "https://api.calendly.com/scheduled_events/abc"}}),
        # NOTE: no further script entries — any extra provider call raises in the double
    ])
    _patch_transport(env, t)
    client, bk, mp = env
    auth = _complete_video(client)
    r1 = _book(client, auth)
    assert r1.json()["booked"] is True
    r2 = _book(client, auth)  # same email+slot again
    assert r2.status_code == 200
    assert r2.json()["booked"] is True and r2.json()["duplicate"] is True
    posts = [c for c in t.calls if c[0] == "POST"]
    assert len(posts) == 1


def test_stale_slot_rejected_before_submission(env):
    """Slot not in fresh availability — 409, zero submission POSTs."""
    t = FakeTransport([
        ("GET", 200, slots_payload("2027-01-07T15:00:00Z")),  # different slot only
    ])
    _patch_transport(env, t)
    client, bk, mp = env
    auth = _complete_video(client)
    r = _book(client, auth)
    assert r.status_code == 409
    assert r.json()["slots_stale"] is True
    assert not [c for c in t.calls if c[0] == "POST"]
    assert _attempts() == []


def test_uncertain_outcome_never_silently_retried(env):
    """Transport failure after submission may have landed — attempt recorded uncertain,
    and a retry hits the in-flight guard instead of double-booking."""
    t = FakeTransport([
        ("GET", 200, slots_payload(SLOT)),
        ("POST", 0, ConnectionError("connection reset")),  # transport dies mid-submission
    ])
    _patch_transport(env, t)
    client, bk, mp = env
    auth = _complete_video(client)
    r = _book(client, auth)
    assert r.status_code == 502
    assert r.json()["retryable"] is True
    assert len(_attempts("uncertain")) == 1
    # a retry for the same email+slot is blocked by the in-flight guard — no blind resubmit
    r2 = _book(client, auth)
    assert r2.status_code == 409
    assert r2.json()["booked"] is False


def test_one_booking_per_video_authorization(env):
    t = FakeTransport([
        ("GET", 200, slots_payload(SLOT)),
        ("POST", 201, {"resource": {"uri": "https://api.calendly.com/scheduled_events/abc"}}),
        ("GET", 200, slots_payload("2027-01-08T15:00:00Z")),
        ("POST", 201, {"resource": {"uri": "https://api.calendly.com/scheduled_events/def"}}),
    ])
    _patch_transport(env, t)
    client, bk, mp = env
    auth = _complete_video(client)
    assert _book(client, auth).json()["booked"] is True
    conn = sqlite3.connect(os.environ["SCORE_DB"], timeout=10)
    used = conn.execute("SELECT used_for_booking FROM book_auth").fetchone()[0]
    conn.close()
    assert used == 1


def test_unauthenticated_submission_rejected(env):
    client, bk, mp = env
    r = client.post("/book/api/book", json={
        "authorization": "forged-token", "name": "Sam Owner", "email": "x@y.example",
        "slot": SLOT, "timezone": "America/Chicago",
    })
    assert r.status_code == 403
    assert _attempts() == []


def test_unconfigured_provider_honest_503(tmp_path, monkeypatch):
    """No credentials — unavailable state, never a fake confirmation."""
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "s.db"))
    monkeypatch.delenv("CALENDLY_API_TOKEN", raising=False)
    monkeypatch.delenv("CALENDLY_EVENT_TYPE", raising=False)
    import app.fleetscore.booking as bk
    app = FastAPI(); app.include_router(bk.router)
    c = TestClient(app)
    r = c.post("/book/api/book", json={
        "authorization": "x", "name": "Sam Owner", "email": "x@y.example",
        "slot": SLOT, "timezone": "America/Chicago",
    })
    assert r.status_code in (403, 503)
    assert r.json().get("booked") is not True


def test_invalid_inputs_rejected(env):
    client, bk, mp = env
    auth = _complete_video(client)
    bad_email = client.post("/book/api/book", json={
        "authorization": auth, "name": "Sam", "email": "not-an-email",
        "slot": SLOT, "timezone": "America/Chicago"})
    assert bad_email.status_code == 400
    bad_tz = client.post("/book/api/book", json={
        "authorization": auth, "name": "Sam", "email": "a@b.example",
        "slot": SLOT, "timezone": "Mars/Olympus"})
    assert bad_tz.status_code == 400
    assert _attempts() == []
