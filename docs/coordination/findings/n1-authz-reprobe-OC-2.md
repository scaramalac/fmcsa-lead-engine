# n1-02 PDF Authorization Re-probe (OC-2)

**Scope:** `oc/pdf-authz-reprobe` @ `df2ef4f` (origin/master snapshot per lane card). Target: `/score/api/report`, `/score/api/sample-report`, `app/fleetscore/pdfreport/snapshots.py`, `engine.py`. Synthetic fixtures only. No fixes.

## Tests written
`tests/test_pdf_authz_reprobe.py` (18 tests, all passing) covering: forged tokens (random/truncated/extended/mutated char/non-urlsafe/empty/missing), expired replay, cross-session token use, unknown-vs-expired oracle, per-token boundary (10 ok, 11th 429) and limit+1 with different token, global boundary, invalid-token non-allocation in limiter, cache-control/security headers, Content-Disposition CRLF/quote/slash sanitization.

## Attacks that SUCCEEDED (findings)

### F1 — Token is bearer/replayable across sessions (Medium)
- **Repro:** obtain a valid report token; request `/score/api/report?token=...` from a different client/session. Succeeds (200 + PDF) within TTL and rate limit.
- **Evidence:** `test_cross_session_token_use_behavior` passes (200). `load_snapshot()` only checks hash+expiry; no binding to session/client/receipt owner, no consume-on-use.
- **Impact:** leaked token (logs/history/referrer/proxy) grants any holder report access until 30-min TTL.
- **Fix:** bind token to assessment session/owner or make one-time consume; avoid query-string tokens.

### F2 — Token replayable until TTL (not single-use) (Low/Medium)
- **Repro:** same valid token can be downloaded repeatedly (up to per-token limit) until expiry.
- **Evidence:** per-token limiter allows 10/10min (`test_per_token_rate_limit_boundary` shows 10x200 then 429); snapshot not deleted on read.
- **Impact:** enlarges leak window.
- **Fix:** atomic consume-on-first-successful-render/download.

### F3 — Global rate limit is process-local and racey (Low/Operational)
- **Repro (code):** `_RATE_GLOBAL`/`_RATE_TOKEN` are in-memory globals with no lock; state resets per process.
- **Impact:** multi-worker bypass; concurrent interleaving at boundary.
- **Fix:** shared SQLite/central limiter with atomic counters.

### F4 — Invalid short tokens bypass per-token limiter keying but still hit endpoint (Low)
- **Repro:** many short/invalid tokens return 403 and create no `_RATE_TOKEN` entry (`test_invalid_token_shape_not_counted_in_token_rate_state`).
- **Impact:** attacker can spray invalid tokens without per-token bucket growth; global limiter still applies (partial mitigation). Also confirms invalid-shape path is cheap but observable.
- **Fix:** acceptable as-is given global cap; consider uniform cheap reject + global count before DB lookup.

### F5 — Sample report served without rate limit but is cached after first render (Informational)
- **Repro (code):** first GET renders PDF; subsequent GETs return cached bytes with no throttle.
- **Impact:** first-hit CPU cost unauthenticated; cached path low risk.
- **Fix:** keep cached/static artifact; optionally add lightweight global throttle.

## Attacks that DID NOT succeed
- Forged random/truncated/extended/mutated-char/empty/missing tokens => 403.
- Expired token replay => 403 (same generic message as unknown).
- Unknown-vs-expired oracle: same status and same error string (`report access expired or unknown — run the check again`).
- Content-Disposition CRLF injection: CR/LF did not create response-header split (`\r\n` absent from headers/raw headers); filename sanitized.
- Quote/backslash/angle-bracket filename injection: sanitized; filename quoting intact.
- Cache-control/noindex/nosniff/CSP present on successful PDF response.
- Client-controlled score/findings: no route accepts them for report rendering (token resolves server-stored snapshot only).

## Validation
`AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_pdf_authz_reprobe.py --no-header -p no:warnings` => `18 passed`.

Note: full-suite `-x` not completed in this session due time; lane-required new tests pass.
