"""Item 8 guard: no 'now' inside SQL strings anywhere in app/."""
import re


def test_no_now_in_sql():
    violations = []
    for fn in ("app/ses.py", "app/outreach.py", "app/alerts.py", "app/main.py", "app/authx.py", "app/onboarding_api.py", "app/deliverability.py"):
        src = open(fn).read()
        # any sqlite time function referencing 'now'
        for m in re.finditer(r"(?:datetime|strftime|date|time)\('now'", src):
            line = src[:m.start()].count("\n") + 1
            violations.append(f"{fn}:{line}")
    assert not violations, "SQL 'now' found at: " + ", ".join(violations)


def test_clockts_registered_and_simulatable():
    import sqlite3
    from datetime import datetime
    import app.clock as clock
    conn = sqlite3.connect(":memory:")
    clock.register_clock(conn)
    real = conn.execute("SELECT clockts()").fetchone()[0]
    assert real.startswith("20")
    clock.clock_override = datetime(2030, 6, 15, 12, 0, 0)
    try:
        sim = conn.execute("SELECT clockts()").fetchone()[0]
        assert sim == "2030-06-15T12:00:00Z", sim
        off = conn.execute("SELECT clockts('-30 minutes')").fetchone()[0]
        assert off == "2030-06-15T11:30:00Z", off
        dyn = conn.execute("SELECT clockts(?)", ("-7 days",)).fetchone()[0]
        assert dyn == "2030-06-08T12:00:00Z", dyn
    finally:
        clock.clock_override = None
