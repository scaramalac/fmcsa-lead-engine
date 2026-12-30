# FleetScore PDF engine — visual design critique (OC-13)

Lane: `pdf-ux-4`. Branch `qwen/pdf-ux-review` @ `9a6a64d` (tip of
`origin/devin/pdf-report-engine`, post gauge-redesign `77d4542`).

## Method

Seven sample reports generated through `build_report(snapshot, branding)` with the
fixture shapes from `tests/test_pdf_report.py` (`ROWS_ZERO`/`ROWS_MID`/`ROWS_FULL`):

| sample | shape | pages |
|---|---|---|
| zero | 0/100, 10 findings | 10 |
| low | 40/100 | 10 |
| medium | 40/100 | 10 |
| high | ~85/100 | 9 |
| perfect | 100/100, no findings | 9 |
| medium-longdomain | medium + 66-char domain | 10 |
| medium-branded | medium + branding dict | 10 |

All pages rendered at 144 dpi with pymupdf and reviewed visually; a geometry audit
extracted every text span's `x0`/`x1` per page to check margin compliance
(margins: left/right 54pt, content width 504pt). Evidence numbers below are measured,
not eyeballed.

Nothing in the engine was changed.

---

## P0 — the page is broken (fix first)

### 1. Cover: the assessed domain runs off the right edge of the page
- **Page:** 1 (cover), any domain longer than ~45 characters.
- **Defect:** the domain line is drawn with a plain `drawString` at
  `engine.py:235` and is never measured. Measured `x1 = 625.1pt` on a 612pt page —
  13pt of the most important identifier on the cover is past the paper edge and
  clipped. The report title 100pt above *does* shrink-to-fit (`engine.py:224`);
  the domain does not.
- **Change:** reuse the same shrink loop for the domain (or wrap it onto a second
  line at the margin). One-line fix, same pattern already in the file.
- **Why:** the cover exists to say "this report is about *your* domain." A real
  carrier domain (`carrier-name.example-transport.com` style) routinely exceeds the
  threshold; the current output prints half a hostname off the sheet.

### 2. Footer: CONFIDENTIAL line collides with the page number
- **Page:** every page after the cover, any domain longer than ~50 chars.
- **Defect:** `confidential_text` (`engine.py:114`, composed at `engine.py:143`) is
  drawn left-aligned from `PAGE_MARGIN`; the right-aligned `Page N` sits at
  `PAGE_W - PAGE_MARGIN` (`engine.py:116`). With a long domain the footer measures
  `x1 = 569pt` against a right margin of 558pt — the two strings physically overlap
  (confirmed on the rendered page: "…example-trans**Page 3**port.com").
- **Change:** measure `stringWidth(confidential_text)` and ellipsize the domain
  segment to fit `CONTENT_WIDTH - width("Page N") - 16`, or drop the domain from the
  footer entirely (it is already on the cover and in the header).
- **Why:** two runs of type printed on top of each other is the single most
  unprofessional defect a PDF can ship with, and it appears on every page of every
  report for long-domain customers.

---

## P1 — grid violations (present in *every* sample)

### 3. Scorecard table overflows the content column on both sides
- **Page:** 3 (Security Scorecard), all score tiers.
- **Defect:** `colWidths=[110, 190, 70, 160]` (`engine.py:400`) sums to **530pt**
  inside a **504pt** frame, so ReportLab centres the table: it starts at x=41 and
  ends at x=571 — 13pt past *both* margins. Measured: indicator text `x0 = 47`
  while every paragraph on the page starts at `x = 54`; the progress bars end at
  ~571, past the 558 right margin. Visible as a table that hangs slightly left of
  the text above it and bars that nearly touch the right edge.
- **Change:** make the widths sum to `CONTENT_WIDTH` (e.g.
  `[104, 180, 66, 154]`), or set `hAlign="LEFT"` and fit.
- **Why:** this is the report's core evidence table — the one element readers
  scrutinise — and it is the only element on the page that disobeys the margins
  every other line obeys. Misalignment here reads as a rendering bug, not a design
  choice.

### 4. Roadmap table: header word-breaks as "Depe/nds/on"; Effort splits mid-word
- **Page:** 7 (Remediation Roadmap), all tiers with findings.
- **Defect:** `colWidths=[18, 300, 90, 60, CONTENT_WIDTH - 468]`
  (`engine.py:541`) leaves the last column **36pt** wide. The header
  `"Depends on"` (`engine.py:535`) cannot fit and is broken across three lines as
  `Depe / nds / on`. The 60pt Effort column breaks `"configuration"` mid-word
  (`co nfiguration`) because the word alone is wider than the column's text area.
- **Change:** rebalance — e.g. `[18, 268, 92, 78, 48]` — and enforce a floor: no
  column narrower than its longest unbreakable word plus padding. Consider renaming
  the header to `Depends` if the column must stay narrow.
- **Why:** mid-word breaks and a three-line header are universally read as
  software failure, not typography. In a Big-4-style deliverable this alone would
  get the deck sent back.

### 5. Findings meta row is ragged and its baselines don't line up
- **Page:** 4+ (Detailed findings), every finding block.
- **Defect:** the four-cell meta table (`engine.py:470-476`, widths
  `[120, 170, 120, 94]`) wraps unevenly: "Suggested owner: IT or email
  administrator" and "Effort: 2–6 hours including verification" take two lines
  while Category/Timeline take one, and the first lines of the wrapping cells sit
  on a different baseline from the single-line cells — the row reads as four
  independent scraps rather than one metadata strip.
- **Change:** either force all four values to one line each (shorten owner/effort
  strings at the model layer: "IT admin", "2–6 h incl. verification"), or set
  `VALIGN: TOP` so first lines align and give the row a hairline rule above/below
  so it reads as a unit. Best: convert to a single line of `Category · Owner ·
  Effort · Timeline` separated by middots.
- **Why:** this strip is how a consultant scans a finding before deciding whether
  to read it; ragged wrapping costs a second per finding and undermines the
  precision the report claims elsewhere.

---

## P2 — hierarchy and page economy

### 6. Executive summary ends ~35% empty and never restates the score
- **Page:** 2 (Executive summary).
- **Defect:** the score and grade appear only inside a prose sentence
  (`engine.py:346`); there is no gauge, no hero number. The reader who flips to
  page 2 — the page most read — must parse a sentence to recover the score they
  saw on the cover, and the section then stops well above the footer leaving about
  a third of the page blank.
- **Change:** add a hero row at the top of section 2: small gauge + `40 / 100` +
  `Grade D` as three display elements, then let the prose follow. That also fills
  the dead space without padding.
- **Why:** executive readers read page 2 and stop. The one number the whole report
  exists to deliver should be visible there in under a second, not embedded in a
  sentence on a page that looks unfinished.

### 7. Projection table floats off the text grid
- **Page:** 8 (Projected Score Improvement).
- **Defect:** `colWidths=[60, 120, 110, 140]` (`engine.py:581`) sums to **430pt**
  in the 504pt frame; centred, the table sits ~37pt in from the left margin —
  indented from every paragraph above and below it — with 74pt of dead space split
  between the two edges.
- **Change:** widths summing to `CONTENT_WIDTH` (e.g. `[70, 150, 140, 144]`).
- **Why:** one table floating off the grid makes the whole section look
  misassembled; consulting tables align to the same measure as the body text,
  always.

### 8. Perfect-score report ships several near-blank pages
- **Page:** perfect sample p4 (51 words), p6 (98), p7 (87), p9/p10 (55 each);
  same pattern at the bottom of the zero/low samples (p8 = 128 words).
- **Defect:** empty-state handling replaces content with one or two sentences but
  still emits the full section shell (banner, spacer, page), so a 100/100 report is
  9 pages of which 4 are essentially blank white with a heading.
- **Change:** conditional emission — when there are no findings, skip the roadmap
  and projection sections entirely (or merge all empty states onto one
  "everything at full credit" page), and say so in the TOC.
- **Why:** a perfect score should feel like a tight, congratulatory two-pager
  expanded to five; blank templated pages read as an error in the generator and
  dilute the good news.

---

## P3 — polish

### 9. Cover composition: dead band, crowded grade, confusing TOC numbering
- **Page:** 1.
- **Defects:** (a) a large empty band between the meta block and "INSIDE THIS
  REPORT"; (b) `Grade D` sits crowded 30pt under the gauge
  (`engine.py:255` vs gauge at `engine.py:252`); (c) the TOC is numbered 2–9
  (`enumerate(toc, 2)`, `engine.py:273`) with the cover as an implicit "1" that is
  never labelled — readers can't tell whether the numbers are pages or sections.
- **Change:** redistribute the vertical rhythm (pull the TOC up, give the gauge
  more air), and either label the cover `1.` or number the TOC 1–8 to match the
  section banners.
- **Why:** the cover sets the credibility of everything after it; right now it
  reads as three blocks dropped at fixed y-coordinates rather than composed.

### 10. Projection bars use three hues that appear nowhere else
- **Page:** 8.
- **Defect:** table bars are `BLUE` (`engine.py:577`), the before-bar is amber
  (`score_color`), the after-bar is `GREEN` (`engine.py:592`) — against the
  teal/slate palette used by every other chart (scorecard hbars are teal).
- **Change:** unify on the theme ramp (slate → amber → teal is already available
  via `score_color`), or document the blue/amber/green semantics in `theme.py` if
  the divergence is intentional.
- **Why:** one report, one colour language; three unrelated bar colours in one
  table look like three different components were pasted together.

### 11. Consultation page is 55 words on a full dark page
- **Page:** 10 (Consultation and next steps).
- **Defect:** a full-page dark panel carrying a heading, two lines of copy and a
  signature block (`Stan C / Cybersecurity Advisor` floating in a large void).
- **Change:** either compress to a half-page closer (let the methodology page
  carry the weight) or add genuine content: three bullets of what the 15-minute
  call covers, a QR/link block, response-time promise.
- **Why:** the final page is the call to action — it should be the densest,
  most deliberate page, not the emptiest.

### 12. `tiny` style is 7.4pt — below the print floor
- **Page:** 7 and 8 table headers (and spans at 7.4–7.6pt appear across pages in
  the density audit).
- **Defect:** `"tiny"` = 7.4pt/10 leading (`engine.py:41`) is used for roadmap and
  projection column headers; 7.6pt body-small spans appear throughout.
- **Change:** raise `tiny` to 8pt (headers can take `h3`-weight at 8pt bold) and
  floor all styles at 8pt.
- **Why:** these reports are printed and read at arm's length; sub-8pt type is a
  screen habit that fails on paper, and it is the first thing a print reviewer
  flags.

---

## Summary ranking

| # | Sev | Page | One-line defect |
|---|---|---|---|
| 1 | P0 | 1 | Domain string overflows the page edge (no shrink-to-fit) |
| 2 | P0 | all | Footer collides with "Page N" for long domains |
| 3 | P1 | 3 | Scorecard table 530pt in a 504pt frame — bleeds both margins |
| 4 | P1 | 7 | "Depends on" header breaks as Depe/nds/on; Effort splits words |
| 5 | P1 | 4+ | Findings meta row ragged, baselines misaligned |
| 6 | P2 | 2 | Exec summary 1/3 empty, score never restated as a visual |
| 7 | P2 | 8 | Projection table indented 37pt off the text grid |
| 8 | P2 | edge cases | Perfect/zero reports ship near-blank pages |
| 9 | P3 | 1 | Cover dead band, crowded grade, TOC starts at 2 |
| 10 | P3 | 8 | Blue/amber/green bars vs teal palette |
| 11 | P3 | 10 | CTA page = 55 words in a void |
| 12 | P3 | 7–8 | 7.4pt table headers below print floor |

Items 1–2 are correctness bugs that happen to be visual. Items 3–5 are grid
violations present in every single report. Items 6–8 are the difference between a
template and a designed deliverable. 9–12 are polish that a print reviewer will
still ask for.
