# n2-03 findings — booking_url /book-path guard adversarial probe (OC-13)

Lane: `n2-03` (round n2) · Branch `oc/n2-bookguard` @ `3946238` · Verify-only, report only, no fixes.
Target: `save_pdf_settings` booking_url enforcement in `app/cyber2027_api.py:726-730`,
plus the adjacent surfaces it disagrees with (env fallback `load_branding`, QR encoder,
render-time defense in `engine.py:155`).

The guard, verbatim:

```python
if field == "booking_url" and v:
    from urllib.parse import urlparse as _up
    path = _up(v).path.rstrip("/")
    if path != "/book":
        raise HTTPException(status_code=422, detail="booking_url must point at the video-first /book page")
```

Preceded by a shared `https://` prefix check for `booking_url`/`score_url`/`website` (line 722).

## Probe verdicts (each pinned by `tests/test_n2_bookguard_probe.py`, 10/10 passing)

| # | Attempt | Observed verdict | Should it pass? |
|---|---------|------------------|-----------------|
| 1 | `/BOOK`, `/Book`, `/bOoK` | **rejected 422** | Correct — app routes are case-sensitive; `/BOOK` would 404 on this origin anyway. |
| 2 | `//book` | **rejected 422** | Correct. |
| 2 | `/book/` | **accepted** | Correct — trailing slash stripped by design; `/book/` route exists. |
| 2 | `/book/../admin` | **rejected 422** | Correct and conservative — browsers normalize dot-segments on navigate (would land on `/admin`), guard refuses raw. |
| 2 | `/%62ook` (hex `b`) | **rejected 422** | Correct direction — server may percent-decode to `/book`; rejecting the encoded form is the safe side. |
| 2 | `/book.evil` | **rejected 422** | Correct. |
| 2 | **`/book;x`** (path params) | **ACCEPTED — bypass** | **No.** See F1. |
| 3 | `https://evil.com/book` (wrong host) | **accepted** | By design for integrators (existing tests pin third-party hosts); residual risk is operator-error / compromised campaign_manager, see F3. |
| 3 | **`https://trusted.com@evil.com/book`** (userinfo) | **ACCEPTED — bypass** | **No.** See F2. |
| 4 | `/book?next=javascript:alert(1)` | **accepted** | Yes — href scheme is pinned `https://`, so `javascript:` inside a query value is inert data. See F4. |
| 4 | `/book#fragment`, `/book?` | **accepted** | Yes — fragment/query are not path. |
| 5 | `score_url = https://evil.com/phish` | **accepted** (no path guard) | Arguably no — see F5. `website` free-form is by design. |
| 6 | env `PDF_BOOKING_URL=https://evil.com/anything` | **accepted by `load_branding`** (no `/book` check) | Asymmetry — see F6. |

## Findings (ranked)

### F1 (P1) — path-params URL slips past the path check
`urlparse()` splits `;params` off the last path segment, so
`urlparse("https://h/book;x").path == "/book"` and the guard accepts a URL whose
real path is `/book;x`. The stored CTA therefore does **not** point at exactly
`/book`: on this app Starlette would 404 it; other servers (servlet-style) may
strip `;...` and serve `/book` anyway; an attacker host controls what
`/book;x` returns regardless. The guard's stated contract ("must point at the
video-first /book page") is not upheld for this class.
Test: `test_probe2_path_params_bypass`.

### F2 (P1) — userinfo confusion accepted by settings API, rejected by env + QR
`https://trusted.com@evil.com/book` passes `save_pdf_settings` (path is `/book`,
no `@` check) — browsers navigate to **evil.com**, not trusted.com. The same
string is dropped by `load_branding` (`"@" in val -> continue`,
`snapshots.py:145`) and by the QR encoder (`qr.py:10`), so the three surfaces
disagree: the PDF text-link annotation carries the phishing URL while the QR
(sensibly) refuses it. `engine.py:155` render defense checks scheme only and
lets it through.
Test: `test_probe3_userinfo_confusion_accepted`, `test_probe6_env_and_settings_disagree_on_userinfo`.

### F3 (P2) — no host check: wrong-host `/book` accepted (accepted risk, documented)
`https://evil.com/book` passes. This is **not** an unauthenticated attack: the
POST endpoint requires the `campaign_manager` role (`cyber2027_api.py:789`).
Risk classes: (a) operator error — misconfigured CTA; (b) compromised
campaign_manager account pointing the CTA + QR at any host's `/book`. A host
allowlist would break the integrator use case that existing tests explicitly
pin (`https://portal.truck-provider.com/book` must be accepted), so this is
documented as accepted risk rather than a defect.
Test: `test_probe3_wrong_host_accepted`.

### F4 (P3) — query/fragment pass through (no exploit found)
`/book?next=javascript:...` and `/book#frag` are accepted. Not a
script-execution vector: the `https://` prefix check pins the href scheme, and a
`javascript:` string inside a query value is never interpreted as a scheme.
Residual risk only if the `/book` page itself reflects query params into HTML —
that is the booking page's concern, outside this guard's scope.
Test: `test_probe4_query_and_fragment_pass`.

### F5 (P2) — `score_url` is the same CTA class but has no path guard
`score_url` gets only the `https://` check: `https://evil.com/phish` is accepted
as `score_url` while the identical URL as `booking_url` is 422. `score_url` is
the report's "view your score" CTA (rendered as a link annotation at
`engine.py:761-767`), so it carries the same abuse potential as `booking_url`
had before its guard. Whether it deserves an analogous `/score`-path rule is a
design call (report-only here). `website` is intentionally free-form — a company
homepage cannot be path-constrained; no guard needed.
Test: `test_probe5_score_url_website_have_no_path_guard`.

### F6 (P2) — three-layer validation matrix is asymmetric

| Rule | settings API (`save_pdf_settings`) | env fallback (`load_branding`) | render (`engine.py:155`) |
|------|------------------------------------|--------------------------------|---------------------------|
| `https://` scheme | yes | yes | yes (case-insensitive) |
| `/book` path | **yes** (booking only) | **no** | no |
| no `@` userinfo | **no** | **yes** | no |
| length cap | 500 (generic) / 300 (env) | 300 (urls) | 300 |

Consequences, both directions proven by tests:
- env can inject a wrong-path booking CTA (`https://evil.com/anything`) that the
  settings API would refuse — it flows into PDF links + QR (env is deploy-time
  infra-controlled, so exposure is lower than the API surface, but the guard's
  guarantee does not hold end-to-end);
- settings API can store a userinfo URL that env and QR both refuse (F2).

Operator settings override env (`snapshots.py:151`), so a correct operator
config masks the env hole but never closes it for deployments without one.
Tests: `test_probe6_env_fallback_has_no_book_path_guard`,
`test_probe6_render_layer_only_enforces_scheme`.

## Validation

```
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n2_bookguard_probe.py --no-header -p no:warnings
..........
10 passed in 5.66s
```

Host adjustments (env-only, same as previous lanes): `PATH` += Git `usr\bin`,
`TZ=UTC`.

## Hard blocker

None — lane fully executed. No files outside the lane's allowed set were touched;
nothing was fixed (verify-only).
