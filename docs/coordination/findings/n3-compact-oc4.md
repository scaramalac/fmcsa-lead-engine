# n3-01 compact template adversarial probe (OC-4)

Branch: `oc/n3-compact-oc4` (from `413ececb29bd963fab906671ba342c33e7a6b2be`)
Lane card: `docs/coordination/lanes/n3-01.md` (origin/master)
Scope: verify-only (no fixes, no PR)

## Target
`app/fleetscore/pdfreport/engine.py` compact template (`build_report(..., template="compact")`, `normalize_template`, compact header/footer/layout branches).

## Method
- Added `tests/test_n3_compact.py` (synthetic fixtures, no network).
- Reused the six extreme scenarios from `tests/test_pdf_extreme_layout.py` (`findings_25`, `domain_55`, `no_branding`, `zero_score`, `perfect_100`, `empty_findings`).
- Rendered compact PDFs via `build_report` and measured with `pymupdf` (page count, blank pages, folio presence, 36pt margin violations, cover-score overlap, text-span collisions).
- Exercised template validation/precedence via `normalize_template` and FastAPI `TestClient` on real endpoints (`/score/api/sample-report`, `/score/api/report`).

## Results (32 passed, 6 xfailed)

### Per-scenario compact measurements
| Scenario | Compact pages | Blank pages | Folio | Cover-score overlap | 36pt margin violations | Text collisions |
|---|---:|---:|---|---|---:|---:|
| domain_55 | 10 | none | present | none | 1 (footer p10) | none |
| empty_findings | 10 | none | present | none | 1 (footer p10) | none |
| findings_25 | 10 | none | present | none | 1 (footer p10) | none |
| no_branding | 10 | none | present | none | 1 (footer p10) | none |
| perfect_100 | 10 | none | present | none | 1 (footer p10) | none |
| zero_score | 10 | none | present | none | 1 (footer p10) | none |

- 36pt margin violation observed in all 6 scenarios (xfailed, verify-only): compact footer confidential text span on page 10 has bbox bottom `y1=775.999` (> `792-36=756` safe limit) in `engine.py` footer drawing path (`_footer_header` compact branch, footer baseline `y=16`, font size 6.8). Example: `"CONFIDENTIAL ... |  p.10" bbox=(36.00, 769.20, 268.51, 776.00)`.
- No blank pages, no missing folios, no cover score-digit overlaps, and no measured text-span collisions were observed.

### Page-count target (6-9) claim
- Lane card states target 6-9 for EVERY scenario. Actual compact output is **10 pages for every scenario** (all 6 xfailed as outside target). Standard output for same scenarios is 12 pages (or 10 in some cases) depending on scenario; compact is smaller than standard but not within 6-9.

### Zero/perfect score rendering
- `zero_score` and `perfect_100` both render in compact mode (10 pages, no blank pages, no cover-score overlap).

### Template validation / precedence
- `normalize_template`: accepts `None/""/"standard"/"compact"/" COMPACT "`; rejects unknown values (`"fancy"`, `"standard;drop"`).
- Endpoints reject invalid template with `422` and explicit message `"template must be one of: standard, compact"`:
  - `/score/api/report?token=...&template=fancy` -> 422
  - `/score/api/sample-report?template=../evil` -> 422
  - `/score/api/sample-report?template=COMPACT;rm` -> 422
- Precedence (observed): explicit query param is honored over operator-saved setting. With operator setting `template=compact` in settings DB, `/score/api/sample-report?template=standard` returns standard-sized PDF (12 pages) while `template=compact` returns compact (10 pages). `/score/api/report` likewise renders compact when `template=compact` is explicitly passed and standard when `template=standard` is passed.
- Default behavior observed: `/score/api/sample-report` route default is `standard` (signature default) and normalizes invalid values to 422; `/score/api/report` uses explicit param if provided else operator branding `template` else `standard`.

## Limitations / notes
- No engine fixes made (verify-only).
- No PR created.
- `/score/api/sample-report.pdf` path mentioned mentally during test authoring is not a real route in this build; validation covered real routes.
- Measurements are based on pymupdf text spans; visual raster inspection was not required by lane card.

## Validation
- `python -m pytest -q tests/test_n3_compact.py --no-header -p no:warnings` => `32 passed, 6 xfailed in 11.46s`
