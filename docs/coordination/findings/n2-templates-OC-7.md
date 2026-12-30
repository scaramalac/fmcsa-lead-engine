# n2-06 Templates (OC-7)

## Scope
- Lane: `docs/coordination/lanes/n2-06.md` (OC-7) read from `origin/devin/n2-lanes-b` (file absent on `origin/master`/`origin/master-fixed` in this round).
- Branch: `oc/n2-templates` from `39462381e0ac60c630622d47070c49320d4819a9`.
- Allowed files touched: `app/fleetscore/pdfreport/engine.py`, `app/fleetscore/pdfreport/snapshots.py`, `app/fleetscore/routes.py`, `app/cyber2027_api.py`, `static/cyber_pdf_settings.js`, `tests/test_n2_templates.py`, this findings file.

## Implementation
- Added built-in templates `standard` (default) and `compact` in `app/fleetscore/pdfreport/engine.py` with `REPORT_TEMPLATES`/`normalize_template()`.
- `build_report(snapshot, branding=None, template="standard")` now accepts/normalizes template (also honors `branding["template"]` when explicit template arg is default) and renders compact mode via parameterized layout (no copy-paste engine fork).
- Compact mode keeps the same sections/content structure and omits no required section; it uses tighter typography/spacers, condensed footer/header metrics, and section-flow spacing (no extra page breaks between main sections) to reduce page count. No radar chart page exists in this engine; none added.
- `app/fleetscore/pdfreport/snapshots.py` branding allowlist accepts/stores `template` only when value is `standard` or `compact`.
- `app/cyber2027_api.py` PDF settings now include `template` (`standard` default semantics), server-side validate unknown => 422, and preview endpoint accepts `template` query override.
- `app/fleetscore/routes.py` report/sample-report endpoints accept `template` query, validate unknown => 422, thread to `build_report`, and cache sample per template.

## UI / allowed-files constraint
- The lane asked for a select control in the existing PDF Report Settings panel, but that panel markup is in `static/index.html` and its load/save logic is in `static/app.js`; neither is in n2-06 allowed files. No existing `static/cyber*.js` is loaded by `index.html`.
- Allowed-file workaround: added `static/cyber_pdf_settings.js` (new file, allowed by `static/cyber*.js`) which injects a Template select into the existing panel and threads it through existing load/save calls when loaded.
- Limitation: because `static/index.html` is not allowed, the new script is not wired into the page by this change. Server-side storage/validation/rendering is fully functional; UI wiring requires adding `<script src="/static/cyber_pdf_settings.js"></script>` in `static/index.html` (or an equivalent allowed include point) in a lane that permits it.

## Tests
- `tests/test_n2_templates.py`: both templates render valid PDFs; compact is shorter/smaller than standard (compact page-count target 4-9 for sample fixture); default unchanged vs explicit standard; unknown template => 422 for sample-report, report endpoint, and PDF settings save; valid compact setting saves.

## Validation
- `$env:AWS_EC2_METADATA_DISABLED='true'; python -m pytest -q tests/test_n2_templates.py tests/test_pdf_report.py --no-header -p no:warnings` (recorded in command output for this lane run).
