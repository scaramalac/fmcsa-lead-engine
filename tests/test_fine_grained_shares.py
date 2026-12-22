"""Fine-grained per-status share overrides: withdrawn/revoked/suspended/none can be
weighted independently once any aq_share_<fine> is set; pooled mode unchanged otherwise."""
from tests.test_status_autoqueue import env, get_conn  # noqa: F401 — reuses the proven fixture


def _q(env):
    conn = get_conn(env)
    rows = {r["dot_number"] for r in conn.execute("SELECT dot_number FROM outreach_leads").fetchall()}
    conn.close()
    return rows


def _set(conn, k, v):
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))


def test_fine_mode_withdrawn_only(env):
    conn = get_conn(env)
    for k in ("aq_share_active", "aq_share_pending", "aq_share_inactive"):
        _set(conn, k, "0")
    _set(conn, "aq_share_other", "5")
    _set(conn, "aq_share_withdrawn", "100")
    conn.commit(); conn.close()
    env["ses"].auto_queue_leads()
    q = _q(env)
    assert "W1" in q, f"withdrawn must be queued under its own share: {q}"
    assert "N1" not in q, "none has no fine share — pooled other budget must not leak in fine mode"
    assert "R1" not in q, "revoked has no fine share in fine mode"


def test_fine_mode_multiple_weighted(env):
    conn = get_conn(env)
    for k in ("aq_share_active", "aq_share_pending", "aq_share_inactive"):
        _set(conn, k, "0")
    _set(conn, "aq_share_withdrawn", "50")
    _set(conn, "aq_share_none", "50")
    conn.commit(); conn.close()
    env["ses"].auto_queue_leads()
    q = _q(env)
    assert "W1" in q and "N1" in q
    assert "R1" not in q


def test_pooled_mode_unchanged_without_overrides(env):
    conn = get_conn(env)
    for k in ("aq_share_active", "aq_share_pending", "aq_share_inactive"):
        _set(conn, k, "0")
    _set(conn, "aq_share_other", "100")
    conn.commit(); conn.close()
    env["ses"].auto_queue_leads()
    q = _q(env)
    # pooled mode: all other-group statuses draw from the shared 'other' budget
    assert "W1" in q and "R1" in q and "N1" in q, f"pooled grouping must be preserved: {q}"
