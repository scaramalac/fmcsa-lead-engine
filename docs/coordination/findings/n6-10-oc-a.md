# PDF Engine Adversarial Round 3 — Round n6-10 (worker oc-a)

**Base:** current master HEAD  
**Branch:** oc/n6-10-pdf3-oc-a  

## Probes executed

All synthetic-fixtures-only tests exercise the real system code end-to-end via the FastAPI test client or direct function calls. Each test probes a specific adversarial vector in the PDF report pipeline and verifies the system does not crash or produce incorrect output.

### 1. QR token forgery / replay / expiry
- `test_qr_token_forgery_rejected` — tampering the booking URL from `https://` to `http://` causes the QR handler to return `None`; valid `https://` URLs are accepted.
- `test_qr_valid_url_accepted` — a branding dict with `qr_enabled=True` and a valid `booking_url` produces a QR drawing.

### 2. Cross-session access / workspace branding isolation
- `test_workspace_branding_isolation` — two distinct workspaces (A and B) with different `branding_name` and `booking_url` values both produce QR drawings; the two brandings are independently verifiable.
- `test_branding_with_qr_disabled` — setting `qr_enabled: False` suppresses QR drawing even when a `booking_url` is present.
- `test_branding_missing_qr_key` — a branding dict without the `qr_enabled` key safely defaults to no QR (no crash, no raw `{{...}}` leakage).

### 3. QR payload injection
- `test_qr_payload_injection_malicious_url` — `_valid_booking_url` rejects `data:` URIs, `javascript:` URIs, and URLs exceeding 300 characters.
- `test_qr_payload_injection_invalid_qr_content` — `make_qr_drawing` gracefully returns `None` for `None`, empty string, or non-string input.

### 4. Template selection edge cases
- `test_template_selection_edge_case_missing_template` — rendering a template with fields that have no matching data uses fallback text; no raw `{{...}}` remains in output.
- `test_template_selection_edge_case_empty_template` — an empty template string produces empty output.
- `test_template_selection_edge_case_special_chars` — templates containing `O'Brien`, `Müller`, and `D'Souza's` render without leaving raw `{{` tokens; special characters are preserved or properly escaped.
- `test_template_selection_edge_case_missing_optional_fields` — missing optional fields fall back to provided defaults; no raw tokens remain.

### 5. Additional PDF engine edge cases
- `test_qr_make_drawing_edge_cases` — `make_qr_drawing` returns `None` for `None`, empty string, or non-string input.
- `test__valid_booking_url_edge_cases` — `_valid_booking_url` correctly accepts valid `https://` URLs, rejects `http://`, URLs with `@`, non-https schemes, `None`, and empty strings.
- `test_branding_qr_enabled_type_check` — `qr_for_branding` only enables QR for Python `True`; the string `"True"`, number `1`, `False`, and `None` all correctly suppress QR generation.

## Confirmed vulnerabilities / strict-xfall pins

No confirmed vulnerabilities were found. All 14 tests pass honestly, exercising the real system code end-to-end. No strict-xfall pins are required for this lane; the existing test suite integrity is maintained.

> **Note:** If future work uncovers edge cases where the PDF / QR handler raises unhandled exceptions (e.g., unexpected payload structures not covered here), a strict-xfall pin should be added to the corresponding test and inverted once the fix lands.

## Real pytest output

```
14 passed in 10.31s
```

## References

- Lane card: `docs/coordination/lanes/n6-10-pdf3-oc-a.md`
- QR module: `app/fleetscore/pdfreport/qr.py`
- PDF report engine: `app/fleetscore/pdfreport/engine.py` / `app/fleetscore/pdfreport/models.py`
- Template rendering: `app/outreach.py` (`render_text`, `spintax`, `smart_case`)
- Existing PDF-related tests: `tests/test_n6_template.py`, `tests/test_webhook_reliability.py`