# Task QWEN-002 — Unit tests for clock helpers

| field | value |
|---|---|
| Task ID | QWEN-002 |
| Branch | `qwen/qwen-002-clock-utils-tests` |
| Base commit SHA | `82dec36a20af06cd6ecbc27d2d80a49316589a53` |
| Files allowed to CREATE | `tests/test_clock_utils.py` |
| Files allowed to MODIFY | none |
| Files prohibited | everything else — `app/ses.py` may NOT be modified even if you find a bug (report it in the PR description instead) |

## Implementation instructions

Write pytest unit tests for the business-timezone clock helpers in `app/ses.py`:

1. `ct_midnight_utc()` (line ~11039 at base — verify, line numbers drift): returns a UTC
   ISO timestamp string. Cover:
   - the returned value, when interpreted as UTC and converted to America/Chicago, has
     time exactly 00:00:00 — the boundary is Chicago-local midnight, not host-local
   - the result is host-timezone-independent: the test itself must not depend on the
     machine timezone (do not monkeypatch tzset — assert properties, not wall-clock)
   - calling it twice in a row gives non-decreasing results
2. `business_day_bounds_utc(ref=None)` (line ~1331 — verify): returns the day bounds.
   Cover:
   - for a fixed reference datetime in the middle of a Chicago day, both bounds are on
     the SAME Chicago calendar date and exactly 24h apart (or 23/25 on DST transitions —
     assert start < end and the start is midnight Chicago)
   - inclusive-start exclusive-end: the end of one day equals the start of the next
   - pass references across both US DST transition dates in 2026 (Mar 8 spring-forward,
     Nov 1 fall-back) and assert no crash plus correct Chicago-midnight alignment

## Acceptance criteria

- validation command output pasted in the PR, all tests pass, zero warnings suppressed
- tests assert behavioral properties (Chicago-midnight alignment), not hardcoded UTC
  timestamps that only pass in one timezone
- no mocking of the functions under test themselves

## Validation command

```
python -m pytest -q tests/test_clock_utils.py --no-header -p no:warnings
```
