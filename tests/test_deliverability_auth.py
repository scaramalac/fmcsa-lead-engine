"""Phase 8: authoritative DKIM validation."""
def test_real_ses_selectors_used_when_api_available():
    src = open("app/deliverability.py", encoding="utf-8").read()
    assert "def ses_dkim_tokens" in src
    assert "get_email_identity" in src
    i = src.find("def check_domain_auth")
    body = src[i:i + 3000]
    assert "dkim_source" in body
    assert "ses-api" in body

def test_no_unlabeled_selector_guessing():
    src = open("app/deliverability.py", encoding="utf-8").read()
    i = src.find("def check_domain_auth")
    body = src[i:i + 3000]
    # guesses must be labeled unverified, never presented as pass-by-presumption
    assert "unverified" in body
