# n2-07 FleetScore guard-chain adversarial re-probe (OC-17)

- Lane: `docs/coordination/lanes/n2-07.md` (origin/master)
- Branch: `oc/n2-scoreguard` @ `7ae6d030bc872dfa784c082bebb5de0fd05185ff` (verify-only, no product changes)
- Scope: `app/fleetscore/routes.py` (+ `app/fleetscore/policy.py` domain normalization) guard chain for `/score/api/prepare` and `/score/api/check`
- Deliverable test: `tests/test_n2_scoreguard.py`

## Probes executed (all via TestClient, real `Guard`/SQLite, Turnstile stubbed)

| Probe | Expected | Result |
|---|---|---|
| Challenge issuance + `__Host-fleet_check` cookie persistence | 200, `ok:true`, 32-hex ref, cookie set, session row | PASS |
| Wrong/missing `Origin` on prepare | 403 | PASS (wrong origin + missing origin rejected) |
| GET `/score` host enforcement (`_host_ok`) | 200 exact host, 400 wrong host | PASS (confirms `_host_ok` is page-only) |
| Bad content-type on POST | 415 | PASS |
| Malformed JSON body | 400 `Bad request.` | PASS |
| Non-object JSON body (list) | 400 `Bad request.` | PASS |
| Wrong field types / null ref / token not string | 400/403 as guarded | PASS |
| Oversized body (>16KB) | 413 | PASS |
| Consent false / wrong version / wrong type / missing | 400 `Consent required...` | PASS |
| Consent version drift on check (prepared under v1, checked as v2) | 403 denied; challenge NOT consumed (re-check with v1 succeeds) | PASS |
| One-shot challenge reuse (same challenge checked twice) | 200 then 403 `DENIED` | PASS |
| Turnstile token global replay across different challenges/domains | 200 then 403 `DENIED` (used-token digest) | PASS |
| Challenge-for-domain-A used for domain-B (domain binding) | 403 `DENIED`; A-challenge not consumed (A still works) | PASS |
| Malformed token rejected (wrong length/chars) | 403 `DENIED`; challenge not consumed | PASS |
| Malformed ref rejected | 403 `DENIED` | PASS |
| Missing session cookie on check | 403 `DENIED` | PASS |
| Turnstile verify=false | 403 `DENIED`; challenge consumed | PASS |
| Expired challenge rejected | 403 `DENIED` (TTL-forced to 0) | PASS |
| Expired limit buckets purged (no permanent lockout after window) | 429 on 11th, then 200 after window passes | PASS |
| Per-client prepare rate limit (10/600s) | 10x200 then 429 `Rate limited.` | PASS |
| Concurrent one-challenge race (20 threads, same ref/token/cookie) | exactly 1x200, 19x403, 1 used-token row | PASS |
| No domain-assessment enumeration oracle on check errors | wrong-domain, bad-token, missing-cookie, turnstile-false all -> 403 identical `{"detail":"Verification expired or unavailable. Please verify again."}` | PASS |

## Findings

**No guard-chain bypass observed** in the probed areas.

Evidence-backed observations (defense-in-depth, not bypasses):
- `POST /score/api/prepare` and `POST /score/api/check` enforce `Origin` (and content-type/shape/rate limit) but do **not** call `_host_ok`; only `GET /score` enforces exact `Host` via `_host_ok`. This matches the code as written (`guard()` is route-local) and means POSTs rely on Origin + CORS/app boundary rather than Host equality. Not an exploitable bypass in this threat model because Origin is still required/validated and cookies are `__Host-`/SameSite=Strict.
- `consentVersion` is bound into the challenge hash (`_blob`/`_challenge`) and re-checked on consume before Turnstile verification; version drift is denied and does not consume the challenge (correct fail-closed-before-consume for consent binding; atomic claim still prevents reuse).
- Turnstile token replay is blocked globally by digest in `used` table (`Guard.used`), independent of challenge, so a verified token cannot be replayed across a fresh challenge/domain.
- Domain binding is enforced by comparing request `(origin, ref, session_hash, ip_bucket, domain, consent_version)` hash to the stored challenge value under atomic `UPDATE ... WHERE used_at IS NULL AND value=? AND expires_at>=?`.
- Error surface for check failures is uniform (`DENIED`), giving no domain-assessment oracle across mismatch/missing-cookie/bad-token/verify-false cases.

## Repro

```powershell
cd C:\agent-work\oc17-reply-deep
$env:AWS_EC2_METADATA_DISABLED='true'
python -m pytest -q tests/test_n2_scoreguard.py
# 19 passed, 5 warnings in 31.65s
```

## Residual risk / not covered

- Real Cloudflare Turnstile verification was stubbed (`routes.verified` monkeypatched); network/secret-handling behavior of `verify_turnstile` itself not re-probed here.
- No live HTTP/H2 edge/proxy behavior tested (Host header normalization, TLS/SNI, CORS preflight at proxy) — only ASGI TestClient.
- No DB-fault injection beyond TTL manipulation; SQLite lock/error paths not fuzzed.
