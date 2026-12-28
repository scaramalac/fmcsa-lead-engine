# QWEN-015 — templates editor responsive collapse at mobile widths

owner: OC-6
base_sha: fdf5769985a8826238f8114014acc08d4cc15df8
branch: qwen/qwen-015-editor-responsive
allowed files: static/styles.css ONLY

## Context
Browser verification found the templates editor grid does not collapse at phone widths:
at 390px viewport the templates view overflows horizontally (inner content ~911px wide in
a ~183px container) — the editor columns stay side-by-side and cramp/clip. Desktop layout
must be visually unchanged.

## Implement
In static/styles.css ONLY: below the existing mobile breakpoint (match the established
pattern around the 768px rules), collapse the template editor's multi-column grid to a
single column: list above, editor below; ensure no horizontal overflow at 390px and 320px
(document.documentElement.scrollWidth <= viewport). Preserve tap targets >=30px and the
existing bottom tab bar clearance. Do not restructure unrelated rules; minimal additive
changes inside media queries preferred.

## Validation
python3 -m pytest -q tests/ -k css --no-header -p no:warnings (if no css tests exist, run full suite)
Plus self-check: compute at 390px that no editor rule still forces multi-column. Describe
in the PR exactly which rules changed and why desktop is unaffected (media query boundaries).
