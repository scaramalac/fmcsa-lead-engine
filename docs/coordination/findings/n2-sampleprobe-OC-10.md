# n2-10 sample-report endpoint probe (OC-10)

## Scope
- Lane card: `docs/coordination/lanes/n2-10.md` (`git show origin/master:docs/coordination/lanes/n2-10.md`)
- Branch: `oc/n2-sampleprobe` (from `7ae6d030bc872dfa784c082bebb5de0fd05185ff`)
- Target: `/score/api/sample-report` (unauthenticated public PDF generation path)
- Mode: verify-only, report-only. No fixes.

## Evidence (code)
- Route: `app/fleetscore/routes.py:435-481` (`sample_report`, methods GET/HEAD).
- Fixed synthetic snapshot only (no request params/body used): domain `sample-greatlakes-hauling.example.com`, fixed `SAMPLE_ROWS`, receipt `SAMPLE`, generated_at `time.gmtime()` (`routes.py:453-460`).
- Generation: `build_report(snap, branding)` via executor; branding loaded by `load_branding()` then `report_title` overridden to `"SAMPLE — Cybersecurity Assessment Report"` (`routes.py:462-468`).
- Caching: module-global `_SAMPLE_CACHE` (`routes.py:325`); if set, returns cached bytes immediately (`routes.py:446-451`); after generation stores `_SAMPLE_CACHE = pdf` (`routes.py:469`).
- HEAD: early return `Response(status_code=200, headers={"Cache-Control": "no-store"})` before cache/generation; not wrapped by `_strict()` (`routes.py:443-444`).
- GET responses wrapped by `_strict()` (`routes.py:449`, `481`), which sets `Cache-Control: no-store, private` plus security headers (`routes.py:211-219`).
- Rate limiting: no endpoint-specific throttle/rate-limit/429 guard in `sample_report`. Global middleware only: `app/main.py:44-61` (`RATE_LIMIT_PER_MIN=240`, `RATE_LIMIT_GET_PER_MIN=600`, `rate_limit` middleware).
- Branding source: `app/fleetscore/pdfreport/snapshots.py:124-194` loads env `PDF_*` and operator workspace settings (`load_operator_settings()`), merges operator settings over env.

## Findings

### 1) Caching / regeneration / CPU cost
- **Cached after first successful generation.** First GET calls `build_report` (observed once in test with monkeypatched counter); second GET returns same bytes with no `build_report` call.
- **CPU/DoS posture:** per-hit generation cost is avoided after warm cache (matches code comment). First hit still generates (executor). Cache is process-global, never invalidated, no TTL; process restart clears it. No cache size concern (single PDF bytes object).

### 2) HEAD vs GET consistency (inconsistent)
- **HEAD**: 200, `Cache-Control: no-store`, no body/content-type/content-disposition, no X-Robots-Tag, not `_strict()`-wrapped (missing endpoint CSP). Global middleware may still inject some baseline security headers, but response differs from GET.
- **GET**: 200 PDF, `Content-Type: application/pdf`, content-disposition filename, X-Robots-Tag present, `_strict()` security headers present, `Cache-Control: no-store, private`.
- **Risk/impact:** inconsistent security/cache metadata on HEAD (minor hardening/consistency gap); HEAD does not represent GET metadata.

### 3) Rate limiting presence/absence
- **No endpoint-specific rate limiting** on `/score/api/sample-report`.
- **Global GET rate limit applies** (`600/min` per IP via `app/main.py` middleware). No 429 logic in route. Cached response means repeated requests are cheap, but endpoint is still publicly reachable within global budget.

### 4) Watermark presence in metadata
- PDF metadata title contains `SAMPLE` and the fictional domain: `"SAMPLE — Cybersecurity Assessment Report — sample-greatlakes-hauling.example.com"` (ReportLab title set by engine from `report_title`/domain).
- Rendered cover/page text contains `SAMPLE` and `sample-greatlakes-hauling.example.com`.
- Receipt is fixed to `SAMPLE`.
- Filename includes `SAMPLE`/`Sample` (see inconsistency below). No separate "CONFIDENTIAL SAMPLE" watermark image/text beyond title/receipt naming; metadata/title does carry SAMPLE marker.

### 5) Operator branding leaks into sample (observed; likely intentional for CTA/contact, but leaks identity)
- `load_branding()` pulls operator-configured/env branding; route only overrides `report_title` to SAMPLE.
- Observed in generated PDF: operator `brand_line`, advisor name/title, phone/email/website can appear (branding fields passed through). Env `PDF_REPORT_TITLE` is overridden by SAMPLE.
- **Conclusion:** branding leaks into sample except title is forced to SAMPLE. This appears partially intentional (sample shows real advisory contact/brand) but means operator contact/identity is exposed publicly and any operator branding misconfig propagates to public sample. No user request controls this.

### 6) User-controlled input reaches generation? (none observed)
- Route does not read query params, path params, headers (except method), or body for snapshot/branding.
- Snapshot is fixed literal; only `generated_at` is runtime (`time.gmtime()`), not user-controlled.
- Probe with query/header injection (`domain=evil.com`, `report_title=HACKED`, `receipt=PWNED`, custom headers) produced identical fixed snapshot/domain/receipt/rows/score; no injected values observed.

### 7) Cache-control/noindex headers correctness (inconsistent)
- **GET uncached path** (`routes.py:472-480`): sets `Cache-Control: no-store`, `X-Robots-Tag: noindex, nofollow`, filename `SAMPLE_Cybersecurity_Assessment.pdf`; then `_strict()` overwrites Cache-Control to `no-store, private`. Effective: `no-store, private`, `noindex, nofollow`.
- **GET cached path** (`routes.py:449-452`): sets `Cache-Control: no-store`, `X-Robots-Tag: noindex`, filename `Sample_Cybersecurity_Assessment.pdf`; then `_strict()` overwrites Cache-Control to `no-store, private`. Effective: `no-store, private`, `noindex` (missing `nofollow`).
- **HEAD path**: `Cache-Control: no-store` only; no X-Robots-Tag.
- **Inconsistencies:** cached vs uncached GET differ in `X-Robots-Tag` (`noindex` vs `noindex, nofollow`) and filename case; HEAD differs from GET.

## Tests
- Added `tests/test_n2_sampleprobe.py` (verify-only probes; no production fixes).
- Validation: `python -m pytest tests/test_n2_sampleprobe.py -q` -> `8 passed, 5 warnings in 9.79s` (warnings are existing FastAPI deprecation warnings).

## Blockers
- None for lane execution. Full repo suite not run (not requested); only lane tests run.
