import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.outreach import subject_warnings

def test_re_subject_warns():
    assert any("Re:" in w or "Re" in w for w in subject_warnings("Re: hello"))

def test_fwd_warns():
    assert subject_warnings("Fwd: rates")

def test_fake_call_warns():
    assert subject_warnings("Following up on our call")

def test_clean_subject_no_warning():
    assert subject_warnings("Quick question") == []
    assert subject_warnings("Flatbed or step-deck?") == []

def test_re_threading_followup_no_warning():
    # Re: {{previous_subject}} is genuine threading — exempt from the deception warning
    assert subject_warnings("Re: {{previous_subject}}") == []

def test_static_re_subject_warns():
    assert len(subject_warnings("Re: hello")) == 1
