"""Spec 03 remainder: saved selection profiles — operator saves/loads/restores authority
targeting configurations as named, auditable units."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def sp(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    yield {"s": s, "db": db}
    db.close()


def test_save_and_load_roundtrip(sp):
    conn, s = sp["db"], sp["s"]
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_status_active','0',datetime('now'))")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_status_withdrawn','1',datetime('now'))")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('aq_share_active','55',datetime('now'))")
    conn.commit()
    s.save_selection_profile(conn, "withdrawn-heavy")
    # mutate live settings
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_status_active','1',datetime('now'))")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('aq_share_active','70',datetime('now'))")
    conn.commit()
    # load the profile back
    applied = s.apply_selection_profile(conn, "withdrawn-heavy")
    assert applied is True
    assert s.get_setting(conn, "send_status_active") == "0"
    assert s.get_setting(conn, "aq_share_active") == "55"


def test_list_profiles(sp):
    conn, s = sp["db"], sp["s"]
    s.save_selection_profile(conn, "alpha")
    s.save_selection_profile(conn, "beta")
    names = [p["name"] for p in s.list_selection_profiles(conn)]
    assert "alpha" in names and "beta" in names


def test_unknown_profile_refused(sp):
    assert sp["s"].apply_selection_profile(sp["db"], "does-not-exist") is False


def test_profiles_do_not_touch_holds(sp):
    """Applying a selection profile changes targeting/shares only — never reputation holds,
    never the global pause. Safety state is independent of selection profiles."""
    conn, s = sp["db"], sp["s"]
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('status_hold_active','evidence',datetime('now'))")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('sending_paused','1',datetime('now'))")
    conn.commit()
    s.save_selection_profile(conn, "snap")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('status_hold_active','',datetime('now'))")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('sending_paused','0',datetime('now'))")
    conn.commit()
    s.apply_selection_profile(conn, "snap")
    # holds and pause must remain as the operator left them — profile application must not resurrect them
    assert (s.get_setting(conn, "status_hold_active") or "") == ""
    assert (s.get_setting(conn, "sending_paused") or "0") == "0"
