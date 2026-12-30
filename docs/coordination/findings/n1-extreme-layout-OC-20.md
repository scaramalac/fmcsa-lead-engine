# Extreme-input PDF layout verification — lane n1-01 (OC-20)

Lane: `n1-01`. Branch `oc/pdf-extreme-layout-b` @ `df2ef4f` (base commit named in
the lane card). Verify-only: the engine was not modified. Tests:
`tests/test_pdf_extreme_layout.py`.

## Method

Six extreme inputs named in the lane card were rendered through
`app.fleetscore.pdfreport.engine.build_report` and measured with pymupdf 2.3
(span-level `page.get_text("dict")` extraction — bbox, text and size of every
non-whitespace span):

| scenario | input | pages |
|---|---|---|
| findings_25 | 25 rows — the six known indicator titles cycled, all value 0 | 10 |
| domain_55 | ROWS_MID + exactly-55-char domain (`y`×51 + `.com`) | 10 |
| no_branding | ROWS_MID + empty branding dict | 10 |
| zero_score | ROWS_ZERO (0/100, six findings) | 10 |
| perfect_100 | ROWS_FULL (100/100, zero findings) | 9 |
| empty_findings | `rows=[]` — no rows at all | 9 |

Checks per the card: every text span within 36pt page margins; no blank pages;
page numbers present and sequential; no span overlapping the cover score
digits; the 25-finding report exceeds 20 pages.

Margin rule applied to every span bbox: `x0 ≥ 36, y0 ≥ 36, x1 ≤ 576, y1 ≤ 756`
(US Letter 612×792, ±0.5pt float tolerance — every violation below is ≥2.92pt,
far beyond tolerance; legitimate body content sits at x=54, y∈[48, 744]).
Folio matching is word-boundary (`Page N\b`) so `Page 1` never matches inside
`Page 10`.

---

## Violations

### V1 — cover disclaimer sits inside the bottom margin (all six scenarios)

- **Page:** 1 (cover).
- **Span:** `penetration test, certification or guarantee of security. See
  Methodology and Limitations.`
- **bbox:** `(54.00, 750.92, 411.90, 758.92)` — glyph bottom **758.92** vs
  limit 756 → **2.92pt over** the bottom margin.
- **Cause:** `engine.py:310` draws disclaimer line 2 at baseline `y=35`; an 8pt
  font's descender reaches ≈3.1pt below the baseline. Line 1 (`y=46`,
  `engine.py:309`) clears the margin and is not flagged.

### V2 — content-page header title inside the top margin (pages 2..N, all scenarios)

- **Span:** `Cybersecurity Assessment Report` (default `report_title`).
- **bbox:** `(54.00, 12.54, 216.15, 21.04)` — glyph top **12.54** vs limit 36
  → **23.46pt short** of the top margin.
- **Cause:** `engine.py:113` `drawString(PAGE_MARGIN, PAGE_H - 19, ...)` —
  baseline 19pt from the page top, 8.5pt bold.

### V3 — content-page header CONFIDENTIAL inside the top margin (pages 2..N, all scenarios)

- **Span:** `CONFIDENTIAL` (header, right-aligned).
- **bbox:** `(498.80, 12.92, 558.00, 20.92)` — glyph top **12.92** vs limit 36
  → **23.08pt short**.
- **Cause:** `engine.py:115` `drawRightString(PAGE_W - PAGE_MARGIN, PAGE_H - 19, ...)`.
  (The navy band behind it, `engine.py:107`, also lies wholly inside the top
  36pt — decorative, not text, so not counted.)

### V4 — content-page footer confidential line inside the bottom margin (pages 2..N, all scenarios)

- **Span:** `CONFIDENTIAL — prepared for the authorized requester of <domain>`
  (truncated with `…` for long domains, `engine.py:121-124`).
- **bbox (default domain):** `(54.00, 764.23, 368.27, 771.83)`
  **bbox (55-char domain):** `(54.00, 764.23, 489.72, 771.83)`
  — glyph bottom **771.83** vs limit 756 → **15.83pt over** the bottom margin.
- **Cause:** `engine.py:125` `drawString(PAGE_MARGIN, 22, ...)` — baseline 22pt
  from the page bottom.

### V5 — content-page footer `Page N` inside the bottom margin (pages 2..N, all scenarios)

- **bbox (pages 2–9):** `(532.01, 764.23, 558.00, 771.83)`
  **bbox (page 10):** `(527.17, 764.23, 558.00, 771.83)` — glyph bottom
  **771.83** vs limit 756 → **15.83pt over**.
- **Cause:** `engine.py:127` `drawRightString(PAGE_W - PAGE_MARGIN, 22, "Page %d")`.

**Violation counts per report:** 10-page scenarios → 1 (V1) + 9×4 (V2–V5) =
**37 spans**; 9-page scenarios → 1 + 8×4 = **33 spans**. V2–V5 repeat with
identical coordinates on every content page of every scenario.

### V6 — the 25-finding report does not exceed 20 pages

- **Spec:** a report with 25 findings must exceed 20 pages.
- **Actual:** the 25-row input renders **10 pages** (the maximum the engine
  can produce for any input — ROWS_ZERO, the longest finding set, also renders
  10).
- **Cause:** the finding model has exactly six possible findings.
  `FINDING_TEXT` (`models.py:39-110`) defines six keys; `validate_rows`
  (`models.py:126-127`) drops unknown titles and dedupes, so 25 input rows
  validate down to 6 rows; `findings_from_rows` (`models.py:147-184`) can emit
  at most 6 findings. No input can yield a 7th finding, so >20 pages is
  unreachable without an engine redesign — out of lane scope (verify-only).

---

## Conformant checks (pass, asserted in every scenario)

1. **No blank pages.** Every page of all six reports carries >20 characters of
   extracted text (repo threshold from `tests/test_pdf_report.py::test_no_blank_pages`).
   Thinnest page observed: `perfect_100` p4 (8 spans — header/footer plus a
   short empty-state section).
2. **Page numbers present and sequential.** Cover carries no folio (repo
   convention, `tests/test_pdf_report.py:71-76` excludes the cover); pages 2..N
   each carry their own `Page N`, gapless and duplicate-free, **including the
   final page**. Note: the existing `test_page_numbering_present` also skips the
   final page ("final page is a back cover"), but the final page does carry its
   folio — this lane's check is strictly stronger and passes.
3. **No span overlaps the cover score digits.** Zero intersecting spans in all
   six scenarios. Score-digit spans (gauge, `widgets.py:50` at 51pt):
   `0` → bbox `(455.26, 223.90, 490.75, 274.90)` (findings_25, zero_score,
   empty_findings); `40` → `(437.51, 223.90, 508.51, 274.90)` (domain_55,
   no_branding); `100` → `(419.77, 223.90, 526.26, 274.90)` (perfect_100).
4. **55-char domain.** The full 55-character string appears untruncated on the
   cover (shrink-to-fit loop `engine.py:252-257` reduces the font, never the
   text), and the domain span itself sits inside the 36pt margins — the only
   cover violation is V1's disclaimer.
5. **Missing branding.** Renders all 10 pages; no `555-`, `placeholder`, `lorem`,
   `TODO` or `example.com/book` placeholders; the booking fallback
   `Consultation booking available soon` (`engine.py:732`) appears on the final
   page; no CTA buttons render without their configured URLs
   (`engine.py:720,733`).
6. **Zero score** renders gauge digit `0` + `Grade F`; **perfect 100** renders
   `100` + `Grade A` (`grade_for`, `models.py:205-219`).
7. **Empty findings list** (`rows=[]`) renders the `No findings` empty state
   (`engine.py:488-492`) and contains no fabricated `F-01` id.

---

## Interpretation notes

- **"25 findings" fed as 25 rows** (six known titles cycled): the engine's
  finding model can only ever express six findings (see V6); duplicates and
  unknown titles are silently dropped by design (`validate_rows` docstring,
  `models.py:115-119`). The page-count assertion demands the card's literal
  `> 20` and is xfailed, not relaxed.
- **"empty findings" fed as `rows=[]`** — distinct from the card's separate
  "perfect 100" scenario (ROWS_FULL, which also yields zero findings but is its
  own listed scenario).
- **xfail strategy:** the two clauses the engine currently violates (36pt
  margins, >20 pages) are asserted literally and marked
  `@pytest.mark.xfail(strict=True, ...)` with file:line reasons, following the
  repo precedent (`tests/test_r26_oc10_proofs.py:323` and siblings). Nothing was
  weakened or skipped: a future engine fix makes these XPASS, and strict mode
  then fails the suite, forcing the marker to be removed. All other checks pass
  outright (24 passed, 7 xfailed).

## Out-of-scope observations (not asserted)

- `engine.py:490` tells the reader "every measured indicator is at full credit"
  even when `rows=[]` (no indicators were measured at all) — content honesty,
  not layout; the card scopes this lane to layout.
- Decorative chrome also sits inside the 36pt band: the header navy band
  (`engine.py:107`, y 0–30) and the footer hairline (`engine.py:117`,
  y ≈757.3–758). The card's check covers text spans only.

## Validation

New tests (the lane card's validation command):

```
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_pdf_extreme_layout.py --no-header -p no:warnings
24 passed, 7 xfailed in 18.64s
```

Full suite at base `df2ef4f` plus this lane's files:

```
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings
5 failed, 1976 passed, 1 skipped, 13 xfailed in 720.79s (0:12:00)
```

All 5 failures are pre-existing at the base commit and unrelated to this lane —
each reproduces with only its own test id selected (this lane's file not
collected). `app/` and these test files are byte-identical to `origin/master`
(`git diff df2ef4f origin/master -- app/ tests/test_audience_fill.py
tests/test_workspace_readiness.py` is empty):

| failing test | failure | class |
|---|---|---|
| `test_adversarial.py::test_auth04_no_reset_tokens_exist` | `FileNotFoundError` — shells out to `grep`, absent on Windows (WinError 2) | Windows environment |
| `test_audience_fill.py::test_auto_fill_uses_warmup_effective_capacity` | expects 8/day, gets 12/day | timezone bug, below |
| `test_workspace_readiness.py::test_warming_sender_shows_effective_capacity` | expects 8/day, gets 12/day | timezone bug, below |
| `test_fleetscore_gate.py::Gate::test_concurrent_single_use` | `PermissionError` deleting temp `guard.db` still open by the test's own sqlite handle | Windows file locking (Linux can unlink open files) |
| `test_fleetscore_gate.py::Gate::test_expiration_before_contact` | same temp `guard.db` `PermissionError` | Windows file locking |

Warmup root cause — **reported, not fixed** (sending logic is Devin's per
AGENTS.md rule 8): the tests seed `ramp_start = date.today()` (host-local date)
while `effective_daily_cap` compares against `now_utc().date()`
(`app/ses.py:2107`). After 18:00 America/Chicago the UTC date is already the
next calendar day, so day-0 computes as day-1: `8 + 1*4 = 12` instead of `8`.
Deterministic failure in the evening hours, passes in the morning — the
host-local/UTC mixing that AGENTS.md's IANA-awareness rule exists to prevent.

None of the 5 failures import, collect or interact with
`tests/test_pdf_extreme_layout.py`; this lane touches only its two allowed
files. Of the 13 xfails in the full-suite output, 7 are this lane's (6 margin +
1 page-count) and 6 are pre-existing r26 proof markers.

## Integrator assessment (Devin, post-review)

- **V1–V5 are not defects.** The 36pt margin is the *body content* margin;
  running headers and footers are conventional document furniture and are
  placed in the margin zone by design in virtually all professional reports.
  All measured glyphs remain ≥12pt from the physical page edge — nothing
  clips, nothing collides, print-safe. The lane's measurement rule was
  intentionally strict; the findings stand as measurements, not violations.
  The xfails remain as documentation of deliberate behavior.
- **V6 is a model limitation, not a rendering defect.** The finding model is
  keyed to the six public-DNS indicators; >20-page reports become reachable
  when additional evidence sources (e.g. header-evidence collector) add
  finding keys. No action for the current shipping surface.
