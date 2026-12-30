# n1-05 landing flow adversarial verification (OC-5)

## Scope
- Lane card: `git show origin/master_tmp:docs/coordination/lanes/n1-05.md` (n1-05, branch `oc/landing-adv` from `df2ef4f1`).
- Reviewed: `app/fleetscore/routes.py`, `app/fleetscore/policy.py`, `app/fleetscore/booking.py`, `app/fleetscore/static/score.js`, `app/fleetscore/static/book.js`.
- Added tests: `tests/test_landing_adversarial.py` (32 tests, all passing).

## Test evidence
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_landing_adversarial.py --no-header -p no:warnings` => `32 passed`.

## Findings (adversarial)

### 1. Medium (confirmed) — `/book/api/progress` accepts unbounded `session`/payload work before cheap shape limits on ranges body semantics; minor DoS surface
- `book_progress` parses JSON then validates `session` length (>128 rejected) but accepts `ranges` list up to 200 entries and does DB lookup/merge/commit per call (`app/fleetscore/booking.py:186-233`).
- Range values are validated (`validate_ranges`, max span 30s, numeric, in-duration, count<=200) which is good; negative/over-duration/non-numeric rejected (tests).
- No auth/rate limit on progress/session creation endpoints. An attacker can create many sessions and post progress repeatedly (bounded per request but unthrottled). `book_session` also mints sessions without Turnstile/consent (`159-184`).
- Severity rationale: availability/abuse, not data leak or score forgery.

### 2. Low (confirmed, trust-boundary) — client-side JS trusts server response shape loosely / exposes client-only gating cues
- `score.js` renders result based on response fields and only checks structural validity before showing (`app/fleetscore/static/score.js` around `showResult`); it assumes server enforces consent/challenge flow (which server does). No server-side bypass found because `/score/api/check` requires issued challenge+Turnstile verification+consent (`app/fleetscore/routes.py:250-318`).
- `book.js` accumulates coverage client-side and sends ranges; server is authoritative for merge/complete/auth issuance (`booking.py:211-231`) — good. But `book.js` reveals the exact completion contract (`ended` flag + full contiguous coverage) which is expected; server still enforces it.
- No client-only authorization trusted for booking/phone: server gates via `valid_authorization` (`booking.py:236-258,271-370`).

### 3. Low (confirmed, defensive gap) — Turnstile/session throttling is per-client IP only for score guard; booking has none
- Score guard has edge/service/domain/challenge/approved limits (`app/fleetscore/routes.py:138-185`), which mitigates basic abuse.
- Booking endpoints (`/book/api/session`, `/book/api/progress`, `/book/api/slots`) have no rate limiting; phone/slots require valid auth token but session/progress do not.
- Not a correctness bypass of coverage logic, but operational abuse risk.

## Verified clean (no issue found)
- **Unconfigured Turnstile/score config degrades honestly:** `_cfg_or_none()` returns None on missing/invalid config; `/score/api/prepare` and `/score/api/check` return 503 with config-unavailable detail, never a fake score/receipt (`app/fleetscore/routes.py:78-96,207-318`; tests pass).
- **Consent enforced server-side:** `_validated()` requires JSON object with exact allowed keys and `consent is True` and matching `consentVersion==domain-policy-2.0` (`app/fleetscore/routes.py:250-274`); missing/wrong/false/string-true rejected (tests).
- **Domain validation enforced server-side:** `policy.domain_name()` rejects non-ASCII, overlong, bad labels, URLs/paths, non-registrable/public-suffix cases (`app/fleetscore/policy.py:26-47`); tested for IDN, 300-char, control chars, spaces, path/URL, bad label, empty. Trailing dot + uppercase normalize to registrable form (test observes non-400).
- **No fake score issuance path without verification:** check consumes challenge atomically before Siteverify and only then approves+scores (`app/fleetscore/routes.py:161-318`).
- **Book coverage tamper resistance (server-side):** ranges validated (type/count/span/numeric/bounds) (`booking.py:126-141`); negative/over-duration/overspan/malformed rejected. Completion requires merged contiguous full coverage from ~0 to duration-end tolerance AND `ended==true` (`143-153,211-231`). Replayed/fragmented/non-monotonic submissions do not complete (tests).
- **Authorization binding:** completion token is server-issued, hashed at rest, expires, and invalidated when video version changes (`booking.py:221-258`); booking/slots/phone require valid auth (`254-370`). Version mismatch blocks progress/invalidates token (tests).
- **Concurrent same-domain prepare:** no crash; returns 200/429 under guard limits (test).

## Notes / limits
- Did not run Playwright/browser automation (not requested); JS review was static + server behavior verified via TestClient.
- Did not fix code per lane card.
