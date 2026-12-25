"""P18: template versioning — prior state snapshotted on every edit, monotonic versions."""
import sqlite3
import pytest
from app.outreach import ensure_template_versions, snapshot_template_version


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE templates(
        id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, name TEXT, subject TEXT,
        body TEXT, active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT)""")
    c.execute("INSERT INTO templates(channel,name,subject,body,active) VALUES('email','intro','hi','body v1',1)")
    c.commit()
    yield c
    c.close()


def test_snapshot_captures_prior_state(conn):
    snapshot_template_version(conn, 1)
    conn.execute("UPDATE templates SET body='body v2' WHERE id=1")
    conn.commit()
    rows = conn.execute("SELECT * FROM template_versions WHERE template_id=1").fetchall()
    assert len(rows) == 1
    assert rows[0]["body"] == "body v1"  # the PRIOR state, not the new one
    assert rows[0]["version"] == 1


def test_monotonic_versions(conn):
    for i in range(3):
        snapshot_template_version(conn, 1)
        conn.execute("UPDATE templates SET body=? WHERE id=1", (f"edit {i}",))
        conn.commit()
    versions = [r["version"] for r in conn.execute("SELECT version FROM template_versions WHERE template_id=1 ORDER BY version").fetchall()]
    assert versions == [1, 2, 3]


def test_missing_template_no_crash(conn):
    snapshot_template_version(conn, 999)  # must not raise
    assert conn.execute("SELECT count(*) FROM template_versions").fetchone()[0] == 0


def test_never_blocks_on_odd_schema(conn):
    # a connection where template_versions can't be created must not break the edit path
    c2 = sqlite3.connect(":memory:")
    c2.execute("CREATE TABLE template_versions(x TEXT)")  # wrong shape on purpose
    c2.execute("INSERT INTO template_versions VALUES('lock')")
    c2.commit()
    snapshot_template_version(c2, 1)  # swallows — versioning is best-effort by design
    c2.close()
