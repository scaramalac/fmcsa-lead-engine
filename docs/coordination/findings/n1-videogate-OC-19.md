# n1-06 findings — video-gate adversarial verification (OC-19)

**Verdict: the gate is bypassable by any scripted client. It proves a client can
*assert* watched ranges, not that anyone watched anything.**
All repros below are executable as the named tests in
`tests/test_videogate_adv.py` (branch `oc/videogate-adv-b`, base `df2ef4f`).
Implementation: `app/fleetscore/booking.py`; honest client: `app/fleetscore/static/book.js`.
No production code was modified (verify-only lane). Synthetic fixtures only.
TestClient harness unless stated: temp `SCORE_DB`, synthetic 20.0s `clip.mp4`,
`CALLRAIL_TRACKING_NUMBER` set so phone 200 = gate passed + number disclosed,
403 = denied, slots 503 = gate passed but Calendly unconfigured.

## Bypasses (all reproduced)

### B1 — CRITICAL: fabricated full coverage in a single POST mints authorization; no playback, no timing check exists
- Evidence: progress accepts any client-reported ranges passing shape checks
  (`booking.py:200-202,214`); `MAX_SPEED = 2.5` (`:35`) is **defined once and never
  referenced anywhere**; the session `created` column (`:55`) is never compared to
  elapsed time; media is never fetched server-side. The honest JS segmenter
  (`book.js:19-80`) is purely advisory — nothing forces its use.
- Repro (`test_bypass_fabricated_full_coverage_single_post_no_playback`):
  `POST /book/api/session {}` → immediately
  `POST /book/api/progress {"session": sid, "ranges": [[0,10],[10,20]], "ended": true}`
  → `authorization` issued → `POST /book/api/phone` → 200 + number.
  Video was never requested, let alone played.

### B9 — HIGH: issued tokens survive removal/breakage of the video configuration
- Evidence: `valid_authorization` skips the version check when media config is
  absent (`booking.py:247` `if media is not None and ...`); `/book/api/phone`
  (`:354-370`) never consults media config.
- Repro (`test_bypass_token_survives_media_removal`): complete → token works (200) →
  unset `BOOK_VIDEO_VERSION/DURATION/FILE` (`load_media_config() is None`) →
  phone with old token still **200 + number disclosed**. (Control that holds:
  changing version to a *new* valid config does invalidate — `test_control_version_bump_invalidates_token`.)

### B5+B6+B10 — HIGH: authorization is multi-mint, multi-use, and unlimited
- Evidence: every completing progress POST `INSERT`s a new `book_auth` row
  (`booking.py:221-227`); `used_for_booking` (`:67`) is never checked or set by
  slots/book/phone; sessions are anonymous/unlimited (`:159-183`, no rate limit).
- Repros:
  - `test_bypass_replay_completion_mints_multiple_valid_tokens` — replaying the
    completion POST yields a *second, distinct* token; both work simultaneously.
  - `test_bypass_token_reuse_never_consumed` — one token: phone ×3 → 200 each,
    slots ×2 and book ×2 → auth-passed (503), `used_for_booking` stays 0 in DB.
  - `test_bypass_unlimited_sessions_each_mint_token` — 5 fresh sessions → 5 distinct
    concurrently-valid tokens.
  - `test_concurrent_sessions_same_viewer_interleaved_both_unlock` — two interleaved
    sessions both complete independently (coverage does not leak between them).

### B11 — MEDIUM: pure bearer token, no cookie/device/session binding
- Evidence: session/progress responses set no cookie (`booking.py:175-183,220-231`);
  `valid_authorization` checks only the token hash (`:236-251`).
- Repro (`test_bypass_bearer_token_works_from_fresh_client_no_cookie`): token minted
  via one client works from a brand-new `TestClient` with no shared state — i.e.
  tokens can be handed to another person/device until expiry. (May be acceptable
  product-wise; recorded because nothing binds completion to the consuming viewer.)

### B12 — MEDIUM (defect): NaN range → HTTP 500 *after* persistence; session permanently poisoned
- Evidence: `validate_ranges` (`booking.py:138`) — every comparison is False for
  NaN, so NaN passes; merged NaN span is committed (`:215-219`) before the response
  renders `coverage=NaN`, which is not JSON-compliant (`:220-231` → `ValueError`).
- Repro (`test_defect_nan_range_500_and_poisons_session`,
  `raise_server_exceptions=False`): raw body `ranges:[[0.0, NaN]]` → **500**;
  DB `ranges_json` contains `NaN`; a subsequent legitimate full-coverage POST on
  the same session → **500 again**. Impact: self-session DoS only (attacker poisons
  own session), plus a 500-with-commit inconsistency. (`inf` is correctly rejected.)

### B8 — LOW/MEDIUM: token outlives its watch session
- Evidence: `valid_authorization` never joins `book_session` (`booking.py:236-251`).
- Repro (`test_bypass_token_outlives_session_expiry`): expire session in DB →
  progress 403, but phone with previously minted token → 200. Worst case total
  unlock window = SESSION_TTL (3600s) + AUTH_TTL (1800s) from session creation.

### B7 — LOW: DB `complete` flips back to 0, issued token unaffected
- Evidence: every progress POST rewrites `complete` from the *current* request's
  `ended` (`booking.py:213-218`); issued `book_auth` rows are never revoked.
- Repro (`test_bypass_complete_flag_flips_but_issued_token_survives`): complete →
  POST `ended:false` → response/DB `complete=false`, yet old token still unlocks phone.

### B2 — LOW: documented tolerances compose into skippable slices
- Evidence: merge bridges gaps ≤ `COVERAGE_EPS=0.25` (`booking.py:37,119`); start
  s ≤ 0.25 and end e ≥ duration−1.5 (`:152`).
- Repros: `test_bypass_epsilon_gap_skips_bridge_to_complete` — ranges
  `[0,4],[4.25,8],[8.25,12],[12.25,16],[16.25,20]` (1.0s never reported watched)
  complete; `test_bypass_start_epsilon_plus_end_tolerance` — single `[0.25,18.5]`
  completes (first 0.25s + last 1.5s unwatched).

### B3 — LOW: reported coverage can exceed video duration
- Evidence: validator allows `e ≤ duration + END_TOLERANCE` (`booking.py:138`);
  reported `coverage` is the raw merged sum (`:220`), unclamped.
- Repro (`test_bypass_overshoot_reports_coverage_above_duration`):
  `[[0,21.5]]` on a 20.0s video → `coverage: 21.5`, authorization issued.

### B4 — LOW: range endpoints are float()-coerced (strings/bools accepted)
- Evidence: `booking.py:134-136`.
- Repro (`test_bypass_numeric_string_and_bool_ranges_accepted`):
  `[["0","20"]]` over HTTP completes; `[[True,20.0]]` passes `validate_ranges`
  (True → 1.0; coverage 19.0, no completion — coercion confirmed unit-level).

### Not deterministically reproduced (code inspection only)
- **Same-session lost-update race:** progress is read-merge-write with no
  transaction/version (`booking.py:205,212,215-218`). Two truly simultaneous
  progress POSTs on one session can lose one update (availability harm to an
  honest client with two tabs flushing at once; cannot *gain* coverage). Not
  asserted in tests — flaky to force via TestClient; interleaved-sequential
  behaviour is covered by `test_concurrent_sessions_same_viewer_interleaved_both_unlock`.

## Controls verified holding (passing tests)

- `ended` must be JSON `true` — `1`, `"true"`, `null`, missing never complete
  (`booking.py:213` strict `is True`).
- Jump-to-end tail-only ranges never authorize; coverage must be one contiguous span.
- Session splitting does not pool coverage across sessions.
- No/forged/empty/non-string/oversized authorization → 403 on slots, book, phone.
- Extra progress body keys → 400 (`booking.py:192-193` whitelist).
- Replay of the same segment does not inflate unique coverage (merge collapses).
- Expired session (progress) and expired auth (gates) → 403 (DB-manipulated expiry).
- Video version bump invalidates previously issued tokens (when media config valid).
- Existing `tests/test_book_gate.py` expectations still pass unchanged.

## Threshold boundaries (exact, unit + HTTP)

| Boundary | Pass side | Fail side |
|---|---|---|
| Range span (`booking.py:36,138`) | 30.0s (duration 60 unit) | 30.01s |
| Overrun `e` (duration 20) | 21.5 | 21.51 |
| Range count (`:129`) | 200 → HTTP 200 | 201 → HTTP 400 |
| End tolerance (`:152`) | e=18.5 → complete | e=18.49 → no |
| Start epsilon (`:152`) | s=0.25 → complete | s=0.26 → no |
| Merge gap (`:119`) | gap 0.25 bridges | gap 0.26 breaks |

## Validation

- New tests: `tests/test_videogate_adv.py` (30 tests incl. parametrize) — **30 passed**.
- Full suite (card command, `-x` removed for a complete inventory after `-x`
  stopped on pre-existing failures): **1983 passed, 4 failed, 1 skipped, 6 xfailed**
  in 1119s. Host notes: this Windows box has no `python3` (Store stub, exit 9009)
  and no `grep` on PATH, so validation ran `python` 3.14.5 with temp PATH shims
  (`python3`→python, Git's `usr/bin/grep.exe`) — environment only, no repo changes.
  Without the grep shim, `-x` stops at `test_adversarial.py::test_auth04_no_reset_tokens_exist`
  (`FileNotFoundError` spawning `grep`; informational assert, pre-existing).
- The 4 full-suite failures are **pre-existing and unrelated** (reproduced identically
  with `tests/test_videogate_adv.py` ignored; `git diff HEAD` is empty):
  `test_audience_fill.py::test_auto_fill_uses_warmup_effective_capacity` and
  `test_workspace_readiness.py::test_warming_sender_shows_effective_capacity`
  (warmup-effective capacity expects 8/day, host computes 12/day — date/TZ-sensitive
  ramp math), and `test_fleetscore_gate.py::Gate::test_concurrent_single_use` /
  `::test_expiration_before_contact` (`PermissionError [WinError 32]` unlinking a
  tmp `guard.db` still held by an async task — Windows cleanup race).

## Suggested fix directions (report-only; nothing changed here)

1. Server-side elapsed-time floor: require `now - created ≥ (duration-1.5)/MAX_SPEED`
   before completion can mint (wire up the unused `MAX_SPEED`), or continuous
   heartbeat accounting with per-report wall-clock deltas.
2. Single-use/single-live authorization: revoke prior tokens for the session on
   re-mint; set+check `used_for_booking`.
3. Fail closed when `load_media_config()` is None in `valid_authorization`.
4. Reject non-finite/non-numeric-string/bool range endpoints (`math.isfinite`,
   strict `isinstance((int,float)) and not bool`); clamp reported coverage to duration.
5. Optional: bind token to session expiry (cap auth expiry at session expiry/revoke on flip).
