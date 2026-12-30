# PDF Report Authorization Red-Team (pdf-redteam-auth-qwen)

**Reviewed:** `origin/devin/pdf-report-engine` @ `9a6a64d` (target code present here; not on `origin/master`). Scope: `app/fleetscore/pdfreport/snapshots.py`, `app/fleetscore/pdfreport/engine.py`, `/score/api/report` + `/score/api/sample-report` in `app/fleetscore/routes.py`. No production touched, no existing tests weakened.

## Method / attempts

- Static review of token issuance/lookup, expiry, rate limiting, filename/header construction, PDF rendering inputs, and domain validation (`policy.domain_name`).
- Local synthetic harness against extracted `snapshots.py` logic (temp SQLite only, no network/prod) for token length/unknown/expiry/replay behavior.
- Checked for any client-controlled score/findings input path; checked response header construction and domain sanitization.

## Findings

### 1) Report token replayable within TTL (not single-use) — Low
- **Evidence:** `load_snapshot()` (`snapshots.py:66-90`) checks hash+expiry but never consumes/deletes; route allows 10/10min per token (`routes.py:337-349`).
- **Repro (confirmed, synthetic):** store snapshot -> load same token twice before expiry => both return snapshot.
- **Impact:** leaked token (logs/history/referrer) grants repeated access until 30-min TTL.
- **Fix:** atomic consume (`DELETE ... RETURNING`/transactional select+delete) or consumed flag; if replay intended, document as bearer token.

### 2) Raw token used as rate-limit key before shape validation — Medium (resource exhaustion)
- **Evidence:** `report_pdf()` calls `_token_rate_ok(token)` before `load_snapshot()` (`routes.py:360-365`); limiter stores raw token keys (`routes.py:337-349`); `load_snapshot()` only rejects length <20/>200 later.
- **Repro (code-confirmed):** many unique long tokens (<=200 chars) create unbounded-growth pressure/eviction churn (`pop first 1000` arbitrary when >5000); per-process only.
- **Impact:** memory/limiter degradation under adversarial traffic.
- **Fix:** validate token shape/length/charset before keying; key by SHA-256 hash; deterministic expiry eviction.

### 3) In-memory rate limits are per-process and racey — Low/Operational
- **Evidence:** `_RATE_TOKEN`/`_RATE_GLOBAL` globals, no lock, coarse eviction (`routes.py:321-349`).
- **Impact:** bypass in multi-worker deploy; concurrent interleaving possible.
- **Fix:** enforce in shared SQLite/central limiter; add lock if in-memory.

### 4) `/score/api/sample-report` lacks rate limiting — Medium (DoS)
- **Evidence:** sample route builds full ReportLab PDF per GET with no throttle (`routes.py:427-465`); report route is throttled.
- **Impact:** CPU exhaustion on shared executor.
- **Fix:** reuse global/per-client limiter or serve prebuilt static/cached sample bytes.

### 5) Report/sample routes skip host/origin enforcement used elsewhere — Low
- **Evidence:** `prepare/check` enforce host/origin (`routes.py`); `report_pdf`/`sample_report` do not.
- **Impact:** defense-in-depth gap; token still unguessable, but leaked-token misuse easier across hosts.
- **Fix:** apply same `_host_ok`/origin policy consistently.

### 6) Token passed in query string — Informational/Medium
- **Evidence:** `token` query param (`routes.py:352`).
- **Impact:** exposure via logs/history/referrers/proxies.
- **Fix:** POST-minted download flow or path token with log redaction.

### 7) Domain/Content-Disposition/PDF injection attempts — Not exploitable (confirmed)
- **Tried (reasoned/code):** CRLF, quotes, backslashes, `<>`, unicode, long domains.
- **Why blocked:** domain validated by `policy.domain_name()` (ASCII, strict labels/PSL/eTLD+1, length <=251) before scoring; filename rebuilt with `re.sub(r"[^A-Za-z0-9.-]+","_", snap["domain"])[:80]` and quoted (`routes.py:381-390`); PDF text escaped via `esc()` (`engine.py:41-45`).
- **Residual:** `store_snapshot()` trusts caller; add defensive revalidation.

### 8) Token forgery/guess/expiry/bounds — Not exploitable (confirmed, synthetic)
- **Tried:** missing/empty/wrong token, lengths 19/20/201, expired row.
- **Result:** rejected/None/403 path. Token is `secrets.token_urlsafe(32)` (256-bit), stored as SHA-256 hash; lookup by hash equality, no raw-token compare.

### 9) Client-supplied scores/findings — Not exploitable (confirmed)
- **Tried:** reviewed routes for score/findings inputs; only token accepted for report, fixed synthetic rows for sample.
- **Result:** no input path to render attacker-controlled assessment content; POST `/score/api/report` not implemented.

## Notes
- No race-proof consume means concurrent valid-token downloads can both succeed before expiry (ties to Finding 1).
- No failing test added because issues are design/defense-in-depth/rate-limit gaps; existing API tests pass on this branch for targeted suite.
