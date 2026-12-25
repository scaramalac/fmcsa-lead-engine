"""P17: contact tags — normalization, workspace isolation, idempotency."""
import sqlite3
import pytest
from app.tags import ensure_tags_schema, add_tag, remove_tag, tags_for_email, emails_with_tag, tag_counts


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    yield c
    c.close()


def test_add_and_read(conn):
    t = add_tag(conn, 2, "Fleet@Example.com", "Hot Lead!")
    assert t == "hot-lead"
    assert tags_for_email(conn, 2, "fleet@example.com") == ["hot-lead"]


def test_normalization(conn):
    assert add_tag(conn, 1, "a@b.com", "  Mega  Fleet ") == "mega-fleet"
    assert add_tag(conn, 1, "a@b.com", "vip###") == "vip"


def test_idempotent(conn):
    add_tag(conn, 1, "a@b.com", "vip")
    add_tag(conn, 1, "a@b.com", "vip")
    assert tag_counts(conn, 1)[0]["uses"] == 1


def test_workspace_isolation(conn):
    add_tag(conn, 1, "a@b.com", "vip")
    add_tag(conn, 2, "a@b.com", "cold")
    assert tags_for_email(conn, 1, "a@b.com") == ["vip"]
    assert tags_for_email(conn, 2, "a@b.com") == ["cold"]
    assert tag_counts(conn, 2)[0]["tag"] == "cold"


def test_remove(conn):
    add_tag(conn, 1, "a@b.com", "vip")
    remove_tag(conn, 1, "a@b.com", "vip")
    assert tags_for_email(conn, 1, "a@b.com") == []
    remove_tag(conn, 1, "a@b.com", "nonexistent")  # no error


def test_invalid_rejected(conn):
    with pytest.raises(ValueError):
        add_tag(conn, 1, "not-an-email", "vip")
    with pytest.raises(ValueError):
        add_tag(conn, 1, "a@b.com", "")


def test_emails_with_tag(conn):
    add_tag(conn, 1, "a@b.com", "vip")
    add_tag(conn, 1, "c@d.com", "vip")
    assert sorted(emails_with_tag(conn, 1, "vip")) == ["a@b.com", "c@d.com"]
