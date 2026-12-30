# n3 Compact Template Adversarial Probe (OC-11)

- Lane card: `git show origin/master:docs/coordination/lanes/n3-01.md`
- Branch: `oc/n3-compact` (cut from `413ececb29bd963fab906671ba342c33e7a6b2be`)
- Mode: verify-only. No fix. No PR.
- Targets: `app/fleetscore/pdfreport/engine.py` (n2-06 compact template), `app/fleetscore/routes.py` (report + sample-report), `app/cyber2027_api.py` (pdf-report-preview), `app/fleetscore/pdfreport/snapshots.py` (operator template setting).

## Method
- Reused the six extreme scenarios/fixtures from `tests/test_pdf_extreme_layout.py` (`findings_25`, `domain_55`, `no_branding`, `zero_score`, `perfect_100`, `empty_findings`) and rendered with `template="compact"`.
- Measured with pymupdf (`page.get_text("dict")` spans/bboxes) for margins, collisions, header/footer bands, folios, and cover-digit overlaps.
- Exercised all three report endpoints with FastAPI `TestClient` (synthetic fixtures, no real network/creds): `/score/api/report`, `/score/api/sample-report`, `/api/cyber2027/pdf-report-preview`.
- Tests: `tests/test_n3_compact.py` (54 tests: 53 passed, 1 xfailed).

## Results

### 1) Page-count claim (6-9 target) — EVERY scenario
Measured compact page counts:
- `findings_25`: 9
- `domain_55`: 8
- `no_branding`: 8
- `zero_score`: 9
- `perfect_100`: 7
- `empty_findings`: 7

**Verdict:** PASS (all within 6-9).

### 2) Blank pages / folios / structure
- No blank pages in any scenario (`<=20 chars` heuristic, same as existing layout tests).
- Sequential folios present on pages 2..N for every scenario. Compact uses `p.N` footer format (`app/fleetscore/pdfreport/engine.py:141-147`), not standard `Page N`.
- Cover score digits not overlapped in any scenario.

**Verdict:** PASS.

### 3) Margin violations (36pt) — measured
- No BODY text spans outside 36pt margins in any scenario.
- Margin-band violations exist (same structural class as standard, already xfailed in `test_pdf_extreme_layout.py`): header text at ~y=8.07-15.9 (top band, e.g. "Cybersecurity Assessment Report"/"CONFIDENTIAL") and footer/confidential/disclaimer at ~y>=770.8 (bottom band). Cover disclaimer also crosses bottom 36pt margin. These are header/footer/disclaimer bands, not content-frame body text.
- Compact frame: bottom=36, top=752 (`app/fleetscore/pdfreport/engine.py:211-219`). Content stays inside frame.

**Verdict:** PASS for body content; margin-band header/footer/disclaimer remains the known structural pattern.

### 4) Text collisions / header-footer collision at small sizes
- Coarse body-span collision check (pairwise overlap area >20pt^2 within content frame) found no collisions for any scenario.
- Header/footer band measurement (domain_55 / findings_25): header spans sit in top margin band (min y ~8.07, max y ~15.87); footer spans sit in bottom margin band (min y ~770.8). No header/footer span intrudes into content frame (frame bottom=36, frame top=752).

**Verdict:** PASS (no measured body collisions; header/footer clear of content frame).

### 5) Zero-score / perfect-score / edge rendering
- `zero_score`: cover shows digit `0` and `Grade F`.
- `perfect_100`: cover shows `100` and `Grade A`.
- `empty_findings`: renders "No findings"; no fabricated `F-01`.
- `domain_55`: 55-char domain rendered in full on cover.

**Verdict:** PASS.

### 6) Template query-param validation (all three endpoints)
- `/score/api/sample-report?template=compact` -> 200 PDF; `template=nope` -> 422 `{"error":"template must be one of: standard, compact"}` (`app/fleetscore/routes.py:441-452`).
- `/score/api/report?token=...&template=compact` -> 200 PDF; `template=bogus` -> 422 (`app/fleetscore/routes.py:357-372`).
- `/api/cyber2027/pdf-report-preview?template=compact` -> 200 PDF; `template=nope` -> 422 (`app/cyber2027_api.py:799-826`).
- Engine `normalize_template` accepts standard/compact/case-insensitive/empty/None (default standard) and rejects unknown (`app/fleetscore/pdfreport/engine.py`).

**Verdict:** PASS.

### 7) Precedence correctness (explicit param vs operator setting vs default)
- `/score/api/report`: explicit param overrides operator setting (PASS). Operator setting used when no explicit param (PASS; `routes.py:367-370`). Defaults to standard when neither set (PASS).
- `/api/cyber2027/pdf-report-preview`: explicit param overrides operator setting (PASS). Operator setting used when no explicit param (PASS; `cyber2027_api.py:815-818`).
- `/score/api/sample-report`: explicit param works (PASS). **DEFECT (xfail):** operator-saved template setting is ignored when no explicit param because route signature defaults `template="standard"` and code normalizes it without consulting `load_branding()`.

**Verdict:** PARTIAL — one precedence defect.

## Defect (xfail, strict)
1. **Sample report ignores operator template default** — `tests/test_n3_compact.py::test_sample_report_honors_operator_setting_when_no_explicit_param` (xfail strict).
   - Evidence: `app/fleetscore/routes.py:442` `async def sample_report(request: Request, template: str = "standard")`; `routes.py:450-452` normalizes/422s without checking operator branding. Contrast `routes.py:367-370` (report endpoint falls back to `load_branding().get("template") or "standard"` only when param absent) and `app/cyber2027_api.py:815-818` (preview uses `request.query_params.get("template") or settings.get("template") or "standard"`).
   - Impact: operator-saved compact default is silently ignored for sample reports; sample-report renders standard unless caller passes explicit query param.

## Validation
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n3_compact.py --no-header -p no:warnings` => `53 passed, 1 xfailed in 23.41s`

## Notes
- Verify-only lane; no product code changed. No PR.
