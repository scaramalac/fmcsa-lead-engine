# QWEN-026 — regression tests: per-step funnel analytics accuracy

owner: OC-1
base_sha: fe8023647690a1cc7959680141af68ff80bc5cde
branch: qwen/qwen-026-funnel-analytics-tests
allowed files: tests/test_funnel_analytics.py (new file ONLY)

## Context
Per-step funnel analytics (shipped) report per-sequence-step sends/opens/replies. If the
aggregation is wrong, operators misread which step loses people. Read the funnel/step
analytics queries in app/outreach.py or app/ses.py (search funnel, step analytics).

## Implement
tests/test_funnel_analytics.py — synthetic sent_messages rows across steps:
1. Counts per step are exact: seed known sends/opens/replies per step_order, assert the
   analytics output per step matches precisely (no off-by-one, no cross-step leakage).
2. A row with NULL step_order or step 0 (first touch) is bucketed per implementation —
   document actual behavior.
3. Rate math: open/reply rates computed against the correct denominator (sends of THAT
   step, not the campaign total).
4. Multi-workspace: analytics scoped per workspace never leak another tenant's numbers.
Pin permissive sending_policy if touching dispatch. Deterministic, no network.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_funnel_analytics.py --no-header -p no:warnings
then full suite. Paste real output.
