# n1 Booking-link Consistency Findings (OC-16)

## Scope
- Lane: `docs/coordination/lanes/n1-16.md` (n1, verify-only, report-only)
- Base: `df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d` (`oc/bookconsist`)
- Work: `tests/test_booking_consistency.py` (+ this report)
- No product code changes.

## Checks performed
- Scanned generated PDF output (default/unconfigured branding, and configured branding) for hardcoded placeholder domain/phone/email/calendar markers.
- Verified PDF booking CTA URI equals configured `booking_url` and points at `/book` path (video-first gate page).
- Verified no direct calendar-provider URL appears in generated PDF links.
- Verified `/book` serves the video-first page (server-side gate evidence via page content; booking gate itself covered by existing `tests/test_book_gate.py`).
- Verified non-https booking URLs rejected by `load_branding()` env validation and by Cyber settings API (`/api/cyber2027/pdf-report-settings` returns 422).
- Verified operator settings propagate into generated PDF (preview endpoint + `load_branding()` used by report path) and Section 9 contact fields come only from operator settings.
- Validation: `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_booking_consistency.py --no-header -p no:warnings` => `8 passed`.

## Findings

### 1) HIGH (consistency gap): HTTPS direct-calendar booking URLs accepted by settings/branding validators
- Evidence: `app/cyber2027_api.py` validates `booking_url` only as non-empty `https://` (`save_pdf_settings`, ~L720-737). `app/fleetscore/pdfreport/snapshots.py` `load_branding()` also accepts any `https://` URL with no `@`/len<=300 (~L144-153).
- Observed: posting `{"booking_url":"https://calendly.com/someone/meeting"}` to `/api/cyber2027/pdf-report-settings` returns 200 (saved). When rendered, PDF emits that exact external link as the "Book a Free Consultation" CTA.
- Risk: bypasses the intended video-first `/book` gate (CTA would take recipient directly to third-party calendar). Conflicts with doc contract in `docs/pdf-reporting.md` ("Booking URL ... should point at the video-first `/book` page").
- Not fixed (verify-only lane). Recommended guard: require same-origin or configured-host `/book` path (or at minimum reject known direct-calendar hosts / require `/book`).

### 2) OK: Non-https / javascript / protocol-relative booking URLs rejected
- `load_branding()` drops non-https/env-invalid values.
- Settings API returns 422 for `http://`, `javascript:`, `//...`, `ftp://`.

### 3) OK: PDF contains no hardcoded placeholder domain/phone/email when unconfigured
- Scanned default PDF text/bytes for placeholder markers (`example.com/org/net`, calendar domains, `555-` numbers, `placeholder`, `lorem`, `TODO/TBD`, `contact@/info@example`, `yourcompany.com`): none found.
- Default PDF shows "Consultation booking available soon" (no booking URI link annotation) and no `@`/phone/contact values.

### 4) OK: Section 9 contact fields come only from operator settings
- With empty branding: no URI link annotations, no email/phone/website rendered.
- With configured branding: only configured advisor name/title/phone/email/website/booking URL appear and booking link URI equals configured value.

### 5) OK: Booking URL propagates consistently when configured
- Configured `https://.../book` appears as the PDF link annotation URI (exact match).
- `/book` page is served and contains video-first gating copy/flow (video element + unlock-after-video booking section; server-side authorization required for slots/phone per `app/fleetscore/booking.py` and existing `tests/test_book_gate.py`).

## Residual / not executed
- Did not run full-suite `-x` in this note; run recorded separately in command log for this lane.
- No fixes applied.
