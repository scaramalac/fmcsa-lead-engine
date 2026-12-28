# Task QWEN-005 — Docstrings for app/alerts.py and app/reconcile.py

| field | value |
|---|---|
| Task ID | QWEN-005 |
| Branch | `qwen/qwen-005-docstrings-alerts-reconcile` |
| Base commit SHA | `34ea622e0c956c606abbcfbee4bbe2da66d3d2eb` |
| Files allowed to CREATE | none |
| Files allowed to MODIFY | `app/alerts.py`, `app/reconcile.py` — comments and docstrings ONLY |
| Files prohibited | everything else |

## Implementation instructions

Add accurate module and function docstrings to both files:

- read every function before documenting it — the docstring must describe what the
  code ACTUALLY does, never what the name suggests
- document non-obvious invariants: transaction boundaries, error-handling policy,
  what None/empty means for each parameter
- module docstring at top: purpose, what calls it, what it may never do
- if a function's behavior contradicts its name or looks like a defect, DO NOT fix it —
  document the actual behavior and note the suspicion in the PR description
- zero logic changes: the diff must contain only comment lines, docstrings, and
  whitespace. verify with `git diff -w` showing no executable line changes

## Acceptance criteria

- full pytest suite passes unchanged
- diff verified comment-only (paste the `git diff -w --stat` evidence)

## Validation command

```
python -m pytest -q tests/ --no-header -p no:warnings
```
