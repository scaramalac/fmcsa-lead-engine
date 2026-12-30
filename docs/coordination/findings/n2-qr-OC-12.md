# n2 QR implementation adversarial probe findings (OC-12)

## Scope / branch
- Lane card: `git show origin/master:docs/coordination/lanes/n2-02.md`
- Branch: `oc/n2-qr` from `39462381e0ac60c630622d47070c49320d4819a9` (per card).
- Target (verify-only, no fixes): `app/fleetscore/pdfreport/qr.py`, wiring in `engine.py` Section 9, `snapshots.py` qr_enabled passthrough (+ observed save-path wiring in `app/cyber2027_api.py`).
- Files added: `tests/test_n2_qr_probe.py`, `docs/coordination/findings/n2-qr-OC-12.md`.

## 1) `qr_enabled` type confusion (truthy non-bool)
**Observed behavior (mixed, inconsistent across layers):**
- `qr_for_branding` (`qr.py:51-57`): gates on `branding.get("qr_enabled") is not True` -> only actual bool `True` renders QR. Truthy non-bools `"true"`, `"1"`, `1`, `1.0`, `"yes"`, `[True]` are rejected (return `None`).
- `load_operator_settings` (`snapshots.py:188-191`): accepts `qr_enabled` via TWO paths: (a) `if k == "qr_enabled" and isinstance(v, bool): out[k]=v` (bool OK), and also (b) `elif k in allowed and isinstance(v, str) and v.strip(): out[k]=v` because `qr_enabled` is in `allowed` and a non-empty string is a str. Result: stored string `"true"` survives load as `"true"` (type confusion). Bool `False` survives as `False`.
- `engine.py` uses `qr_for_branding` (identity check) so a stored string `"true"` would NOT render QR even if present.
- **Net:** render gate is strict (`is True`); load passthrough is loose for strings (type confusion) but still harmless for rendering because render gate is stricter. No crash.

## 2) `booking_url` edge cases
`_valid_booking_url` (`qr.py:7-13`): accepts `isinstance(str)`, strips whitespace, requires `startswith("https://") and len(url) <= 300 and "@" not in url`. No other validation.
- Exactly 300 chars: **accepted**.
- 301 chars: **rejected** (returns `None`).
- Unicode/IDN host (`https://b?cher.example.test/book`): **accepted** by validator (no ASCII/IDN check). (segno/QR generation not separately proven beyond validator here; validator does not block.)
- userinfo (`user@...`, `a@b`): **rejected** (`@` check).
- Query/fragment containing `javascript:`: **accepted** (no scheme-in-query/fragment filtering; only https prefix/@/len checked).
- Control chars: **not rejected**. Validator strips outer whitespace only; embedded `\x01` survives. Trailing `\x1f` was observed stripped by `.strip()` in validator (observed: input ending with `\x01\x00\x1f` -> `...\x01\x00`).
- Whitespace padding: **stripped and accepted**.
- Non-https / wrong types (`http://`, `None`, `123`): **rejected**.

## 3) Engine rendering (QR + buttons + contact block, all contact fields set)
Built report with `qr_enabled=True`, valid https `booking_url` + `score_url`, and all contact fields set (phone/email/website/advisor name/title). 
- **Result:** PDF renders successfully (`%PDF-`), all contact fields present in extracted text, booking + score link annotations present.
- **Layout overlap probe (pymupdf):** no overlapping text blocks detected on final page (no substantial intersection >5px and >20% of smaller block area). No visual overlap defect observed by this heuristic.
- Note: QR is drawn at fixed `x=430,y=by-90` (size 70) while contact block starts at `by-50` and goes downward (`cy -= 18`) at x=30; different x regions, so no collision in this configuration.

## 4) Malformed segno input / crash safety
- `make_qr_drawing` catches exceptions from `segno.make`/matrix handling and returns `None` (verified by monkeypatching `segno.make` to raise). 
- `qr_for_branding` returns `None` when drawing fails. 
- `build_report` completes successfully with QR enabled when segno fails (degrades to no-QR; no 500/crash). 
- Bad inputs (`""`, `javascript:...`, `http://`, `None`, missing/empty branding) return `None` without crash.

## 5) Settings propagation: `qr_enabled` saved via API survives load_branding round-trip
**Observed behavior (defect/mismatch, verify-only):**
- `POST /api/cyber2027/pdf-report-settings` saves via `save_pdf_settings` (`app/cyber2027_api.py`), which only iterates `PDF_SETTING_FIELDS` (`report_title, advisor_name, advisor_title, phone, email, website, booking_url, score_url, brand_line, disclaimer, navy, teal, enabled, sections`) ? **`qr_enabled` is NOT in `PDF_SETTING_FIELDS`**.
- Therefore posting `qr_enabled:true` is silently dropped; response settings and subsequent GET do not contain `qr_enabled`.
- `load_operator_settings` (`snapshots.py`) would return `qr_enabled` if it were stored as bool/str (see probe 1), but the save path never stores it. Round-trip via API **does NOT persist qr_enabled**.
- Control: manually stored `qr_enabled: true` (bool) in `pdf_report_settings_w*` row IS returned by `load_operator_settings`.

## Validation
- `python -m pytest tests/test_n2_qr_probe.py -q` -> `8 passed, 10 warnings in 10.83s`

## Risk summary (report-only)
- **P1 (functional):** `qr_enabled` cannot be persisted through the PDF settings API (field missing from `PDF_SETTING_FIELDS` / save handler) so QR cannot be enabled via operator settings round-trip.
- **P2 (validation/type):** `_valid_booking_url` accepts unicode hosts, `javascript:` in query/fragment, and embedded control chars; `load_operator_settings` accepts `qr_enabled` as string (type confusion) though render gate requires bool `True`.
- **No crash** observed for malformed segno/input; rendering degrades safely.
