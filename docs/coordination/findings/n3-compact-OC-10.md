# n3-01 compact template adversarial probe (OC-10)

## Scope
- Lane card: `docs/coordination/lanes/n3-01.md` (`git show origin/master:docs/coordination/lanes/n3-01.md`)
- Branch: `oc/n3-compact` (from `413ececb29bd963fab906671ba342c33e7a6b2be`)
- Target: `app/fleetscore/pdfreport/engine.py` compact template (n2-06).
- Mode: verify-only, report-only. No fixes.

## What was probed
- Compact renders across all 6 extreme scenarios (reused `tests/test_pdf_extreme_layout.py` fixtures/scenarios): `findings_25`, `domain_55`, `no_branding`, `zero_score`, `perfect_100`, `empty_findings`.
- Margin violations (36pt), text collisions, blank pages, page-number presence/sequential markers, page-count 6-9 target for EVERY scenario, zero/perfect score rendering, 55-char domain visibility, empty-findings fabrication check.
- Template query-param validation on all report endpoints present; precedence (explicit param vs operator setting vs default); compact footer/header collision at small sizes.
- Measurement tool: `pymupdf` text spans/boxes.

## Page counts (compact, every scenario)
- `findings_25`: 9 pages
- `domain_55`: 8 pages
- `no_branding`: 8 pages
- `zero_score`: 9 pages
- `perfect_100`: 7 pages
- `empty_findings`: 7 pages

Observation: all six scenarios fall within 6-9 pages (7-9 observed). No scenario exceeded 9 or fell below 6.

## Margin violations (36pt) — observed in compact for all scenarios
Compact uses smaller header/footer (`engine.py:121-158`, compact header_h=22/footer_y=16; header text y=PAGE_H-14, footer text y=16) but the 36pt margin invariant is still violated by footer/header/confidential text (same class as n1 extreme-layout finding). Representative measured violations (`domain_55`, pymupdf):
- p2 size=7.00 bbox=(36.00,19.40,239.30,27.80) text=`CONFIDENTIAL — prepared for the authorized requ...` (footer confidential line)
- p2 size=7.00 bbox=(519.84,19.40,576.00,27.80) text=`Page 2` (footer page number)
- p2 size=7.92 bbox=(36.00,12.48,193.21,21.92) text=`Cybersecurity Assessment Report` (header)
- p2 size=7.00 bbox=(515.32,12.50,576.00,20.90) text=`CONFIDENTIAL` (header)
- p3+ same footer/header pattern repeats on content pages.

Also reproduced across all scenarios by `test_compact_every_text_span_within_36pt_margins` (6 xfailed, strict, evidence).

## Text collisions / blank pages / page numbers
- No obvious text-span collisions detected by bbox-overlap heuristic (>4pt x/y overlap) in any compact scenario.
- No blank pages (<=20 chars) in any compact scenario.
- Page markers present/sequential for content pages (compact footer uses `p.N`; cover excluded). No missing markers detected.
- No cover score-digit overlap detected (zero/perfect/normal).

## Zero/perfect score rendering
- `zero_score` compact: cover contains score digit `0` and `Grade F`.
- `perfect_100` compact: cover contains score digit `100` and `Grade A`.
- `empty_findings` compact: contains `No findings`; no fabricated `F-01`.
- `domain_55` compact: full 55-char domain visible on cover.

## Template query-param validation (endpoints)
Lane asked for "template query-param validation on all three endpoints". Actual report endpoints accepting `template` (fleetscore router):
- `GET /score/api/report?token=...&template=...` (`app/fleetscore/routes.py:357-384`) — validates via `normalize_template`; invalid -> 422 `{"error":"template must be one of: standard, compact"}`; missing template defaults to operator setting (`load_branding().get("template") or "standard"`).
- `GET|HEAD /score/api/sample-report?template=...` (`app/fleetscore/routes.py:441-452`) — validates via `normalize_template`; invalid -> 422 same error; default is function arg `standard` (not operator setting).
- No third PDF report generation endpoint found in fleetscore router/app routes. (`/score/api/prepare` and `/score/api/check` do not accept template.)

## Precedence correctness
- `/score/api/report` (real report): explicit `template` param > operator-saved `branding.template` > default `standard` (code: routes.py:367-372; verified by tests).
- `/score/api/sample-report`: explicit param works; when param omitted, default is `standard` from function signature even if operator branding sets template=compact (code: routes.py:442 uses default arg; verified by test). This means sample endpoint does NOT follow operator-setting precedence when param missing (differs from report endpoint).

## Compact footer/header collision (small sizes / long strings)
- Tested long report title + long domain with compact template. No span bbox collisions detected by heuristic; compact header truncates title with width loop; compact footer truncates confidential text with ellipsis logic.
- Residual risk: truncation is character-based (`rt[:-2]`) / width-loop; visually safe in measured case but still shares the 36pt-margin violation class (footer/header text sits below/above safe margin).

## Tests / validation
- Added `tests/test_n3_compact.py` (verify-only).
- Validation: `python -m pytest tests/test_n3_compact.py -q` -> `42 passed, 6 xfailed, 5 warnings`.
- Xfails (strict, evidence): 6 scenarios for 36pt-margin invariant in compact (same margin-violation class; measured).

## Blockers / notes
- "All three endpoints" in lane card: only two template-accepting report endpoints exist; documented and asserted.
- No engine fixes made (verify-only).
