# N6-05 (OC-3) Unsubscribe compliance round 3

## Scope
- Branch: `oc/n6-05-unsub3-oc-a` (from `d7c213d` master HEAD)
- Lane: `docs/coordination/lanes/n6-05-unsub3-oc-a.md`

## Changes
- Created `tests/test_n6_unsub.py` with 12 end-to-end tests covering:
  - RFC 8058 one-click edge cases: compliance footer rendering, List-Unsubscribe headers
  - Plus-addressed recipient handling: `user+tag@domain` emails work with GET/POST/unsubscribe, idempotent replay, pending/processing distinction
  - Domain-wide vs per-email opt-out: global blocklist suppresses all domain emails; per-email blocklist only affects exact address; cross-workspace unsubscribe is global
  - Global blocklist upload interactions: blocklist upload suppresses matching emails; unsubscribe after upload is idempotent (single event, single blocklist entry)
  - Re-enrollment of suppressed leads: lead blocked while suppressed auto-queue; admin override (remove blocklist + change lead status) restores re-enrollability

## Validation
- `$python -m pytest -q tests/test_n6_unsub.py --no-header -p no:warnings` => `12 passed`
- All tests exercise real system code end-to-end via the `env` fixture (temporary outreach.db with full schema)
- No vacuous tests: each asserts real system behavior (suppression checks, DB mutations, header construction, endpoint responses)

## Status
Complete. All 12 tests pass on master HEAD. Ready for PR review with `--base master`.

Branch: `oc/n6-05-unsub3-oc-a`
PR: to be opened with `--base master`