# Round n6 FleetScore Six-Signal Scoring Engine and Snapshot Pipeline Findings

**YOURNAME:** oc-a

## Lane n6-08-scoreprobe �?" FleetScore scoring engine probe (worker slot oc-a)

### Base: current master HEAD. Branch: oc/n6-08-scoreprobe-oc-a.

Probe the six-signal scoring engine and report snapshot pipeline:
  - evidence fabrication paths (validate_rows drops unknown/duplicate/malformed indicator rows)
  - indeterminate-vs-zero honesty (findings severity derived from value == 0 vs >0, not from status alone)
  - score consistency between PDF surface and evaluated score (engine always recomputes authoritatively from rows)
  - malformed evidence rows (validate_rows never crashes on bad input)
  - duplicate findings (validate_rows dedupes by title, keeping first occurrence)
  - projection clamping (projections cumulative_after never exceeds 100, never goes negative)

Synthetic fixtures only. No network, no real DNS queries. Tests execute the real system code end-to-end.

### Findings

1. **Evidence fabrication paths** - `validate_rows` silently drops unknown indicator titles, never fabricates scores. Duplicate titles are deduped keeping the first occurrence. Malformed numeric values (non-numeric, above-max, below-0) are clamped or cause row drop - never crash.

2. **Indeterminate-vs-zero honesty** - Findings severity is determined by the measured value: `value == 0` yields severity ABSENT (e.g. "high" for DMARC, "low" for TLS reporting); `0 < value < maximum` yields severity PARTIAL (e.g. "medium" for DMARC at 10/35). The row status string is carried in the finding evidence but does not override severity assignment based on value - this is an intentional design choice: a signal with zero points contributes nothing regardless of why.

3. **Score consistency between PDF surface and evaluated score** - The PDF engine (`build_report`) always recomputes `score_from_rows(validate_rows(rows))` from the snapshot rows; a stored lying score never leaks into the rendered PDF. The cover page gauge, executive summary text, and projections all carry the same authoritative score.

4. **Malformed evidence rows** - `validate_rows` handles every edge case without raising: non-dict rows dropped, missing fields defaulted, non-numeric values cause row skip via ValueError/TypeError catch, negative values clamped to 0, values above max clamped to max. The function never raises an exception.

5. **Duplicate findings** - `validate_rows` dedupes by title using a `seen` set; only the first occurrence of each title is kept. The `findings_from_rows` function similarly respects the deduped set, never producing duplicate finding IDs.

6. **Projection clamping** - `projections` caps each finding's `gain` at `100.0 - cumulative`, and `cumulative_after` is floored at 0 and capped at 100. Even with `points_recoverable` > 100 or a negative `current_score`, the projected cumulative stays within [0, 100].

### Validation Output (real pytest run)

```
17 passed in 22.71s
```

### Acceptance criteria

- `tests/test_n6_score.py` runs and verifies all six probe areas above (17 tests pass).
- Findings file `docs/coordination/findings/n6-08-oc-a.md` documents all findings above.
- No fixes should be applied - this is a verify/probe lane. Report findings and document that the real system code end-to-end passes (17 tests pass).
- Validation: run `python -m pytest tests/test_n6_score.py -q --no-header -p no:warnings` and paste real output in your PR.