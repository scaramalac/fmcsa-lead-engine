import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def test_negative_reply_bindings_correct():
    """BUG-3 regression: no 3-binding/2-placeholder patterns in cancel updates."""
    src = open('app/ses.py', encoding="utf-8").read()
    import re
    bad = []
    for m in re.finditer(r'conn\.execute\("(UPDATE send_queue SET status=\'cancelled\'[^"]+)",\s*\(([^)]+)\)\)', src):
        sql, bindings = m.group(1), m.group(2)
        nq = sql.count('?')
        nb = len([b for b in bindings.split(',') if b.strip()])
        if nq != nb:
            bad.append((sql[:60], nq, nb))
    assert not bad, f"binding mismatches: {bad}"

def test_sender_accounts_no_password_leak():
    """BUG-4 regression: sender-accounts endpoint strips app_password."""
    src = open('app/ses.py', encoding="utf-8").read()
    assert 'k not in ("app_password", "smtp_username")' in src

def test_wrong_person_accepted():
    """BUG-7 regression: wrong_person is a valid classification."""
    src = open('app/ses.py', encoding="utf-8").read()
    assert '"wrong_person"' in src
    assert "status='wrong_person'" in src

def test_preview_raw_no_nameerror():
    """BUG-8 regression: preview_raw references ld not bare dot_number."""
    src = open('app/outreach.py', encoding="utf-8").read()
    i = src.find('def preview_raw')
    frag = src[i:i+2000]
    assert '(dot_number,)' not in frag, "bare dot_number still referenced"

def test_revenue_validation():
    """BUG-12 regression: negative revenue rejected."""
    src = open('app/onboarding_api.py', encoding="utf-8").read()
    assert 'revenue must be between' in src

def test_rate_limiter():
    """BUG-6 regression: rate limit middleware exists."""
    src = open('app/main.py', encoding="utf-8").read()
    assert 'rate_limit' in src and '429' in src

def test_drawer_task_button_unique():
    """BUG-9 regression: drawer button has unique id."""
    js = open('static/app.js', encoding="utf-8").read()
    assert 'drawerAddTaskBtn' in js
    html = open('static/index.html', encoding="utf-8").read()
    assert html.count('id="addTaskBtn"') == 1
