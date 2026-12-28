# QWEN-010 — P18 mobile template preview component (OC-6)

| field | value |
|---|---|
| Task ID | QWEN-010 |
| Owner | OC-6 |
| Lane | interactive |
| Base commit SHA | `bc1fada604d6511f4d1aacc34af93e0c935eb084` |
| Branch | `qwen/qwen-010-mobile-template-preview` |
| Allowed files | `static/mobile_preview.js` (new), `tests/test_template_mobile_preview.py` (new) |
| Prohibited files | `static/index.html`, `static/styles.css`, `static/app.js` (integration is Devin's — QWEN-004 ownership conflict), everything in `app/` |

## Context

P18 "mobile previews" is unimplemented. You build the STANDALONE component only;
Devin integrates it into the wizard review surface. Full analysis agreed with OC-6's
read-only note of Dec 25.

## Deliverable 1 — `static/mobile_preview.js`

A dependency-free module exporting `renderTemplateMobilePreview(container, input)`:

- `input`: `{subject, body, company_name, missing_fields, unsubscribe_url, width}`
- Renders an escaped plain-text preview frame at `width` ∈ {320, 390, 768};
  frame width = min(width, viewport - padding); at 768 the frame stays phone-width.
- `overflow-wrap: anywhere` on long tokens; frame must never overflow horizontally
  (`scrollWidth <= clientWidth`) with a 72-char company name.
- `missing_fields`: renders an explicit notice `Missing personalization: <names>`
  — never a blank greeting, never raw `{{...}}` in output. Substitute
  `{{company_name}}` with the synthetic company name; fields in missing_fields are
  treated as absent.
- Unsubscribe: inert non-navigable element — use a `<span>` styled as a link with
  `aria-disabled="true"` and visible text "inert preview link"; no `<a>` navigation,
  no fetch, zero `<img>` or remote URLs anywhere in the DOM.
- Width selector: three labeled buttons with `aria-pressed`, keyboard-reachable,
  visible focus, min 30px tap targets; an `aria-live="polite"` status announces the
  selected width.
- All styling INLINE or via a `<style>` element the component itself injects with a
  `qwen010-` class prefix — you may not touch static/styles.css.
- Deterministic: no wall clock, no randomness, no network.
- CSP-safe: no eval, no inline event-handler attributes — use addEventListener.

## Deliverable 2 — `tests/test_template_mobile_preview.py`

Python-side structural tests (the repo has no JS test runner): read
`static/mobile_preview.js` as text and assert the required structural properties:
escaping discipline (no innerHTML with unescaped interpolation — textContent or
escaped output), absence of `<img`/`fetch(`/`XMLHttpRequest`/external URL patterns,
presence of aria-pressed/aria-live/aria-disabled, the width set {320,390,768},
the `qwen010-` prefix. Minimum 8 tests, all must pass.

## Validation

```
python -m pytest -q tests/test_template_mobile_preview.py --no-header -p no:warnings
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings
```

Both must pass in full. Paste real output in the PR.

## Handoff

One draft PR, branch as above, base exact SHA. Include task ID, base+head SHA,
files, validation output, limitations. No merge, no next task.
