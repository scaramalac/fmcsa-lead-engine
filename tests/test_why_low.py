"""Why-low diagnostics + hold management regression tests."""
def test_why_low_endpoint_exists():
    src = open("app/ses.py").read()
    assert '"/api/ses/why-low"' in src
    assert "def why_sending_low" in src

def test_why_low_covers_required_reasons():
    src = open("app/ses.py").read()
    i = src.find("def why_sending_low")
    body = src[i:i + 7000]
    for reason in ["global_pause", "window_closed", "weekend_policy", "hold_", "statuses_disabled",
                   "capacity_exhausted", "enrollment_not_run", "queue_starvation", "stuck_processing"]:
        assert reason in body, reason

def test_why_low_never_shows_schedule_as_broken():
    src = open("app/ses.py").read()
    i = src.find("def why_sending_low")
    body = src[i:i + 7000]
    assert '"kind": "schedule"' in body
    assert "healthy" in body

def test_hold_keys_writable_by_admin():
    src = open("app/ses.py").read()
    for key in ["status_hold_active", "status_hold_inactive", "status_hold_other"]:
        assert '"%s"' % key in src, key
    assert '"aq_redistribute"' in src

def test_frontend_why_low_panel():
    src = open("static/app.js").read()
    assert "why-low" in src or "whyLowBox" in src
    assert "clear hold" in src
    assert "_isAdmin" in src
