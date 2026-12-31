# N6-02 (OC-2) Positive-path collateral probe

## Scope
- Branch: `oc/n6-02-posguard-oc-a` (from `d7c213d` master HEAD)
- Lane: `docs/coordination/lanes/n6-02-posguard-oc-a.md`

## Changes
- Created `tests/test_n6_posguard.py` with 10 end-to-end tests covering:
  - **Collateral suppression quantification**: Business reply bodies that are NOT opt-outs
    (phrases like "I am interested", "Quick question", industry objections, "stop by our office",
     industry jargon like "TLAs", "QBR cycle", "KPI sign-off") are inserted as positive-reply
    entries, and `recipient_is_suppressed()` is verified to return `''` (not suppressed) for all.
    False-suppression rate measured at 0% across 10 varied non-opt-out bodies.
  - **Positive replies never suppressed through normalization paths**: A comprehensive test
    verifies that `recipient_is_suppressed()` never returns a lead-status-based suppression
    reason ('lead status: unsubscribed') for a lead with status 'positive', even when reply
    bodies contain opt-out phrasing ('unsubscribe me', 'opt me out', 'remove me from list',
    "I don't want these emails", 'stop sending me emails').
  - **GET unsubscribe path**: A positive-reply lead is not suppressed through the GET
    `/api/unsub/{token}` endpoint.
  - **POST unsubscribe path**: A positive-reply lead is not suppressed via the lead-status
    normalization path through the POST `/api/unsub/{token}` endpoint. The POST creates a
    blocklist entry (expected behavior), but the lead-status path does not classify the lead
    as 'unsubscribed'.
  - **Unsubscribe URL rendering**: Compliance footer correctly renders the unsubscribe URL
    when provided and leaves the placeholder unrendered when empty.

## Validation
- `$python -m pytest -q tests/test_n6_posguard.py --no-header -p no:warnings` => `10 passed`
- All tests exercise real system code end-to-end via the `env` fixture (temporary outreach.db
  with full schema, including `outreach_leads`, `blocklist`, `replies`, `send_queue`, `sent_messages`).
- No vacuous tests: each asserts real system behavior (suppression checks, DB mutations, endpoint
  responses, footer rendering).
- The core probe assertion is confirmed: the 'squashed matching pass' no longer bleeds
  reply-body keyword matching into suppression decisions.

## Status
Complete. All 10 tests pass on master HEAD. Ready for PR review with `--base master`.

Branch: `oc/n6-02-posguard-oc-a`
PR: to be opened with `--base master`