# Task QWEN-007 — P19 deliverability evidence: honest unknowns in dnsverify

| field | value |
|---|---|
| Task ID | QWEN-007 |
| Owner | OC-4 |
| Branch | `qwen/qwen-007-dns-evidence-honesty` |
| Base commit SHA | `fb4e853b8e1bbbf18ef1d6e0ce0048a3376f74f5` |
| Files allowed to MODIFY | `app/dnsverify.py` |
| Files allowed to CREATE | `tests/test_dns_evidence.py` |
| Files prohibited | everything else — in particular `app/workspace_api.py`, `static/` anything, and ALL sending logic. sending behavior must remain unchanged. |

## Background

The DNS verification layer feeds operator-facing deliverability evidence. Verified gap:
`check_domain()` already returns `error` on lookup failure, but the per-record evidence
(spf/dkim/dmarc) does not distinguish "record verified ABSENT" from "lookup FAILED — we
don't know", and evidence carries no timestamp, so staleness is invisible. An operator
reading a ✗ cannot tell "your DNS is broken" from "our query failed".

## Implementation instructions

In `app/dnsverify.py` ONLY:

1. Every evidence object (spf/dkim/dmarc) gains an `unknown` boolean — true when the
   lookup itself failed or timed out (evidence is honestly unknown), false when the query
   succeeded and the answer is definitive (whether present or absent).
2. The domain result gains `checked_at` — ISO8601 UTC timestamp of the check.
3. `ready` must never be true when any evidence is unknown.
4. Behavior for successful definitive lookups must be byte-identical in the existing
   fields — this is additive enrichment, not a refactor.
5. Use a fake/injected resolver for tests (the `resolver` parameter already exists) —
   NO real DNS queries in tests.

Tests in `tests/test_dns_evidence.py`:
- resolver that raises/timeout → spf/dkim/dmarc all `unknown: true`, `ready` false,
  `checked_at` present and parseable
- resolver returning a real SPF record → `present: true`, `unknown: false`
- resolver returning empty answer → `present: false`, `unknown: false` (definitive absence
  is NOT unknown)
- invalid domain input → honest error shape, no exception

## Acceptance criteria

- validation output pasted in PR, all pass
- full suite passes unchanged (no regressions in existing dnsverify consumers)
- sending behavior unchanged — prove by noting no sending-path file was touched

## Validation command

```
python -m pytest -q tests/test_dns_evidence.py --no-header -p no:warnings
```
