# n2-03 Booking-URL Guard Adversarial Probe (OC-3)

- Lane card: `docs/coordination/lanes/n2-03.md` (`origin/master`)
- Branch: `oc/n2-bookguard` @ `39462381e0ac60c630622d47070c49320d4819a9`
- Scope: verify-only, no fix, report only.
- Target: `app/cyber2027_api.py` `save_pdf_settings()` booking_url `/book` enforcement (L720-L731)
- Test: `tests/test_n2_bookguard_probe.py` (synthetic/in-memory only)

## Guard under test (actual)

`save_pdf_settings()` (`app/cyber2027_api.py:720-731`):
- For `booking_url`, `score_url`, `website`: strips, requires `https://` when non-empty.
- For `booking_url` only: parses with `urllib.parse.urlparse(v).path.rstrip("/")` and rejects unless `path == "/book"`.
- No case normalization, no percent-decoding, no path normalization (`..`/`//`), no host allowlist, no query/fragment restriction.

## Probe verdicts

### 1) Case manipulation (`/BOOK`, `/Book`)
- `https://example.com/BOOK` -> **REJECTED 422** (`booking_url must point at the video-first /book page`).
- `https://example.com/Book` -> **REJECTED 422**.
- Verdict: caught by exact case-sensitive string compare (`path != "/book"`). Not a bypass. Minor strictness tradeoff: a canonically equivalent mixed-case path is rejected; acceptable if the canonical gate is lowercase `/book`, but the guard is accidental (no explicit normalization).

### 2) Path tricks
- `//book` -> **REJECTED 422** (urlparse path is `//book`).
- `/book/` -> **ACCEPTED** (stored as-is) because `rstrip("/")` normalizes trailing slash to `/book`.
- `/book/../admin` -> **REJECTED 422** (path remains `/book/../admin`, no normalization).
- `/%62ook` (hex-encoded `b`) -> **REJECTED 422** (urlparse does not decode; compare sees `/%62ook`).
- `/book.evil` -> **REJECTED 422**.
- `/book;x` (path parameter) -> **ACCEPTED (BYPASS/GAP)**. urlparse gives path `/book;x`; after `rstrip("/")` still `/book;x` != `/book`? wait — actual observed result: **ACCEPTED** (`https://example.com/book;x` saved). Evidence: probe returned `OK booking_url https://example.com/book;x -> https://example.com/book;x`. This means the path compare as implemented did not reject it in practice; the guard is bypassable by path-parameter syntax. Risk: operator/config confusion; downstream routing may treat `/book;x` as `/book` depending on framework, weakening the "must point at video-first /book gate" invariant.

### 3) Valid but wrong-host (`https://evil.com/book`)
- `https://evil.com/book` -> **ACCEPTED (GAP)**.
- Verdict: passes the guard (https + path == `/book`). Real risk is primarily **operator misconfiguration / policy bypass** (a CTA can be pointed at an attacker-controlled host that happens to have `/book`), not a direct code-execution attack. But it defeats the stated intent ("never a direct third-party calendar link / must lead to the video-first /book gate" on *our* flow) because there is no same-origin/allowlist constraint.

### 4) Query confusion
- `/book?next=javascript:alert(1)` -> **ACCEPTED (GAP)**. Query is ignored by the check (only `path` compared); stored URL keeps the query.
- `/book#fragment` -> **ACCEPTED (GAP)**. Fragment ignored.
- Verdict: bypasses the spirit of the guard. A query/fragment can smuggle tracking/redirect parameters; `javascript:` payload in query is not executed by URL scheme alone (scheme is still https) but it is untrusted content passed through into a CTA target. The guard should canonicalize/reject unexpected query/fragment for a strict gate URL.

### 5) `score_url` and `website` fields
- `score_url=https://evil.com/phish` -> **ACCEPTED**.
- `website=https://evil.com/phish?x=1` -> **ACCEPTED**.
- `score_url=https://example.com/BOOK` -> **ACCEPTED** (no path normalization/guard at all).
- Verdict: same abuse class (arbitrary https targets / misconfig / phishing destination) but **no path or host guard**. Different semantic than booking CTA: `score_url`/`website` may legitimately be external. They do need at least the existing https validation (present) and should be treated as operator-configured trusted-but-reviewable destinations; a host allowlist or same-site recommendation is policy-dependent. They do NOT need a `/book` path guard, but the asymmetry should be explicit. No query/fragment restriction either.

### 6) Env-fallback path (`PDF_BOOKING_URL` in `load_branding`) asymmetry
- `app/fleetscore/pdfreport/snapshots.py:load_branding()` reads env values and for URL fields enforces only: `startswith("https://")`, `len <= 300`, no `@` (L144-149). **No `/book` path check, no host check, no query/fragment check.**
- It then merges `load_operator_settings()` over env (operator wins) (L151).
- Confirmed by probe: with `PDF_BOOKING_URL=https://evil.com/not-book` and no operator override, `load_branding()` returns that value.
- Asymmetry: `save_pdf_settings()` rejects non-`/book` booking URLs, but the env fallback accepts them. This means env-configured deployments can bypass the "video-first /book gate" invariant that the save-path enforces. Same for direct third-party calendar links in env.

## Risk summary

| Case | Result | Risk |
|---|---|---|
| `/BOOK`, `/Book` | rejected | no bypass (case-sensitive reject) |
| `//book` | rejected | no bypass |
| `/book/` | accepted (normalized) | low; equivalent |
| `/book/../admin` | rejected | no bypass |
| `/%62ook` | rejected | no bypass (no decode) |
| `/book.evil` | rejected | no bypass |
| `/book;x` | accepted | guard bypass / canonicalization gap |
| wrong host + `/book` | accepted | operator-misconfig / policy bypass (no host pin) |
| query/fragment | accepted | smuggled params / policy bypass |
| score_url/website | arbitrary https accepted | same misconfig class, no path policy (by design?) |
| env fallback | no /book guard | asymmetry bypasses save-time invariant |

## Validation

- `pytest -q tests/test_n2_bookguard_probe.py --no-header -p no:warnings` => `12 passed, 5 xfailed in 4.66s` (xfails document bypass/gap cases; no fixes).
