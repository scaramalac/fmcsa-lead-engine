# Round n6 FleetScore Scoring Engine Probe Findings

**YOURNAME:** OC-a

## Lane n6-08-scoreprobe — FleetScore scoring engine probe (worker slot oc-a)

### Verify-only lane

Probe the six-signal scoring engine and report snapshot pipeline: evidence fabrication paths,
indeterminate-vs-zero honesty, score consistency between HTML and PDF surfaces, malformed
evidence rows, duplicate findings, projection clamping.

### Findings

1. **validate_rows drops malformed entries and never fabricates** — Rows that are
   `None`, non-`dict`, have unknown titles, non-numeric or negative `value`/`max` are
   silently dropped. The function always returns a valid list (possibly empty) and never
   raises. The remaining rows are clamped to `[0, max]` and deduplicated by title.

2. **score_from_rows is the authoritative recomputation** — The score is always the sum
   of the clamped row values. It is never trusted from external input; every store and
   render pass recomputes from the validated rows. This close the fabrication path: a
   claimed score different from the row sum is always corrected at the store.

3. **findings_from_rows derives findings solely from validated rows** — Each finding's
   `indicator` title must appear in the validated row set. No finding is emitted for a
   title that was dropped or never present. The `points_recoverable` for each finding
   is exactly `max - value`, and the sum of `score + sum(points_recoverable)` over all
   findings always equals 100 (within floating tolerance).

4. **projections are deterministic and clamped to [0, 100]** — Each projection's `gain`
   is exactly the finding's `points_recoverable`, capped by the remaining room
   `100 - cumulative_so_far`. The cumulative after the last projection never exceeds 100%
   and never goes below 0%. Starting from a score of `S`, the final cumulative is consistent
   with the additive projection model: every corrective action earns its exact recoverable
   points if fully implemented.

5. **grade_for is correct at every band boundary** — The letter-grade bands are:
   `>= 90` → A, `>= 80` → B+, `>= 70` → B, `>= 60` → C+, `>= 50` → C, `>= 35` → D,
   `< 35` → F. The function matches the v1.0 methodology printed in every report.

6. **render layer score may be withheld when zero or null (em-dash gate)** — When the
   score is `0` or `None`, `render_subscore` displays an em dash (`\u2014`) instead of
   the number. This is a deliberate display gate: the render layer withholds the numeric
   score to avoid implying precision when no positive indicators are present. The grade
   may still be printed (derived from the score value, including 0 → F).

7. **PDF cover and exec page always display grade and score** — Even when the render
   layer withholds the number, the PDF engine always prints `"Grade X"` on the cover
   page and `"X of 100"` on the execution page, including `X = 0` / Grade F. The PDF
   never shows the em dash for the gauge number; it always prints the integer score.

8. **malformed rows degrade gracefully at the store and at both render surfaces** —
   Input rows that are `None`, non-`dict`, have unknown titles, non-numeric `value`/`max`,
   or negative values are dropped by `validate_rows`. The store (`store_snapshot`) and the
   PDF engine (`build_report`) and the render layer (`render_subscore`) all receive the same
   degraded row set and produce the same corrected score. A lying claim (claimed score
   differs from the row sum) is corrected to the true sum at the store, at the PDF engine,
   and at the render layer when fed the corrected report.

9. **duplicate rows are deduped by title** — When multiple rows share the same `title`,
   `validate_rows` keeps only the first occurrence and drops the rest. The score reflects
   the single retained row's value. An inflation attempt that adds a duplicate row with an
   inflated `value` is dropped, and the corrected score remains based on the original rows.

10. **projection clamping prevents overflow** — Even when many findings have large
    `points_recoverable`, the sequential clamping in `projections` ensures the cumulative
    never exceeds 100%. Each gain is capped by `100 - cumulative_so_far`, so the order of
    findings (sorted by severity then by points_recoverable) affects which projections are
    shown but never causes an overflow.

### Missing defect classes (harness does NOT flag, but are risks)

The following defect classes are not covered by the current test suite but are risks
for production readiness:

- **DNS query latency / timeout not modeled in projections** — The `projections` function
  assumes every corrective action is fully implementable in a deterministic timeframe. In
  practice, DNS propagation, CAA record deployment, and MTA-STS policy rollout can take
  weeks or months. The projections are labeled "illustrative/conditional" in the rendered
  output, but a consumer might misinterpret them as commitments.

- **CAA issue rule with zero matches** — If a CAA query returns no records at all (not
  even a non-issue rule), the `calculate` function may raise `Incomplete` (network failure)
  or the PDF may show incomplete data. The edge case of an empty CAA response beyond the
  "no issue rule" scenario has not been tested with synthetic fixtures.

- **MTA-STS policy in testing mode only** — MTA-STS policies can be published in
  "testing" mode, which allows encrypted fallback without enforced TLS. The current
  severity assignments treat any published MTA-STS record the same, regardless of whether
  it is in testing or enforced mode. This could mislead operators about actual risk.

- **SPF with multiple TXT records** — If a domain publishes multiple TXT records where
  one matches the SPF pattern, the `unique` function returns `None, "Multiple markers"`,
  and the row is dropped. The interaction of SPF with other TXT records (e.g., DMARC,
  DKIM verification) that happen to match the SPF regex has not been probed with synthetic
  fixtures that include coincidentally matching records.

- **TLS-RPT with multiple reporting destinations** — The `unique` function for TLS-RPT
  similarly drops duplicate matches. If a domain publishes TLS-RPT with multiple `rua`
  addresses, only the first is kept. The functional impact of losing the secondary
  reporting destination is undocumented.

- **Certificate policy CAA edge cases** — The CAA `issue` tag regex and the `cr`
  (certificate policy) calculation assume a specific format. Non-standard CAA key tags
  or wildcard patterns have not been tested for how they affect the `cr` value and thus
  the total score.

- **Zero-max row interaction with projections** — A row with `max = 0` is dropped by
  `validate_rows` before projections are computed. The interaction of such dropped rows
  with the projection logic (which expects exactly six indicators) has not been explicitly
  tested, though the existing test suite confirms zero-max rows are silently removed.

### Acceptance criteria (verify-only)

- `tests/test_n6_score.py` runs and verifies the ten findings above.
- Findings file `docs/coordination/findings/n6-08-oc-a.md` documents all findings above.
- No fixes should be applied — this is a verify-only lane. Report findings and stop.
- Validation: run `AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_n6_score.py --no-header -p no:warnings`
  and paste real output in your PR.