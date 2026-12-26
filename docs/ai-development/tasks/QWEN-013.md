# QWEN-013 — P17 audience-builder filter panel component (OC-6)

| field | value |
|---|---|
| Task ID | QWEN-013 |
| Owner | OC-6 |
| Base commit SHA | `35954b991bfeefcedf2827ba7c8d84050562c87d` |
| Branch | `qwen/qwen-013-audience-filter-panel` |
| Allowed files | `static/audience_filter_panel.js` (new), `tests/test_audience_filter_panel.py` (new) |
| Prohibited | static/index.html, static/styles.css, static/app.js, app/** — integration is Devin's |

## Context

P17 tag-driven audience filters: the backend preview endpoint accepts tags_include/tags_exclude.
You build the standalone filter-panel component an operator uses to pick those tags;
Devin integrates it into the campaign audience surface.

## Deliverable 1 — static/audience_filter_panel.js

dependency-free module exporting `renderAudienceFilterPanel(container, input)`:
- input: `{available_tags: [...], selected_include: [...], selected_exclude: [...], on_change: fn}`
- two groups (include/exclude), each tag a toggle button with aria-pressed, keyboard-reachable,
  min 30px targets, visible focus
- a tag selected in include must be disabled in exclude (and vice versa) with aria-disabled —
  mutually exclusive semantics
- on_change called with `{tags_include: "comma,joined", tags_exclude: "comma,joined"}` —
  lowercase, trimmed, deduped
- all styles injected by the component itself, class prefix `qwen013-`
- no network, no images, deterministic, CSP-safe (addEventListener only)

## Deliverable 2 — tests/test_audience_filter_panel.py

structural tests reading the file as text (same pattern as test_template_mobile_preview.py):
escaping discipline, no innerHTML with interpolation, no network/img, aria attributes present,
mutual-exclusion logic present, prefix present. Minimum 8 tests.

## Validation

```
python -m pytest -q tests/test_audience_filter_panel.py --no-header -p no:warnings
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings
```

Handoff: draft PR with validation output. No merge.
