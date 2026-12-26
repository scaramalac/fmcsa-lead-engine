# QWEN-023 — dark-mode correctness for qwen010/qwen013 components

owner: OC-6
base_sha: 1a9f1fd1ac234664cb0a2ca011361cae299d5e0a
branch: qwen/qwen-023-component-darkmode
allowed files: static/mobile_preview.js, static/audience_filter_panel.js, tests/test_component_darkmode.py (new)

## Context
The app has a dark mode (static/styles.css dark rules). Both merged components hardcode
light-only colors (#ffffff backgrounds, #111827 text) — in dark mode they render as
blinding white islands or illegible contrast. Browser-evidence: check how the app signals
dark mode (class or media query) and match the established pattern.

## Implement
In each component's injected CSS: add dark-aware variants using the SAME mechanism the
app uses (inspect styles.css for the dark-mode selector — follow it exactly). Frame,
notice, toolbar buttons, tag pills, group cards must keep contrast in both modes.
Structural test tests/test_component_darkmode.py asserting both components carry
dark-mode rules referencing the app's mechanism and no hardcoded white background lacks
a dark counterpart. Do not change light-mode appearance.

## Validation
full suite green. Describe the mechanism evidence (file:line of the dark selector you matched).
