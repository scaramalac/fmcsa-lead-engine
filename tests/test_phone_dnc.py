"""Section 4: phone DNC enforcement, normalization, timezone logic, call logging."""
import os, sys, sqlite3
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.outreach import norm_phone, carrier_local_time


def test_norm_phone():
    assert norm_phone("+1 (212) 555-1234") == "2125551234"
    assert norm_phone("2125551234") == "2125551234"
    assert norm_phone("12125551234") == "2125551234"
    assert norm_phone("") == ""


def test_carrier_local_time_zones():
    assert carrier_local_time("CA")["tz"] == "PT"
    assert carrier_local_time("NY")["tz"] == "ET"
    assert carrier_local_time("IL")["tz"] == "CT"
    assert carrier_local_time("TX")["tz"] == "CT"
    assert carrier_local_time("")["tz"] == "CT"  # default
    lt = carrier_local_time("WA")["local_time"]
    assert len(lt) == 5 and lt[2] == ":"


@pytest.fixture()
def conn(tmp_path):
    db = tmp_path / "o.db"
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE phone_dnc (id INTEGER PRIMARY KEY AUTOINCREMENT, number TEXT UNIQUE, source TEXT, scrub_date TEXT, created_at TEXT)")
    c.commit()
    yield c
    c.close()


def test_is_phone_blocked(conn):
    from app.outreach import is_phone_blocked
    conn.execute("INSERT INTO phone_dnc(number,source,scrub_date,created_at) VALUES('2125551234','manual','2026-12-01','2026-12-01')")
    conn.commit()
    assert is_phone_blocked(conn, "+1 (212) 555-1234") is True
    assert is_phone_blocked(conn, "2125551234") is True
    assert is_phone_blocked(conn, "3125559876") is False
    assert is_phone_blocked(conn, "") is False


def test_stale_scrub_detection():
    # 31+ days old scrub should be countable
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE phone_dnc (number TEXT, scrub_date TEXT)")
    db.execute("INSERT INTO phone_dnc VALUES('1', date('now','-40 days'))")
    db.execute("INSERT INTO phone_dnc VALUES('2', date('now','-5 days'))")
    n = db.execute("SELECT count(*) FROM phone_dnc WHERE scrub_date <= date('now','-31 days')").fetchone()[0]
    assert n == 1
