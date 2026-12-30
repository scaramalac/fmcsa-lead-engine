# PDF content-honesty red-team (round pdf-2) — OC-7 (qwen)

Branch: `qwen/pdf-redteam-content` (based on `origin/devin/pdf-report-engine`, reviewed at `9a6a64d`).
Target: `app/fleetscore/pdfreport/snapshots.py`, `app/fleetscore/pdfreport/engine.py` (+models/widgets/theme), and `/score/api/report` + `/score/api/sample-report` in `app/fleetscore/routes.py`.
Method: source review + adversarial synthetic execution in local Python (no production, no real credentials, no existing tests weakened).

## Confirmed / refuted

### 1) Score disagreement (cover vs exec summary vs scorecard vs projections) — CONFIRMED DEFECT
**Severity: HIGH (content-honesty).**
- `engine.build_report` renders snapshot `score` verbatim for cover gauge/grade, executive summary ("scoring N of 100 (grade G)"), and "current measured score" bar (`engine.py` ~145-157, 376-398, 670-705). It renders indicator rows verbatim in the scorecard (`_scorecard` iterates `rows` as-is). Findings/projections are derived only from `rows` (`models.findings_from_rows`).
- Because `score` and `rows` are never cross-validated, an inconsistent snapshot lies: score/grade claim "95/A" while scorecard shows every indicator 0 and projections show +100 recoverable to 100. Confirmed by building a PDF (pypdf extracted text): contained "95 of 100 (grade A)", "Grade A", "Recoverable points 100" AND "DMARC Not observed 0 / 35" / "SPF Not observed 0 / 25" and projection rows to 100/100.
- `snapshots.store_snapshot()` stores whatever `(domain, rows, score, receipt)` it is given with no consistency check; `/score/api/check` passes `report.get("all",[])` and `report.get("score",0)` but nothing binds them.
- **Repro (synthetic):** `build_report({"domain":"example.com","score":95,"rows":[all six value=0/max correct],"receipt":"r","generated_at":"2026-01-01T00:00:00+00:00"},{})` -> PDF asserts grade A + 95 while showing 0/35 etc. and 100 recoverable.
- **Suggested fix:** on store AND on render, recompute score from rows (`sum of value clamped to [0,max]` over the known indicators) and refuse / fall back to the recomputed value when it disagrees with `score`; also reject unknown/missing indicator sets.

### 2) Fabricated / hidden findings — PARTIAL
- Findings are generated only for known indicator titles present in `FINDING_TEXT` (`models.findings_from_rows`), so unknown-row titles do not fabricate narrative findings. Good.
- **BUT duplicate indicator rows fabricate extra findings/points (HIGH).** Two `DMARC` rows with value 0 produce two findings and `recoverable_sum 70` (proj reaches 70 from 0); duplicates can inflate "recoverable points" and roadmap/projection beyond the real 35-point maximum. Confirmed: `dup count 2 sum 70`.
- A row with `value > max` is (correctly) treated as no finding, but a row with negative `value` yields `points_recoverable = max - (-5) = 40` (>max) and an inflated projection. Confirmed.
- Hidden findings: full-credit rows yield no finding (by design). Missing rows simply produce no finding (they also vanish from scorecard) — a snapshot omitting a bad indicator would hide it while still showing a caller-supplied high score (ties to #1).

### 3) Malformed snapshot rows — CONFIRMED CRASH / UNHANDLED (MEDIUM/HIGH for availability+hygiene)
- `rows` containing `None` / non-dict entries -> `AttributeError: 'NoneType' object has no attribute 'get'` in `findings_from_rows` (crashes report generation). Confirmed.
- Row with missing `value`/`max` (defaults 0) is tolerated; but `max` of wrong type (`"ten"`) or `value` wrong type compared triggers `TypeError` (`'<=' not supported between instances of 'str' and 'int'`). Confirmed.
- `score="not-a-number"` -> `ValueError: could not convert string to float` during render (500). Confirmed. Missing `domain` -> `KeyError`. Missing `score` defaults to 0 (then disagrees with rows = issue #1).
- `generated_at` unparseable/garbage is not validated (render slices `generated[:19]` in places / passes through) — ugly but not a crash in the tested path; still unvalidated.
- Negative `max` (-5) makes the row skipped for findings (`maximum <= 0` branch) but also means `hbar` receives odd data; hbar guards `maximum <= 0` -> frac 0 (safe). Negative `score` (-50) renders and projections go negative (-15) — no floor. Confirmed.
- These crash the `/score/api/report` path into the generic 500 (`report generation failed - please retry`) and increment `report_failures`; no data leak, but a malformed/stale snapshot becomes an unrecoverable 500 instead of a controlled 4xx.

### 4) Unicode / RTL / control chars in domain — PARTIAL (MEDIUM)
- Domain/branding/status strings are HTML-escaped via `esc()` before Paragraph flowables (`engine.esc` escapes &,<,>). Control chars / RTL override (`\u202e`, `\x00`) did not crash generation; PDF built (68k) with such inputs. `esc()` does NOT strip control chars or bidi overrides, so rendered text can be visually spoofed/reordered (RTL override) — integrity/cosmetic risk in a "professional report".
- Long domain (200 chars) rendered without crash (no truncation); could overflow layout (visual). No path to code execution.

### 5) Unassessed categories NEVER carry numeric grades — CONFIRMED SAFE
- `_scorecard` hardcodes the four non-measured categories ("Web Security, Brand Protection, Infrastructure, Compliance Signals") as `Paragraph("not assessed by this report"... )` and `Paragraph("—", ...)` with no numeric value; only Domain & DNS / Email Security get computed `pct`/points from the two measured key sets (`engine.py` ~473-509). No input row can turn those four into numeric grades. Confirmed by inspection.

### 6) Projection math cumulative / never exceeds 100 — PARTIAL DEFECT (MEDIUM)
- `projections()` caps each `cumulative_after` with `min(100, cumulative + gain)` but **does not cap/floor the running `cumulative` or the input `score`, and does not cap `gain` to the indicator's real max or to remaining headroom**. Also it accumulates `cumulative += gain` (uncapped) even though it reports the capped value — so a lying-high score (95) + 100 recoverable yields displayed "100/100" for every row but internal sum 195 (confusing/inconsistent) and, more directly, a negative starting score yields negative projected totals (-15). Confirmed.
- Duplicate rows (issue #2) make cumulative exceed real-world 100 (70 from two fake DMARC rows alone) — displayed as 70 but based on fabricated points.
- With valid, consistent snapshots (score == sum of row values, one row per known indicator, values within [0,max]) the math is exact and <=100. The defect manifests on malformed/inconsistent snapshots, which the system does not prevent.

### Endpoint/auth surface (routes.py) — observations
- `/score/api/report` is correctly gated by feature flag + unguessable token (`load_snapshot` = sha256 lookup + expiry) + per-token/global sliding-window rate limits + in-memory generation (no disk write) + `Cache-Control: no-store, private` + `noindex`. No client-supplied scores accepted. Auth model is sound for its design.
- `/score/api/sample-report` serves only fixed synthetic SAMPLE_ROWS, marks title "SAMPLE - ...", GET/HEAD only, no-store/noindex. Safe.
- `load_branding()` validates URL-ish fields (https, no @, length cap) and drops bad ones — good; but it does not validate/sanitize `advisor_name/title/disclaimer` for control chars/RTL (rendered into PDF). Low.
- `store_snapshot` accepts any rows/score with no schema validation (root cause enabling #1/#2/#3).

## Not reproduced / safe
- No code path lets a client supply score/rows to the report endpoints (token resolves server-stored snapshot only). 
- `esc()` neutralizes HTML/markup injection in Paragraphs. No JS execution surface.
- Radar/gauge/hbar handle zero/negative-guarded maxima without crash in tested cases.

## Suggested fixes (minimal, concrete)
1. Validate snapshot at store + render: require exactly the 6 known indicators once each; coerce numeric value/max; clamp value to [0,max]; recompute `score = sum(values)` and reject/mismatch-correct if stored score differs; reject non-dict rows.
2. In `projections()`, clamp `current_score` to [0,100], clamp `gain` to [0, remaining], advance cumulative by the clamped gain (not raw), and floor at 0.
3. In `findings_from_rows()`, ignore non-dict/unknown rows, dedupe by indicator, clamp points_recoverable to [0,max-value].
4. Sanitize control chars/RTL overrides for rendered strings (domain/branding/status) or restrict domain to the validated hostname form; truncate long fields for layout.
5. Return a controlled 4xx for invalid snapshot/token-shape rather than 500 from render crashes (defense in depth).
