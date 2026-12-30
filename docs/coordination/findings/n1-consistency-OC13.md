# n1 lane: HTML/PDF score consistency proof (OC-13)

Lane: `n1-13` (verify-only). Branch `oc/scoreconsist` @ `df2ef4f`
(`origin/master` tip at fetch time). Deliverables: `tests/test_score_consistency.py`
(14 tests, all passing) + this file. Nothing else modified. No PR, no merge.

## What is proven (tests/test_score_consistency.py — 14 tests)

Cross-surface equality (render layer = `app/cyber2027_scoring_preview.py`,
PDF engine = `app/fleetscore/pdfreport`):

1. `test_render_layer_and_pdf_show_identical_score_and_grade` (zero/mid/full) —
   same rows in → render layer displays `str(score)`; PDF cover prints
   `grade_for(render_score)`, exec prose prints `"{score} of 100"` and
   `(grade X)`; the grade on both surfaces derives from the identical number.
2. `test_render_layer_and_pdf_show_identical_row_points` — per-row points from
   `render_rows` equal exactly the `value / max` strings the PDF scorecard prints.
3. `test_grade_always_matches_corrected_score_on_both_surfaces` (34/F, 35/D,
   89/B+, 90/A) — at every band boundary the printed grade is
   `grade_for(corrected_score)` and equals `grade_for(render_layer_score)`.

Correction identity (inconsistent snapshots corrected identically):

4. `test_lying_score_corrected_identically_at_store_and_both_surfaces` — claim 95,
   rows sum 40: `store_snapshot` stores 40, `build_report` prints 40/grade D
   (never 95/Grade A), render layer fed the corrected report shows 40. All three
   carry the same corrected value.
5. `test_duplicate_rows_corrected_identically_at_store_and_both_surfaces` — a
   duplicate DMARC row claiming +35 is deduped to the same 40 at store and engine;
   the lie never renders (`"75 of 100"` absent; projections legitimately contain
   `75 / 100` as a cumulative value, so the score phrasing is what is checked).
6. `test_zero_max_rows_corrected_identically_both_row_orders` — a `max=0` row is
   dropped by the same correction at store and engine, in **both** row orders;
   the two surfaces never disagree with each other (order-sensitivity of the
   corrected value itself is finding F4 below).
7. `test_malformed_rows_corrected_identically_at_store_and_engine` — non-dict
   rows, unknown titles, `"ten"`, negative values: store and engine degrade to
   the same honest row set and score 0.

Edge-case probes (lane-named: fractional, duplicate, zero-max):

8. `test_fractional_rows_probe_store_and_pdf` — store keeps the exact float
   (40.5); PDF renders deterministically (int display, grade from the exact
   float); render layer withholds a non-int score as an em dash (current
   behavior, characterized — divergence in F2/F3).
9. `test_zero_max_rows_corrected_identically_both_row_orders` (see 6).
10. `test_duplicate_rows_corrected_identically_...` (see 5).
11. `test_render_layer_score_always_equals_sum_of_its_own_rows` — across
    `demonstration()` and `score_headers` fixtures: a numeric display implies
    `score == sum(row points)`; a null score implies an em dash, never a number.
    The render layer never displays a score that disagrees with its own rows.

## Validation (exact commands and results)

New tests:

```
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_score_consistency.py --no-header -p no:warnings
14 passed in 54.03s
```

Full suite (required by the lane):

```
AWS_EC2_METADATA_DISABLED=true PATH="/c/Program Files/Git/usr/bin:$PATH" TZ=UTC \
  python -m pytest -q tests/ --no-header -p no:warnings
2 failed, 1969 passed, 1 skipped, 6 xfailed in 695.38s
```

The two failures are **pre-existing and out of this lane's allowed scope** —
reproduced by running `pytest tests/test_fleetscore_gate.py` alone, where this
lane's test file is not even collected:

- `Gate::test_concurrent_single_use`, `Gate::test_expiration_before_contact` —
  `PermissionError: guard.db is being used by another process` during
  `TemporaryDirectory.cleanup` in `asyncSetUp`'s `addCleanup`. Root cause: both
  tests open `with sqlite3.connect(...)` whose context manager commits but does
  **not close**; the connection is left to GC, and on Windows an open file cannot
  be unlinked, so temp-dir teardown errors. On Linux CI the same code passes
  (unlink of open files is legal). Fixing requires editing
  `tests/test_fleetscore_gate.py` — outside this lane's allowed files →
  documented as the hard blocker for a fully green suite on this Windows host.

Two further environment adjustments were needed to get the rest of the suite
green (environment only, no file changes):

- `PATH` += `C:\Program Files\Git\usr\bin` — `tests/test_adversarial.py::
  test_auth04_no_reset_tokens_exist` shells out to `grep`, absent on stock
  Windows.
- `TZ=UTC` — `test_auto_fill_uses_warmup_effective_capacity` and
  `test_warming_sender_shows_effective_capacity` seed `ramp_start=date.today()`
  (host-local) while `app/ses.py:2107` computes the ramp day from
  `now_utc().date()`. On this Pacific host at 21:17, UTC had already rolled to
  the next day → day-1 (12/day) instead of day-0 (8/day). With `TZ=UTC`,
  `date.today()` matches the UTC date and both tests pass. These tests fail on
  any host whose local date differs from the UTC date (i.e. every US evening) —
  a latent test bug, out of scope here.

## Findings (report-only — nothing fixed)

### F1 (high) — The render layer has no self-correction; three surfaces, three
reactions to the same inconsistent input

- **What:** `render_subscore` displays `report.get("score")` verbatim
  (`app/cyber2027_scoring_preview.py:57-67`) — no recompute, no validation.
  The PDF engine recomputes at render (`engine.py:135-139`), the store recomputes
  at write (`snapshots.py:57-59`), and the browser **rejects** the payload
  (`app/fleetscore/static/score.js:22` throws unless
  `sum(rows) === score && Number.isInteger(value)` for every row).
- **Evidence:** given rows summing to 40 with `"score": 95`, the three surfaces
  would show: PDF → 40 (corrected), browser → refuses to render, render layer →
  **95** (as-is). Proven for the store/PDF pair in
  `test_lying_score_corrected_identically_...`; the render layer's as-is
  behavior is code-evident (`score = report.get("score")`).
- **Why it matters today:** consistency holds only because every upstream
  producer computes `score` as a sum at source (`policy.py:155`,
  `fleet_scoring._report` line 169). Nothing at the render-layer boundary
  enforces that invariant — a future caller that assembles a report dict by hand
  re-introduces divergence the browser would have caught.
- **Suggested change (not implemented):** recompute
  `score = sum(points)` inside `render_subscore` (mirroring
  `score_from_rows`), or assert `score == sum(rows)` and fail loud.

### F2 (high) — The authoritative correction produces floats the render layer
refuses to display

- **What:** `validate_rows` float-casts every value (`models.py:130-137`), so
  `score_from_rows` returns `40.0` — the exact value stored in SQLite (REAL) and
  consumed by the engine. The render layer's gate is
  `isinstance(score, int)` (`cyber2027_scoring_preview.py:59`): a whole-number
  float `40.0` is rendered as an **em dash** with the reason
  `"coverage 100/100 — indicators needing review withhold the subscore"` — a
  false statement (nothing needs review; the score is just a float).
- **Evidence:** characterized in `test_lying_score_corrected_identically_...`:
  `_render(valid, stored)["score"] is None` where `stored == 40.0`. The PDF
  displays the same `40.0` as "40 of 100" / grade D without issue.
- **Why it matters:** the same corrected value is displayed by one surface and
  withheld by the other purely on type, and the withheld reason misdescribes
  the cause. Latent today (pipeline scores are ints) but any future consumer
  that pipes `load_snapshot()` output into `render_subscore` hits it immediately.
- **Suggested change:** accept `float` when `value.is_integer()`, or normalize
  to `int` at the store boundary; fix the reason string to not claim review.

### F3 (medium) — Fractional scores: three display policies, one grade rule

- **What:** for a fractional corrected score (store keeps floats by design):
  - exec hero: `int(round(score))` (`engine.py:351`) — for 40.6 prints **41**;
  - exec prose: `int(score)` (`engine.py:379`) — for 40.6 prints **40**, on the
    same page;
  - scorecard cells: `"%d" % value` (`engine.py:398`) — truncates per row;
  - gauge: `int(round(score))` (`widgets.py:49`);
  - grade: `grade_for(exact float)` (`models.py:205`) — e.g. score 89.6 →
    printed hero "90" alongside grade **B+** (A starts at 90);
  - render layer: em dash (F2).
- **Evidence:** code lines above; `test_fractional_rows_probe_store_and_pdf`
  pins the integer-display path (40.5 → hero/prose "40", grade D from the exact
  float) and the render-layer em dash. The 40.6 hero/prose mismatch follows
  directly from `int(round())` vs `int()` and is not asserted (report-only).
- **Why it matters:** `store_snapshot` accepts arbitrary rows (`score REAL`),
  so fractional input is reachable even though `policy.calculate` currently
  emits ints. A reader could see "90" and "B+" on the same page.
- **Suggested change:** pick one rounding policy (round-half-up) for hero,
  prose, scorecard and gauge, and derive the grade band from the displayed
  number; or integerize rows at `validate_rows`.

### F4 (medium) — Zero-max row poisons dedupe: corrected score is row-order
dependent

- **What:** `validate_rows` does `seen.add(title)` **before** the
  `maximum <= 0` check (`models.py:126-134`). A `max=0` row for indicator X is
  then dropped for being zero-max, but X is already marked seen — so a later
  valid X row is dropped as a "duplicate".
- **Evidence:** `test_zero_max_rows_corrected_identically_both_row_orders` —
  identical row *sets*: valid-row-first → **40**, zero-max-first → **20** (SPF
  silently lost). Store and engine agree with each other in both orders (same
  function), but the corrected value itself depends on ordering, not content.
- **Why it matters:** "corrected identically" holds across surfaces, yet the
  correction is not a pure function of the row set — a serialization that
  reorders rows changes the customer's score by 20 points with no visible cause.
- **Suggested change:** move `seen.add(title)` to after the `maximum <= 0`
  (and parse-success) checks, so only rows that actually survive mark the title.

### F5 (low) — Row lists pass through unvalidated on the render side

- **What:** `render_rows` (`cyber2027_scoring_preview.py:36-51`) performs no
  dedupe, no unknown-title filter, no zero-max drop, no clamp — it mirrors the
  input list. The PDF's validated set can therefore differ (6 rows vs 7, or
  dropped/kept indicator rows) while scores still agree when the report handed
  in is already corrected.
- **Evidence:** duplicate/zero-max tests prove score equality; row-count
  equality is not asserted because it does not hold for raw input. The browser
  rejects such payloads outright (`score.js:22`), i.e. three strictness levels:
  reject (browser) / correct (PDF+store) / pass-through (render layer).
- **Suggested change:** run `validate_rows`-equivalent normalization inside
  `render_rows`, or document the pass-through contract explicitly.

### F6 (low, cosmetic) — "Recoverable points" card prints a float

- **What:** exec card renders `str(sum(points_recoverable))` → `"60.0"`
  (`engine.py:383`), the only non-integer number on the page (observed in
  extracted text: `RECOVERABLE POINTS / 60.0`).
- **Suggested change:** `int(...)` — recoverable points are integers by
  construction on integer inputs.

## Summary

- 14/14 new tests pass; the consistency guarantees the lane asks for (same-input
  score/grade equality, identical correction at store and both render surfaces)
  hold and are now pinned for regression.
- Divergences found while probing are latent (upstream currently emits ints and
  consistent sums) and are reported, not fixed, per the lane: F1/F2 are the
  direct "cannot diverge" gaps at the render-layer boundary; F3/F4 are edge-case
  correctness hazards; F5/F6 are contract/cosmetic.
- Hard blocker for a fully green suite on this Windows host: 2 pre-existing
  `tests/test_fleetscore_gate.py` temp-dir cleanup failures (Windows file-lock
  semantics + unclosed test connections), outside this lane's allowed files.
  Everything else — 1969 tests — passes with environment-only adjustments
  (`grep` on PATH, `TZ=UTC`).
