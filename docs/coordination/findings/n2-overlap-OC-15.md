# n2 overlap deep check (OC-15)

Lane: `docs/coordination/lanes/n2-05.md` (origin/master, n2-05). Verify-only; no product fixes.

## Scope / method
- Rendered all six named extreme-layout scenarios by reusing fixtures from `tests/test_pdf_extreme_layout.py` (`SCENARIOS`: `findings_25`, `domain_55`, `no_branding`, `zero_score`, `perfect_100`, `empty_findings`) through `app.fleetscore.pdfreport.engine.build_report`.
- Added densest Section 9 case: all contact fields set (`phone` + `email` + `website` + `booking_url`/QR + `score_url` + long advisor name/title/brand/confidential label) on a zero-score snapshot (10-page report; last page is Section 9 "Next Steps / Book a Free Consultation").
- Added explicit long-email + long-domain + long-phone case (55-char domain, long subdomain email/website/extension).
- Measurement: pymupdf `page.get_text("dict")` spans (non-whitespace). For every pair of text spans on the same page computed bbox intersection (`ix = min(x1,bx1)-max(x0,bx0)`, `iy=min(y1,by1)-max(y0,by0)`); collision counted when `ix > 0.5pt` and `iy > 0.5pt`. Text-vs-text only (vector drawings/images not considered "text spans"; white-on-navy text is intentional layering and would not appear as text-text overlap).
- Visual evidence: rendered Section 9 dense last page to PNG during test (`test_section9_contact_render_image_evidence`, 144 dpi). No collisions existed to inspect as "top collisions"; image confirms contact/CTA/QR/footer layout is visually separated.

## Measured results (text-text collisions)

| case | pages | text spans measured | text-text collisions (ix>0.5 & iy>0.5) |
|---|---:|---:|---:|
| findings_25 | 10 | 409 | 0 |
| domain_55 (55-char domain) | 10 | 385 | 0 |
| no_branding | 10 | 385 | 0 |
| zero_score | 10 | 409 | 0 |
| perfect_100 | 9 | 226 | 0 |
| empty_findings | 9 | 208 | 0 |
| section9_all_contacts_dense (phone+email+website+qr all set) | 10 | 413 | 0 |
| long_email_long_domain_footer_dense (55-char domain + long email/website/phone ext) | 10 | 389 | 0 |

**No overlapping text-span pairs found in any case.**

## Specific checks requested

### Section 9 final page with ALL contact fields set (densest page)
Confirmed present on last page (p10) and measured (no collisions):
- `Book a Free Consultation` bbox=[118.75, 275.88, 289.25, 287.88] size=12.0
- phone `+1 (555) 867-5309 ext 20455` bbox=[84.0, 341.02, 241.77, 351.52] size=10.5
- email `very.long.address+dispatch-tagline@subdomain.very-long-example-carrier-company.com` bbox=[84.0, 359.02, 558.6, 369.52] size=10.5
- website `https://www.very-long-example-carrier-company-name.com/security/assessment` bbox=[84.0, 377.02, 510.68, 387.52] size=10.5
- footer/confidential `CONFIDENTIAL – prepared for the authorized requester of test-fixture-carrier.com` bbox=[54.0, 764.23, 368.27, 771.83] size=7.6
- page number `Page 10` bbox=[527.17, 764.23, 558.0, 771.83] size=7.6
- header `CONFIDENTIAL` bbox=[498.8, 12.92, 558.0, 20.92] size=8.0

Measured vertical gaps (no overlap): phone/email gap 7.5pt; email/website gap 7.5pt. Footer left/right spans gap 158.9pt horizontal separation.

### Long email addresses / long domain in footer near Page N
- 55-char domain cover span: `'yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy.com'` bbox=[54.0, 242.78, 364.14, 252.28] (within margins, no collision).
- Footer (domain_55, p10): left span `CONFIDENTIAL – prepared for the authorized requester of yyyyyyyyyyyyy...` bbox=[54.0, 764.23, 489.72, 771.83]; right span `Page 10` bbox=[527.17, 764.23, 558.0, 771.83]. Same baseline band but no horizontal intersection (left x1=489.72 < right x0=527.17; gap 37.45pt) => no collision.
- Footer (domain_55, p2 representative): left x1=489.72, `Page 2` x0=532.01, gap 42.29pt.
- Long email case (p10): email span bbox=[84.0, 359.02, 614.3, 369.52] (text extends beyond 36pt right margin at x=576; no text-text collision). Website span bbox=[84.0, 377.02, 608.71, 387.52] (also extends beyond right margin; no text-text collision). Phone `+1 (800) 555-0199 extension 123456` bbox=[84.0, 341.02, 283.04, 351.52].

## Non-collision observation (reported, out of "collision" scope but measured)
The densest long-email/long-website contact strings overflow the 36pt right margin on Section 9 (email x1=614.3, website x1=608.71 vs page right margin 576.0; page width 612). This is an overflow/clipping risk, not a text-text overlap; no overlapping pair was measured. (The existing n1 extreme-layout lane already tracks margin-overflow classes separately.)

## Validation
- `python -m pytest -q tests/test_n2_overlap.py` => `10 passed, 6 warnings in 17.07s`

## Files added
- `tests/test_n2_overlap.py`
- `docs/coordination/findings/n2-overlap-OC-15.md`
