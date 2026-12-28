# Task QWEN-004 — Accessibility sweep of static/index.html

| field | value |
|---|---|
| Task ID | QWEN-004 |
| Branch | `qwen/qwen-004-accessibility-sweep` |
| Base commit SHA | `34ea622e0c956c606abbcfbee4bbe2da66d3d2eb` |
| Files allowed to CREATE | none |
| Files allowed to MODIFY | `static/index.html`, `static/styles.css` ONLY |
| Files prohibited | everything else — in particular `static/app.js` may NOT be modified |

## Implementation instructions

Perform a conservative accessibility sweep of the static HTML shell and stylesheet:

- every `<img>` has a meaningful `alt` (or empty alt if purely decorative)
- every form control (`input`, `select`, `textarea`, `button`) that lacks visible text
  has an `aria-label` or associated `<label>`
- the document has exactly one `<h1>`; heading levels do not skip
- interactive elements have a visible `:focus` style in styles.css — never remove
  outlines without a replacement
- color-contrast-safe focus indicator color against the existing theme
- `lang` attribute present on `<html>` (if missing, add `lang="en"`)
- no behavior changes, no restructuring, no class renames — app.js depends on exact
  class/id names; only ADDITIVE attributes and style rules allowed

## Acceptance criteria

- the page must still render identically — validation is: the pytest suite passes
  unchanged AND you paste a diff summary showing every change is additive
- NO javascript changes, no inline event handler additions

## Validation command

```
python -m pytest -q tests/ --no-header -p no:warnings
```
