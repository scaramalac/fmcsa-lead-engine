"""P0 funnel analytics — strict allowlist, privacy boundaries, durability.
The core invariant: nothing shaped like a domain, email or report content can ever
enter analytics storage, no matter what the client sends."""
import os
import sqlite3
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    import app.fleetscore.routes as rt
    rt._EVENT_RATE.clear()  # module-level limiter state must not leak across tests
    app = FastAPI()
    app.include_router(rt.router)
    return TestClient(app, base_url="https://testserver")


def _rows():
    conn = sqlite3.connect(os.environ["SCORE_DB"], timeout=10)
    exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='funnel_event'").fetchone()
    if not exists:
        conn.close()
        return []  # nothing was ever written — the schema is created on first write
    rows = conn.execute("SELECT event, visitor, variant, src, meta FROM funnel_event").fetchall()
    conn.close()
    return rows


def test_valid_event_recorded(env):
    r = env.post("/score/api/event", json={"event": "page_view", "visitor": "abc123", "variant": "A", "src": "email-c1", "meta": ""})
    assert r.status_code == 200, r.text
    rows = _rows()
    assert len(rows) == 1 and rows[0][0] == "page_view" and rows[0][3] == "email-c1"


def test_unknown_event_rejected(env):
    r = env.post("/score/api/event", json={"event": "rm_rf", "visitor": "x"})
    assert r.status_code == 400
    assert _rows() == []


def test_extra_keys_rejected_outright(env):
    """A client bug or probe adding unexpected keys — the whole payload is dropped."""
    r = env.post("/score/api/event", json={"event": "page_view", "visitor": "x", "domain": "victim.com"})
    assert r.status_code == 400
    assert _rows() == []


@pytest.mark.parametrize("meta", [
    "owner@trucking.com",                     # email shape
    "checked victim-company.com today",       # domain shape
    "report for acme.io",
])
def test_pii_shaped_meta_never_stored(env, meta):
    r = env.post("/score/api/event", json={"event": "page_view", "visitor": "x", "meta": meta})
    assert r.status_code == 400
    rows = _rows()
    assert all(meta not in (row[4] or "") for row in rows)


def test_oversized_and_control_chars_rejected(env):
    assert env.post("/score/api/event", json={"event": "page_view", "visitor": "x", "meta": "a" * 401}).status_code == 400
    assert env.post("/score/api/event", json={"event": "page_view", "visitor": "x", "meta": "bad\x01char"}).status_code == 400
    assert env.post("/score/api/event", json={"event": "page_view", "visitor": "x" * 65}).status_code == 400
    assert _rows() == []


def test_every_allowlisted_event_accepted(env):
    from app.fleetscore.routes import FUNNEL_EVENTS
    for ev in sorted(FUNNEL_EVENTS):
        r = env.post("/score/api/event", json={"event": ev, "visitor": "v1"})
        assert r.status_code == 200, ev
    assert len(_rows()) == len(FUNNEL_EVENTS)


def test_rate_limit_trips(env):
    for i in range(120):
        env.post("/score/api/event", json={"event": "page_view", "visitor": "x"})
    assert env.post("/score/api/event", json={"event": "page_view", "visitor": "x"}).status_code == 429
