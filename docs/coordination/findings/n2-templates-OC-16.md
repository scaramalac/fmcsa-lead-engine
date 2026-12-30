# n2 Template Selection Findings (OC-16)

## Scope
- Lane: `docs/coordination/lanes/n2-06.md` (n2, implementation)
- Base: `39462381e0ac60c630622d47070c49320d4819a9` (`oc/n2-templates`)
- No new dependencies. No PR.

## Implemented
- Added a second built-in template variant `compact` in `app/fleetscore/pdfreport/engine.py` via parameterization: `build_report(..., template="standard"|"compact")` + `normalize_template()`.
  - `compact`: same sections/content model, tighter spacing (smaller body/heading sizes, tighter margins/header/footer, fewer forced page breaks in mid-report flow), omits the long scorecard radar-omission note. Target 6-9 pages (test enforces <=9 and < standard).
  - No copy-paste fork; shared section builders and single build path.
- `template` field added to PDF settings (`app/cyber2027_api.py`): allowed field, server-side validation (`standard`/`compact` only), unknown => 422.
- Template threaded through report surfaces:
  - `/score/api/report?token=...&template=...` validates template (422 on unknown), passes to engine.
  - `/score/api/sample-report?template=...` validates template, per-template cache.
  - Cyber preview endpoint accepts `template` query (or saved setting), validates, passes to engine.
- `app/fleetscore/pdfreport/snapshots.py` operator settings now preserve validated `template`.
- UI: `static/cyber_pdf_templates.js` injects a "Report template" select into existing PDF Report Settings panel, loads/saves via existing `/api/cyber2027/pdf-report-settings`, appends template to preview links. `static/app.js` save payload includes `template`; `static/index.html` includes script.
- Tests: `tests/test_n2_templates.py` covers both templates render valid PDFs, compact shorter, unknown template rejected (engine + sample/report routes + settings API), default unchanged.

## Validation
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n2_templates.py tests/test_pdf_report.py --no-header -p no:warnings` => `28 passed`.

## Not done / limits (honest)
- No "exactly N pages" guarantee across all data shapes; compact is constrained by test to 6-9 pages for the representative fixture and is structurally tighter.
- No per-section enable/disable UI beyond existing behavior; sections remain the same set.
- Did not add template selection to the public score-page download button (only server endpoints + operator preview/settings path).
- Existing sample-report global `_SAMPLE_CACHE` remains for backward compat; per-template cache added on function attribute.
- Did not run full test suite (lane specified targeted tests).
