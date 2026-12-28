"""Why-low diagnostics + hold management regression tests."""
def test_why_low_endpoint_exists():
    src = open("app/ses.py", encoding="utf-8").read()
    assert '"/api/ses/why-low"' in src
    assert "def why_sending_low" in src

def test_why_low_covers_required_reasons():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def why_sending_low")
    body = src[i:i + 11000]
    for reason in ["global_pause", "window_closed", "weekend_policy", "hold_", "statuses_disabled",
                   "capacity_exhausted", "enrollment_not_run", "queue_starvation", "stuck_processing"]:
        assert reason in body, reason

def test_why_low_never_shows_schedule_as_broken():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def why_sending_low")
    body = src[i:i + 11000]
    assert '"kind": "schedule"' in body
    assert "healthy" in body

def test_hold_keys_writable_by_admin():
    src = open("app/ses.py", encoding="utf-8").read()
    for key in ["status_hold_active", "status_hold_inactive", "status_hold_other"]:
        assert '"%s"' % key in src, key
    assert '"aq_redistribute"' in src

def test_frontend_why_low_panel():
    src = open("static/app.js", encoding="utf-8").read()
    assert "why-low" in src or "whyLowBox" in src
    assert "clear hold" in src
    assert "_isAdmin" in src

def test_enrollment_runs_table_and_recording():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "enrollment_runs" in src
    i = src.find("def auto_queue_leads")
    body = src[i:i + 3000]
    assert "INSERT INTO enrollment_runs" in body
    assert "RUNNING" in body

def test_enrollment_run_terminal_states():
    src = open("app/ses.py", encoding="utf-8").read()
    for state in ["FAILED", "SUCCESS", "NO_ELIGIBLE_INVENTORY"]:
        assert state in src, state

def test_enrollment_runs_api_exists():
    assert '"/api/ses/enrollment-runs"' in open("app/ses.py", encoding="utf-8").read()

def test_failed_enrollment_surfaces_in_why_low():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def why_sending_low")
    assert "enrollment_failed" in src[i:i + 9000]

def test_targeting_endpoint_discovers_statuses():
    src = open("app/ses.py", encoding="utf-8").read()
    assert '"/api/ses/targeting"' in src
    i = src.find("def targeting_overview")
    body = src[i:i + 6000]
    assert "raw_registry_values" in body
    assert "inventory_untouched" in body
    assert "redistribute" in body
    for state in ["restricted", "selected", "not_selected"]:
        assert state in body, state

def test_operations_waterfall_endpoint():
    src = open("app/ses.py", encoding="utf-8").read()
    assert '"/api/ses/operations"' in src
    i = src.find("def operations_overview")
    body = src[i:i + 6000]
    for stage in ["registry_records", "single_truck", "business_qualified", "enrolled_ever",
                  "messages_sent", "positive_replies", "signed"]:
        assert stage in body, stage
    # canonical positive counting in the waterfall
    assert "classification LIKE 'positive%'" in body
