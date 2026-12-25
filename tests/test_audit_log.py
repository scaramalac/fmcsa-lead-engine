"""P15: audit log — append-only, failure-safe, workspace-scoped."""
import sqlite3
import pytest
from app.audit import ensure_audit_schema, log_audit, read_audit


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    yield c
    c.close()


def test_log_and_read_roundtrip(conn):
    log_audit(conn, "Owner@Example.com", "campaign.pause", "campaign", 7, workspace_id=2, detail={"reason": "test"})
    rows = read_audit(conn, workspace_id=2)
    assert len(rows) == 1
    r = rows[0]
    assert r["actor_email"] == "owner@example.com"
    assert r["action"] == "campaign.pause"
    assert r["entity_id"] == "7"
    assert r["workspace_id"] == 2
    assert '"reason"' in r["detail"]
    assert r["ts"]


def test_workspace_scoping(conn):
    log_audit(conn, "a@x.com", "campaign.pause", "campaign", 1, workspace_id=1)
    log_audit(conn, "a@x.com", "campaign.pause", "campaign", 2, workspace_id=2)
    assert len(read_audit(conn, workspace_id=1)) == 1
    assert len(read_audit(conn, workspace_id=2)) == 1
    assert len(read_audit(conn)) == 2


def test_schema_auto_created(conn):
    log_audit(conn, "a@x.com", "test")
    assert conn.execute("SELECT count(*) FROM workspace_audit_log").fetchone()[0] == 1


def test_logging_never_raises(conn):
    # a broken connection must not propagate — logging is best-effort by design
    conn.close()
    log_audit(conn, "a@x.com", "test")  # must not raise


def test_detail_truncated(conn):
    log_audit(conn, "a@x.com", "test", detail={"big": "x" * 5000})
    row = read_audit(conn)[0]
    assert len(row["detail"]) <= 2000
