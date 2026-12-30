# n1 video-gate adversarial verification (OC-6)

**Lane:** `docs/coordination/lanes/n1-06.md` (`origin/master`)
**Branch:** `oc/videogate-adv` @ `df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d`
**Scope (verify-only, no fixes):** `/book` video-coverage gating (`app/fleetscore/booking.py`, `app/fleetscore/static/book.js`, `app/fleetscore/static/book.html`)
**Tests added:** `tests/test_videogate_adv.py` (27 tests, synthetic fixtures only)

## How the gate works (evidence)

- `POST /book/api/session` (`booking.py:159-191`) issues a random session bound to current `BOOK_VIDEO_VERSION` + duration; 503 when media config missing.
- `POST /book/api/progress` (`booking.py:194-233`) accepts `{session, ranges, ended}` only (extra keys rejected). It validates ranges (`validate_ranges`, 134-156: list<=200, each [s,e] numeric, `0 <= s < e`, `e-s <= MAX_RANGE_SPAN` 30s, `e <= duration+END_TOLERANCE`), merges (`merge_ranges`, 119-131, eps 0.25), and marks complete only when `coverage_complete(merged,duration) AND ended==True` (`214-218`). `coverage_complete` (`143-152`) requires ONE contiguous merged span with `start <= 0.25` and `end >= duration-1.5`. On complete it mints a 32-byte urlsafe auth token (sha256 stored) bound to session+video_version, TTL 1800s.
- Gated endpoints (`/book/api/slots`, `/book/api/book`, `/book/api/phone`) require `valid_authorization` (`236-253`), which rejects unknown/expired tokens and tokens whose `video_version` != current media version. Provider/phone are config-gated and return honest unavailable (503/404), never fake slots/number.
- Client (`static/book.js`) reports played ranges on pause/seek/timeupdate/ended and only unlocks UI when server returns `authorization`; hidden tab pauses capture. It is honest-but-trivially-bypassable client logic (server is the authority it talks to).

## Attacks exercised (all in `tests/test_videogate_adv.py`)

| Attack | Result | Evidence |
|---|---|---|
| Seek jump to end only (`[[18.5,20]] ended`) | BLOCKED | `test_seek_jump_to_end_only_denied` -> complete false, no auth |
| Tiny-start + jump-to-end (big gap) | BLOCKED | `test_seek_jump_to_end_plus_tiny_start_still_gapped` |
| Mid-video forward gap (1s hole) | BLOCKED | `test_seek_forward_gap_mid_video_denied` |
| Replay inflation (same 5s segment x20) | BLOCKED (no inflation) | `test_replay_same_range_inflation_does_not_complete` coverage <=5.0 |
| Overlapping replay merge | BLOCKED / no double-count | `test_replay_overlapping_ranges_merge_not_double_count` |
| Fabricated full coverage, single POST, no playback | **BYPASS (auth issued)** | `test_fabricated_full_coverage_single_post_unlocks_without_real_playback` |
| Fabricated contiguous chunks, no playback | **BYPASS (auth issued)** | `test_fabricated_chunked_coverage_unlocks_without_real_playback` |
| Fabricated auth used on gated endpoint | **BYPASS impact** (auth accepted; slots returns 503 not 403) | `test_fabricated_coverage_then_auth_grants_slots_endpoint` |
| Fabricated single range > MAX_RANGE_SPAN (31s) | BLOCKED (400) | `test_fabricated_range_exceeding_max_span_rejected` |
| Fabricated out-of-bounds end | BLOCKED (400) | `test_fabricated_out_of_bounds_range_rejected` |
| Threshold start == 0.25 (epsilon) | accepted | `test_boundary_start_just_inside_epsilon_accepted` |
| Threshold start == 0.26 | BLOCKED | `test_boundary_start_just_outside_epsilon_denied` |
| Threshold end == duration-1.5 | accepted | `test_boundary_end_just_inside_tolerance_accepted` |
| Threshold end == duration-1.6 | BLOCKED | `test_boundary_end_just_outside_tolerance_denied` |
| Perfect coverage but `ended=false` | BLOCKED | `test_boundary_not_ended_flag_blocks_completion` |
| Zero-length range `[5,5]` | BLOCKED (400) | `test_boundary_zero_length_range_rejected` |
| Session split (half in A, half in B) | BLOCKED | `test_session_splitting_cannot_combine_coverage_across_sessions` |
| Auth from A does not complete B | BLOCKED (B stays incomplete) | `test_session_splitting_auth_from_one_session_not_transferable_to_other` |
| New session empty after other completes | BLOCKED | `test_second_session_cannot_reuse_completed_ranges_by_reference` |
| Concurrent sessions same viewer independent | confirmed independent | `test_concurrent_sessions_same_viewer_each_independent` |
| Concurrent sessions farm multiple auths | **BYPASS (multi-auth farming)** | `test_concurrent_sessions_same_viewer_can_farm_multiple_auths` (3 distinct tokens, all accepted) |
| Unlock with empty ranges + ended | BLOCKED | `test_unlock_without_coverage_empty_ranges_denied` |
| Unlock with no ended flag | BLOCKED | `test_unlock_without_coverage_no_ended_denied` |
| Unknown session | BLOCKED (403) | `test_unlock_without_coverage_unknown_session_denied` |
| Forged auth token | BLOCKED (403) | `test_unlock_without_coverage_forged_auth_denied` |
| Malformed JSON body | BLOCKED (400) | `test_unlock_without_coverage_malformed_body_rejected` |
| Extra keys incl. `"complete":true` | BLOCKED (400) | `test_unlock_without_coverage_extra_keys_rejected` |

## Bypasses / weaknesses (report-only)

1. **Fabricated coverage unlocks without real playback (HIGH, gate bypass).** Repro:
   - `POST /book/api/session {}` -> get `session`.
   - `POST /book/api/progress {"session":"<id>","ranges":[[0.0,<duration>]],"ended":true}` -> returns `{"coverage":<duration>,"complete":true,"authorization":"<token>","expiresIn":1800}`.
   - `POST /book/api/slots {"authorization":"<token>","timezone":"America/Chicago"}` -> `503 provider not configured` (NOT 403) proving auth is accepted.
   Root cause: server trusts client-reported ranges as proof of watch; there is no server-side playback clock, no range-ingest rate/tempo check vs wall time, no signed/media-position proof. `validate_ranges` only checks shape/bounds and per-range max span (30s) (`booking.py:134-156`); a single range == full duration is rejected only when >30s, so for the configured 20s test (and any duration <=30s) one POST suffices. For longer videos, N contiguous <=30s chunks in one POST also suffice.
2. **No per-viewer/session rate or identity binding enables auth farming (MED).** Repro: create N sessions and POST fabricated full coverage for each -> N distinct valid auth tokens, all accepted by gated endpoints. No IP/viewer fingerprint, no cap, no single-use/consume-on-booking of auth (`book_auth.used_for_booking` exists in schema at 76-84 but is never set/checked). A scripted client can mint tokens freely.
3. **`ended` is a client-asserted flag (LOW, by-design per spec but forgeable).** Completion requires `ended==True` (`booking.py:214`) but the flag is caller-controlled; combined with fabricated ranges it is trivial to satisfy. (Spec states "never ended alone" - enforced - but ended is not server-observed.)

## Not reproduced / mitigated

- Seek/gap manipulation, replay inflation, range overlap inflation: blocked by contiguous-merged-span requirement.
- Out-of-bounds/negative/zero-length/non-numeric/malformed/oversize range payloads: rejected 400.
- Unknown/expired/forged session or auth: 403.
- Video version replacement invalidates in-flight sessions (409) and issued auths (403).
- Extra JSON keys rejected (prevents `"complete":true` smuggling).
- Slots/phone/book honestly unavailable when unconfigured; phone/booking require auth.

## Validation

- `python -m pytest -q tests/test_videogate_adv.py --no-header -p no:warnings` -> `27 passed`.
- `python -m pytest -q tests/test_book_gate.py tests/test_videogate_adv.py --no-header -p no:warnings` -> `53 passed`.
- Full-suite `-x` run was started but is long-running in this env; lane-required new/related tests pass. No product code changed.
