"""Stan's Dec 22 decision (supersedes Dec 11): confirmation-page unsubscribe.
GET/HEAD never mutate; POST (human confirm or RFC 8058 one-click) suppresses immediately;
idempotent; individual unsubs do NOT suppress whole domains; events tracked separately
without tokens. Exercised through the real HTTP layer."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def u(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at) VALUES('D1','carrier@smallco.com','s','b','tok123','sent','2026-01-01')"
    )
    db.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at) VALUES('D1','carrier@smallco.com','s','b','pending','','2026-01-01','2026-01-01')"
    )
    db.commit()
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    yield {"s": s, "db": db, "client": client}
    db.close()


def _suppressed(db):
    return db.execute("SELECT count(*) FROM blocklist WHERE lower(value)='carrier@smallco.com'").fetchone()[0]


def test_get_never_mutates(u):
    """Point 1: a scanner bot issuing GET must not unsubscribe anyone."""
    resp = u["client"].get("/api/unsub/tok123")
    assert resp.status_code == 200
    assert _suppressed(u["db"]) == 0, "GET mutated subscription state"
    q = u["db"].execute("SELECT status FROM send_queue WHERE recipient='carrier@smallco.com'").fetchone()[0]
    assert q == "pending", "GET cancelled queued messages"
    assert "confirm" in resp.text.lower() and "<button" in resp.text.lower()


def test_head_never_mutates(u):
    u["client"].head("/api/unsub/tok123")
    assert _suppressed(u["db"]) == 0


def test_post_confirms_and_suppresses(u):
    """Points 4+7: explicit confirmation suppresses immediately and cancels pending messages."""
    resp = u["client"].post("/api/unsub/tok123")
    assert resp.status_code == 200
    assert _suppressed(u["db"]) >= 1, "POST did not suppress recipient"
    st = u["db"].execute("SELECT status FROM send_queue WHERE recipient='carrier@smallco.com'").fetchone()[0]
    assert st == "cancelled"


def test_repeated_requests_idempotent(u):
    """Point 6: repeated POSTs neither error nor duplicate records."""
    for _ in range(3):
        u["client"].post("/api/unsub/tok123")
    assert _suppressed(u["db"]) == 1


def test_individual_unsub_does_not_suppress_domain(u):
    """Point 10: an individual unsubscribe suppresses the individual only."""
    u["client"].post("/api/unsub/tok123")
    n = u["db"].execute("SELECT count(*) FROM blocklist WHERE value='smallco.com' AND kind='domain'").fetchone()[0]
    assert n == 0, "individual unsubscribe suppressed the whole domain"


def test_events_tracked_by_kind_without_tokens(u):
    """Point 9: link visits and confirmations are distinct event kinds; the token never leaks."""
    u["client"].get("/api/unsub/tok123")
    u["client"].post("/api/unsub/tok123")
    rows = u["db"].execute(
        "SELECT event_type, notes FROM outreach_events WHERE dot_number='D1' OR notes LIKE '%smallco%' ORDER BY id"
    ).fetchall()
    kinds = [r["event_type"] for r in rows]
    assert "unsub_link_visit" in kinds, f"no link-visit event: {kinds}"
    assert "unsub_confirmed" in kinds, f"no confirmation event: {kinds}"
    for r in rows:
        assert "tok123" not in (r["notes"] or ""), "sensitive token leaked into event log"


def test_rfc8058_one_click_distinguished(u):
    """Point 5+9: mailbox-provider one-click POSTs unsubscribe WITHOUT the confirm page and
    are tracked separately."""
    resp = u["client"].post("/api/unsub/tok123", content="List-Unsubscribe=One-Click",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert resp.status_code == 200
    assert _suppressed(u["db"]) == 1, "one-click POST did not suppress"
    rows = u["db"].execute("SELECT event_type FROM outreach_events WHERE dot_number='D1'").fetchall()
    kinds = [r["event_type"] for r in rows]
    assert "unsub_mailbox_provider" in kinds, f"mailbox-provider unsub not distinguished: {kinds}"


def test_never_auto_restore(u):
    """Point 8: nothing in the flow removes suppression once applied."""
    u["client"].post("/api/unsub/tok123")
    u["client"].post("/api/unsub/tok123")
    assert _suppressed(u["db"]) == 1


def test_invalid_token_still_safe(u):
    resp = u["client"].post("/api/unsub/not-a-real-token")
    assert resp.status_code == 200  # no oracle: same page either way
    assert _suppressed(u["db"]) == 0
