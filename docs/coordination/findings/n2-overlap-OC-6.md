# n2 PDF cross-element overlap deep check (OC-6)

**Lane:** `docs/coordination/lanes/n2-05.md` (`origin/master`)
**Branch:** `oc/n2-overlap` @ `39462381e0ac60c630622d47070c49320d4819a9`
**Mode:** verify-only (no engine fixes). YOURNAME=OC-6.
**Tests:** `tests/test_n2_overlap.py` (9 tests: 8 passed, 1 xfailed strict) — synthetic fixtures only.

## Method

- Rendered all six scenario reports reusing `tests/test_pdf_extreme_layout.py` fixtures (`findings_25`, `domain_55`, `no_branding`, `zero_score`, `perfect_100`, `empty_findings`) via `app.fleetscore.pdfreport.engine.build_report`.
- Added dense Section 9 case `dense_sec9_all_contacts`: ALL contact fields set (phone+email+website) + `booking_url` (QR rendered) + `score_url`, long email (`very.long.operations-contact+security-notifications@extremely-long-subdomain.carrier-example-operations.com`), long domain (`aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.very-long-transport-carrier-domain-example.com`, 83 chars) used as both report domain and footer text.
- For every page, extracted every non-whitespace text span (`page.get_text("dict")`) and computed bbox intersection for every pair (text-vs-text). Epsilon guard: ignored only edges with intersection width or height <= 0.5pt (float noise); real overlaps reported. No text-on-text intentional layering exists in this PDF.
- Rendered inspection crops with pymupdf for the collision region (cover score area) and Section 9/contact/QR/footer regions.

## Measured results (per scenario)

| Scenario | Pages | Text-vs-text collisions |
|---|---:|---:|
| findings_25 | 10 | 0 |
| domain_55 (55-char domain) | 10 | 0 |
| no_branding | 10 | 0 |
| zero_score | 10 | 0 |
| perfect_100 | 9 | 0 |
| empty_findings | 9 | 0 |
| dense_sec9_all_contacts (long domain/email, all contacts + QR) | 10 | 1 (cover only; Section 9 page = 0; footer/page-number = 0) |

## Collision (measured coordinates)

### 1) `dense_sec9_all_contacts` page 1 (cover) — long domain overlaps score digits (TEXT-vs-TEXT)
- A (domain, white on navy, cover): text=`'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.very-long-transport-carrier-domain-example.com'`
  - bbox=(54.0, 243.162, 526.581, 252.162), size=9.0, font=DejaVuSans, color=16777215
- B (score digits, white on navy, cover): text=`'40'`
  - bbox=(437.514, 223.902, 508.506, 274.902), size=51.0, font=DejaVuSans-Bold, color=16777215
- Intersection: bbox=(437.514, 243.162, 508.506, 252.162), w=70.992pt, h=9.0pt, area=638.928pt²
- Classification: real text-vs-text overlap (both white text drawn over navy cover background; domain line runs into the large score numeral). Not intentional layering. Visually confirmed via pymupdf render crop (`_cover_collision.png` during inspection; reproduced by rerunning the script in this report's method).
- Repro: render `build_report` with `domain="a"*45+".very-long-transport-carrier-domain-example.com"` and the dense branding above; inspect cover page 1 spans.

## Specific checks requested

- **Section 9 final page with ALL contact fields set (phone+email+website+qr):** no text-vs-text collisions. Measured spans (page 10): phone bbox=(84.0, 341.022, 238.434, 351.522) size=10.5; long email bbox=(84.0, 359.022, 617.232, 369.522) size=10.5 (extends past right content margin but does NOT intersect any other text span); website bbox=(84.0, 377.022, 578.581, 387.522) size=10.5; CTA "Book a Free Consultation" bbox=(118.749, 275.883, 289.245, 287.883); "Review My Security Score" bbox=(363.828, 276.643, 524.165, 287.643); QR drawn at (430, by-90) size 70x70 with "Scan to book" bbox centered at x=465 y~(qr_y-10) — no text overlap with contact lines/CTAs.
- **Long email addresses:** the 107-char email on Section 9 overflows the frame horizontally (right edge 617.2 > 576 content right) but has zero text-vs-text intersection.
- **Long domain in footer near "Page N":** footer text `'CONFIDENTIAL — prepared for the authorized requester of aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.very-long-transport-carrier-domain-example.com'` bbox=(54.0, 764.226, 492.247, 771.826) and `'Page 10'` bbox=(527.173, 764.226, 557.999, 771.826) — horizontal gap 34.9pt, no collision. Checked all content pages (footer/page-number pair) = 0 collisions.

## Notes / limits

- Verify-only; no `app/` code changed.
- "Text-vs-text only" per lane: QR is a vector drawing (not a text span) so it is not part of span-pair collision math; Section 9 contact text was confirmed non-overlapping by span bboxes and crop inspection.
- The long-domain cover collision is the only measured text-vs-text collision across all 7 rendered reports (69 pages total).
