"""P22: thread assignments — workspace isolation, upsert semantics, validation."""
import sqlite3
import pytest
from app.assignments import (ensure_assignments_schema, assign_thread, unassign_thread,
                             set_thread_status, assignments_map, my_assignments)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    yield c
    c.close()


def test_assign_and_map(conn):
    assign_thread(conn, 2, "Fleet@x.com", "Recruiter@y.com", "owner@z.com")
    m = assignments_map(conn, 2)
    assert "fleet@x.com" in m
    assert m["fleet@x.com"]["assignee_email"] == "recruiter@y.com"
    assert m["fleet@x.com"]["status"] == "open"


def test_reassignment_upserts(conn):
    assign_thread(conn, 1, "a@x.com", "b@y.com", "o@z.com")
    assign_thread(conn, 1, "a@x.com", "c@y.com", "o@z.com")
    m = assignments_map(conn, 1)
    assert len(m) == 1
    assert m["a@x.com"]["assignee_email"] == "c@y.com"


def test_workspace_isolation(conn):
    assign_thread(conn, 1, "a@x.com", "b@y.com", "o@z.com")
    assert assignments_map(conn, 2) == {}
    assert len(assignments_map(conn, 1)) == 1


def test_unassign(conn):
    assign_thread(conn, 1, "a@x.com", "b@y.com", "o@z.com")
    unassign_thread(conn, 1, "a@x.com")
    assert assignments_map(conn, 1) == {}
    unassign_thread(conn, 1, "nonexistent@x.com")  # no error


def test_status_flow(conn):
    assign_thread(conn, 1, "a@x.com", "b@y.com", "o@z.com")
    set_thread_status(conn, 1, "a@x.com", "snoozed")
    assert assignments_map(conn, 1)["a@x.com"]["status"] == "snoozed"
    set_thread_status(conn, 1, "a@x.com", "done")
    assert my_assignments(conn, 1, "b@y.com") == []
    with pytest.raises(ValueError):
        set_thread_status(conn, 1, "a@x.com", "bogus")


def test_validation(conn):
    with pytest.raises(ValueError):
        assign_thread(conn, 1, "a@x.com", "not-an-email", "o@z.com")
    with pytest.raises(ValueError):
        assign_thread(conn, 1, "", "b@y.com", "o@z.com")


def test_my_assignments(conn):
    assign_thread(conn, 1, "a@x.com", "b@y.com", "o@z.com")
    assign_thread(conn, 1, "c@x.com", "d@y.com", "o@z.com")
    mine = my_assignments(conn, 1, "b@y.com")
    assert len(mine) == 1
    assert mine[0]["thread_key"] == "a@x.com"
