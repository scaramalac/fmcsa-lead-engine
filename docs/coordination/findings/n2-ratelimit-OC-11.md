# n2 Rate Limiter Adversarial Probe (OC-11)

- Lane card: `git show origin/master:docs/coordination/lanes/n2-01.md`
- Branch: `oc/n2-ratelimit` (cut from `39462381e0ac60c630622d47070c49320d4819a9`)
- Mode: verify-only. No fix. No PR.
- Targets: `app/fleetscore/booking.py` (`_rate_ok`, `SESSION_CAP=20/600s`, `PROGRESS_CAP=90/60s`, per-IP in-memory `_BOOK_RATE`) and interaction with global middleware in `app/main.py` (`rate_limit`, 240/min POST, 600/min GET, per `request.client.host`).

## Probes / Verdicts

### 1) X-Forwarded-For spoofing / proxy trust chain
- **Verdict: NOT bypassable by XFF spoofing in current app code; proxy trust is NOT explicitly configured.**
- Evidence: `booking._client_ip` returns `request.client.host` only (`app/fleetscore/booking.py:68-69`). It never reads `X-Forwarded-For`/`X-Real-IP`.
- Global middleware also keys on `request.client.host` only (`app/main.py:48-60`), same for self-hardening middleware (`app/main.py:753-760`).
- No `ProxyHeadersMiddleware`, no `forwarded_allow_ips`/`--proxy-headers`/`uvicorn.run` config found in repo (`app/main.py`, `scripts/*`, no Dockerfile/compose). Request host is only guarded by the score router's own host check for score routes (`app/fleetscore/routes.py:221-234`), not by trusted-proxy parsing.
- **Trust chain implication (production):** if uvicorn/gunicorn runs behind a reverse proxy *without* trusted proxy-header handling, `request.client.host` will be the proxy's IP (all clients collapse into one bucket -> shared DoS / noisy-neighbor). If it *is* run with proxy-headers trusting the proxy, client IP comes from forwarded headers and is only as trustworthy as the proxy's header-sanitization; the app itself does not validate/sanitize XFF. Either way the app does not honor XFF itself.
- Tests: `test_xff_spoofing_does_not_bypass_session_limit`, `test_xff_spoofing_does_not_bypass_progress_limit` (varied XFF/X-Real-IP every request; still hit cap).

### 2) Window boundary behavior (double-burst)
- **Verdict: DOUBLE-BURST IS POSSIBLE at window rollover (by design of fixed-window reset).**
- Evidence: `_rate_ok` resets when `now - start >= window` (`booking.py:57-65`), so a client can do full cap at end of window N and full cap immediately at start of window N+1 (2x cap across boundary). No sliding window / carryover.
- Tests: `test_session_window_boundary_allows_double_burst` (20 @ t=1000, blocked @ +599.9, 20 again @ +600), `test_progress_window_boundary_allows_double_burst` (90/min boundary). Both confirm 2x burst.

### 3) Interaction: session-minting flood vs global middleware / DoS honest users
- **Verdict: Book limiter 429 fires before global POST limit for a single IP; global bucket still counts the requests. Cross-IP isolation holds in-app; real isolation depends on proxy trust (probe 1).**
- Evidence: global middleware runs before route and counts POSTs per IP key `ip` with limit 240/min (`app/main.py:43-60`). Session endpoint caps at 20/10min per IP (`booking.py:190-196`). A single-IP flood therefore hits book 429 at request 21 while global has counted 21 (well under 240) and the 429 body is the book limiter's.
- Test: `test_session_flood_does_not_trip_global_for_different_ip` (real `app.main` middleware stack): 20x 200 then 429 `{"error":"rate limited"}` (book limiter), global bucket for same client = 21, unrelated `/health` (GET, separate `:ro` bucket) still 200.
- **Residual risk:** cannot simulate a true second IP with `TestClient` (client.host fixed); but bucket keying is per-`request.client.host` so isolation is structural in code. The real DoS vector is collapsed-IP behind an untrusted/absent proxy-header setup (probe 1), which would make "honest users" share the attacker's bucket.

### 4) Memory behavior of `_BOOK_RATE` under sustained flood
- **Verdict: UNBOUNDED GROWTH / NO EVICTION (process-local). Keys are not expired or swept.**
- Evidence: `_BOOK_RATE` is a plain dict; `_rate_ok` only reads/writes the current key and never purges stale keys (`booking.py:50,57-65`). Comment notes "Process-local state - documented single-process deploy".
- Test: `test_book_rate_keys_not_evicted_under_many_ips` — 5000 distinct IP keys inserted; after advancing time +10,000s all 5000 old keys remain, plus new key => 5001. No sweep.

### 5) Cap exactness (off-by-one)
- **Verdict: Exact at boundary (no off-by-one). Allowed count == configured cap.**
- Evidence: counter increments then compares `count <= cap` (`booking.py:63-65`). So counts 1..20 allowed, 21 rejected.
- Tests: `test_session_cap_exactness` (20x 200, 21st/22nd 429), `test_progress_cap_exactness` (90x 403 [unknown session, past rate check], 91st/92nd 429).

### 6) 429 responses: leakage / side effects
- **Verdict: No leakage; no session/DB side effects on 429.**
- Evidence: session limiter returns before `sid` mint / DB insert (`booking.py:194-206`). Progress limiter returns before range validation / DB read-write (`booking.py:232-239`). Response is fixed JSON `{"error": "rate limited"}` with no cookies/token/session id.
- Tests: `test_session_429_creates_no_session_rows` (20 created, 21st 429, DB count stays 20); `test_progress_429_has_no_db_side_effect` (row identical before vs after 429); `test_429_response_shape_no_leak` (exact JSON, no set-cookie, no session/token strings).

## Validation
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n2_ratelimit_probe.py --no-header -p no:warnings` => `11 passed in 21.99s`
- (Test fixture sets `BOOK_VIDEO_*` env + `booking.MEDIA_DIR` to satisfy media-config gate so requests reach rate limiter; no product change.)

## Summary / notable risks (report-only)
- **No XFF trust in app**; real client-IP correctness depends entirely on deployment proxy/uvicorn config (unverified in repo) — misconfig collapses all clients into one rate bucket.
- **Fixed-window double-burst** at boundary (2x cap).
- **`_BOOK_RATE` unbounded** (no eviction) — memory growth under distributed flood.
- Caps exact; 429 path is side-effect-free and non-leaky.
