# n2-02 QR Implementation Adversarial Probe (OC-2)

**Scope:** `oc/n2-qr` @ `3946238` (origin/master snapshot per lane card). Targets: `app/fleetscore/pdfreport/qr.py`, wiring in `engine.py` Section 9, `snapshots.py` qr_enabled passthrough. Verify-only; no fixes.

## Tests
`tests/test_n2_qr_probe.py` — 12 passed (synthetic).

## Findings

### F1 — `qr_enabled` type confusion / inconsistent validation (Medium)
- **Repro:** save/load branding with `qr_enabled: "true"` (string). `load_operator_settings()` accepts it because the `elif k in allowed and isinstance(v,str) and v.strip()` branch stores any allowed key with a non-empty string (`snapshots.py`, allowed list includes `qr_enabled`). `load_branding()` returns `qr_enabled == "true"`.
- **Renderer behavior:** `qr_for_branding()` uses `branding.get("qr_enabled") is not True` (`qr.py`) so string `"true"` is rejected and QR not rendered.
- **Also probed:** `1`, `"1"`, `"True"`, `"yes"` are rejected by renderer (strict `is True`); but string forms would also be stored by settings loader as truthy-looking strings if saved.
- **Impact:** operator/API can persist a value that looks enabled but silently disables QR; confusing/inconsistent contract.
- **Evidence:** `test_qr_enabled_type_confusion`, `test_qr_enabled_non_bool_in_settings_ignored`.

### F2 — booking_url validator allows control chars / unsafe URL payloads (Low/Medium)
- **Repro:** `make_qr_drawing("https://example.com/book\\nX:bad")` and `...\\r\\nX:bad` and `...\\t` return a QR drawing (accepted). Validator only checks `startswith("https://")`, length <= 300, and no `@` (`qr.py`).
- **Also accepted (by design, but risky):** query/fragment containing `javascript:` text or `<script>` strings are accepted (still https scheme) — QR encodes them; not a JS execution in PDF, but garbage/abusive payloads pass.
- **Rejected as expected:** non-https, `javascript:` scheme, userinfo `@`, over-301 chars, empty/None.
- **Length boundary:** exactly 300 accepted, 301 rejected.
- **Unicode/IDN:** `https://bücher.example.com/book` is accepted by validator (does not crash; segno handled it in this environment).
- **Whitespace padding:** stripped and accepted.
- **Impact:** malformed/control-char URLs can be embedded in QR; no hard validation of hostname/URL syntax.
- **Evidence:** `test_booking_url_length_boundaries`, `test_booking_url_rejects_bad_schemes_and_userinfo`, `test_booking_url_unicode_whitespace_control_cases`.
- **Fix:** parse with `urllib.parse`, require https, hostname present, no userinfo, no control chars/whitespace, optional IDNA encode/validate; reject CR/LF/TAB/NUL.

### F3 — QR generation exception escapes engine (degrades to 500, not no-QR) (Medium)
- **Repro:** monkeypatch `qr_for_branding` to raise; `build_report()` propagates exception.
- **Evidence:** `test_engine_build_report_degrades_when_qr_generation_raises` expects and observes exception.
- **Impact:** malformed/unexpected QR path can crash report generation instead of degrading gracefully to no-QR. (Direct segno.make failure is caught inside `make_qr_drawing`, but engine does not guard the `qr_for_branding` call.)
- **Fix:** wrap `qr_for_branding(...)` in try/except in `engine._consultation` and fall back to `None`.

### F4 — QR/contact layout overlap risk (Low, geometry probe)
- **Probe:** rendered Section 9 with QR + both CTA buttons + all contact fields + long values via PyMuPDF; no text-block intersection detected between "Scan to book" and contact blocks.
- **Residual risk:** QR is drawn at fixed position (`qr_x=430, qr_y=by-90`, size 70) while contact block starts at `cy = by-50` and goes downward (`cy -= 18` per line). With 3 contact lines this occupies y ~ (by-50) down to (by-86) area near QR label (`by-100`); no overlap in measured case, but spacing is tight and depends on content. Contact text is not bounded to avoid QR x-range.
- **Evidence:** `test_engine_render_qr_overlap_probe_pymupdf`.

### F5 — qr_enabled settings round-trip works only for strict bool (Informational)
- **Repro:** bool `True`/`False` survives save/load through `load_branding()` when stored as JSON bool in `pdf_report_settings_w*`.
- **Evidence:** `test_qr_enabled_round_trip_api_to_load_branding`.

## Not observed
- segno.make exceptions and empty-matrix results degrade to `None` inside `make_qr_drawing` (good).
- Non-https / userinfo / >300 chars rejected.

## Validation
`AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n2_qr_probe.py --no-header -p no:warnings` => 12 passed.
