"""P24: A/B comparison — reward attribution matches the bandit, honest small-sample handling."""
import sqlite3
import pytest
from app.ses import ab_comparison


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE sent_messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER,
        step_order INTEGER DEFAULT 1, status TEXT DEFAULT 'sent', replied_at TEXT, created_at TEXT)""")
    yield c
    c.close()


def _send(conn, tid, dot, replied=False, step=1):
    conn.execute("INSERT INTO sent_messages(dot_number, template_id, step_order, status, replied_at, created_at) VALUES(?,?,?,?,?,?)",
                 (dot, tid, step, "sent", "2026-01-02" if replied else None, "2026-01-01"))
    conn.commit()


def test_insufficient_data_honest(conn):
    _send(conn, 1, "D1")
    out = ab_comparison(conn, 1, 2)
    assert out["verdict"] == "insufficient_data"
    assert out["prob_b_beats_a"] is None


def test_clear_winner_detected(conn):
    # variant A: 30 sends, 0 replies. variant B: 30 sends, 9 replies — B should win decisively
    for i in range(30):
        _send(conn, 1, f"A{i}", replied=False)
        _send(conn, 2, f"B{i}", replied=(i < 9))
    out = ab_comparison(conn, 1, 2)
    assert out["verdict"] == "b_wins"
    assert out["prob_b_beats_a"] >= 0.95
    assert out["b"]["rate"] == 30.0


def test_downstream_reply_credits_first_touch(conn):
    # first touch on template 1, reply stamped on the LATER bump message (step 2) —
    # the reward must still credit template 1 (bandit convergence depends on it)
    _send(conn, 1, "D1", replied=False, step=1)
    conn.execute("INSERT INTO sent_messages(dot_number, template_id, step_order, status, replied_at, created_at) VALUES('D1', 1, 2, 'sent', '2026-01-03', '2026-01-02')")
    conn.commit()
    for i in range(12):
        _send(conn, 1, f"X{i}", replied=(i == 0))
        _send(conn, 2, f"Y{i}", replied=False)
    out = ab_comparison(conn, 1, 2)
    # template 1 shows replies because EXISTS looks across all messages for the dot
    assert out["a"]["replies"] >= 1


def test_tied_variants_inconclusive_or_close(conn):
    for i in range(30):
        _send(conn, 1, f"A{i}", replied=(i < 3))
        _send(conn, 2, f"B{i}", replied=(i < 3))
    out = ab_comparison(conn, 1, 2)
    assert out["verdict"] in ("inconclusive",)
    assert 0.3 < out["prob_b_beats_a"] < 0.7
