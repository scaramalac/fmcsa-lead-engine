# n1 PDF authorization re-probe findings (OC-17)

Lane: `oc/pdf-authz-reprobe-b` (shared lane n1-02, OC-17)  
Base: `df2ef4f` (origin/master lane card ref)  
Scope: `/score/api/report` token-bound report endpoint (`app/fleetscore/routes.py`, `app/fleetscore/pdfreport/snapshots.py`)

## Tests added
- `tests/test_pdf_authz_reprobe.py` (24 tests, synthetic fixtures only)

Covers: forged tokens (random, truncated, extended, mutated signature chars), expired assessment replay, cross-session token use, enumeration/no-oracle (functional), rate-limit boundary (exactly at limit, limit+1, per-token vs global, oversized-invalid-token does not bypass global), cache-control/security header presence, content-disposition injection attempts.

## Findings (attack succeeds)

### F1 — Report token is a bearer secret: cross-session / cross-client replay succeeds within TTL (risk)
- **Severity/character:** design-level exposure (bearer token, no binding). Confidentiality impact depends on token secrecy; token leaks enable replay until expiry (30 min).
- **Evidence:** `app/fleetscore/pdfreport/snapshots.py:load_snapshot` authorizes solely by "possession of the unguessable token, within TTL" (sha256 hash lookup + expiry check; no session/user/IP/receipt binding). `app/fleetscore/routes.py:/score/api/report` serves the PDF when `load_snapshot` returns a snapshot.
- **Repro (synthetic):**
  1. Generate a valid token via `store_snapshot(...)` (or complete a real assessment).
  2. Client A: `GET /score/api/report?token=<token>` -> 200 + PDF.
  3. Client B (different session/client, no shared cookies/context), same token within TTL: `GET /score/api/report?token=<token>` -> 200 + PDF.
- **Automated repro:** `tests/test_pdf_authz_reprobe.py::test_cross_session_token_use_behavior_is_bearer` (passes = replay succeeds).
- **Notes:** This matches the stated contract in code comments, but it means any token leakage channel (logs, referrer, proxy, browser history, shared link) permits full report retrieval until TTL. No fix applied (report-only lane). Mitigations to consider (for product decision): single-use/invalidate-on-download, bind to receipt/session, shorter TTL, or audience binding.

## Attacks probed with no observed bypass
- Forged random/truncated/extended/mutated tokens -> 403 (no content leak).
- Oversized invalid tokens do not allocate per-token limiter state (`_token_rate_ok` shape guard) and do not bypass global limit.
- Expired token replay -> 403 with same generic message as unknown; response is JSON (no PDF/content-type leak).
- Unknown vs expired vs forged-shape return identical 403 error body (no existence oracle). Timing ratio not asserted (env-flaky) but code path is equivalent (sha256 + single row lookup).
- Per-token rate limit: 10/10min allowed, 11th = 429. Per-token buckets independent. Global 120/hr enforced; blocks even fresh valid tokens when exhausted.
- Success response headers: `Cache-Control: no-store, private`, `X-Robots-Tag: noindex, nofollow`, plus `_strict` headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, CSP present).
- Content-Disposition filename sanitized against CR/LF/angle-bracket/backslash/quote-breakout attempts; filename remains quoted and bounded.

## Validation
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_pdf_authz_reprobe.py` -> 24 passed (warnings: existing FastAPI/Starlette deprecations).
