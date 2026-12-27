"""Phase 6: configurable schedule policy tests."""
import importlib, sqlite3, datetime
ses = importlib.import_module("app.ses")


def test_policy_defaults_preserve_operator_directive():
    """Defaults: weekend follow-ups OFF, first-touches ON; weekdays everything ON."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    sat = datetime.datetime(2026, 12, 20)  # a Sunday
    pol = ses.sending_policy(conn, when=sat)
    assert pol["weekend"] and pol["first_touch"] and not pol["followup"]
    mon = datetime.datetime(2026, 12, 21)
    pol = ses.sending_policy(conn, when=mon)
    assert not pol["weekend"] and pol["first_touch"] and pol["followup"]
    conn.close()


def test_policy_configurable():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO settings VALUES('sched_we_followup','1','')")
    sat = datetime.datetime(2026, 12, 20)
    pol = ses.sending_policy(conn, when=sat)
    assert pol["followup"], "operator-enabled weekend followups must be honored"
    conn.close()


def test_policy_used_in_enqueue_not_hardcoded_weekend():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def enqueue_due_funnel_steps")
    body = src[i:i + 9000]
    assert "sending_policy(conn)" in body
    assert "pol[\"followup\"]" in body
    # the raw weekend test no longer gates step scheduling inside the loop
    assert "and us_weekend_now()" not in body


def test_policy_keys_whitelisted():
    src = open("app/ses.py", encoding="utf-8").read()
    for k in ["sched_we_first_touch", "sched_we_followup", "sched_wd_first_touch", "sched_wd_followup"]:
        assert '"%s"' % k in src, k
