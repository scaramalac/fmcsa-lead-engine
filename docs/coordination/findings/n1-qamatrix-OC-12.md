# n1 QA matrix coverage findings (OC-12)

## Scope / branch
- Lane card: `git show origin/master:docs/coordination/lanes/n1-12.md`
- Executed on branch `oc/qamatrix` from `df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d` (per lane card).
- Files changed (test-only): `tests/test_pdf_qamatrix.py`, `docs/coordination/findings/n1-qamatrix-OC-12.md`.

## Inventory (existing automated coverage in tests/)
- `tests/test_pdf_report.py`:
  - valid/paginated PDF + no blank pages + US Letter + page numbering: `test_pdf_valid_and_paginated`, `test_no_blank_pages`, `test_page_numbering_present` (covers full/mid/zero row sets).
  - perfect/full score (100) and zero score: `test_zero_and_hundred_are_legitimate`, `ROWS_FULL`/`ROWS_ZERO` fixtures.
  - multiple findings: zero/partial rows produce findings; `test_no_duplicate_findings` asserts 6 findings present, no duplicate headers.
  - long domain name: `test_long_domain_sanitized_and_rendered`.
  - missing optional branding / no placeholders: `test_missing_branding_never_breaks_and_no_placeholders`.
  - score consistency / honesty: `test_exact_score_consistency_across_outputs`, `test_no_fabricated_findings`, `test_unassessed_categories_never_scored`, `test_inconsistent_snapshot_score_never_renders`, `test_malformed_rows_degrade_not_crash`.
  - links/TOC/methodology disclaimer: `test_clickable_links_present_when_configured`, `test_cover_toc_clickable_internal_links`, `test_methodology_disclaimer_present`.
- `tests/test_pdf_report_api.py`: endpoint auth/expiry/flag/rate-limit/snapshot binding/filename sanitization (not QA-matrix scenario generation, but PDF surface coverage).
- `tests/test_pdf_settings_api.py`: settings surface (not QA-matrix scenarios).

## QA matrix scenarios (12) status
1. Excellent score: **MISSING -> added** (`test_excellent_score_report_valid_and_consistent`, score 95 / Grade A).
2. Good score: **MISSING -> added** (`test_good_score_report_valid_and_consistent`, score 75 / Grade B).
3. Average score: **MISSING -> added** (`test_average_score_report_valid_and_consistent`, score 55 / Grade C).
4. Poor score: **MISSING -> added** (`test_poor_score_report_valid_and_consistent`, score 20 / Grade F).
5. Zero score: **already covered** (`test_zero_and_hundred_are_legitimate`, ROWS_ZERO cases).
6. Perfect score: **already covered** (`test_zero_and_hundred_are_legitimate`, ROWS_FULL cases).
7. Incomplete assessment: **MISSING -> added** (`test_incomplete_assessment_subset_rows_not_shown_as_comprehensive`).
   - Constructed via public `build_report` snapshot interface with subset rows only (2 indicators). Asserts score recomputed from supplied rows only (30/100), report valid, methodology/limitations present, unassessed categories remain "not assessed", and no "comprehensive assessment"/"fully assessed" claim.
8. Unavailable category evidence: **MISSING -> added** (`test_unavailable_category_evidence_reported_honestly`).
   - Constructed via public snapshot rows with unavailable/not-confirmed/not-observed statuses and 0 values. Asserts "unavailable" surfaced, 0/Grade F shown, unassessed categories explicitly not assessed, no comprehensive-audit/assessment claim.
9. Multiple findings: **already covered** (`test_no_duplicate_findings` + zero/mid fixtures).
10. Long domain names: **already covered** (`test_long_domain_sanitized_and_rendered`).
11. Missing optional branding: **already covered** (`test_missing_branding_never_breaks_and_no_placeholders`).
12. Reports exceeding 20 pages: **cannot be constructed through public interfaces (documented, no test faked)**.

## Scenario 12 blocker (public-interface constraint)
- Attempted via public `build_report(snapshot, branding)` with synthetic stress inputs: very long domain + maximal branding fields + very large disclaimer text. Result: 13 pages (still < 20).
- The report structure is fixed by the engine (cover/summary/scorecard/findings/context/roadmap/projection/methodology/consultation) and measured rows are constrained to the 6 known indicators (`validate_rows` drops unknown/duplicate/malformed rows). There is no public input that adds pages beyond these sections without hacking internals/layout constants or bypassing row validation.
- Per lane instructions, no internals were hacked and no dishonest >20-page test was added.

## Validation
- Targeted: `python -m pytest tests/test_pdf_qamatrix.py -q` -> `6 passed, 6 warnings in 44.77s`.
- Commanded full suite: `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings -x` (Windows/py launcher equivalent) -> failed early with environment blocker unrelated to this change:
  - `FAILED tests/test_adversarial.py::test_auth04_no_reset_tokens_exist - FileNotFoundError: [WinError 2] The system cannot find the file specified` (test invokes `sqlite3` CLI; `where.exe sqlite3` not found on host). 96 passed before failure.
- No application code modified.
