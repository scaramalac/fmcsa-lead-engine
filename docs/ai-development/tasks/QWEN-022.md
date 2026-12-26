# QWEN-022 — regression tests: bot-open filtering accuracy

owner: OC-3
base_sha: 1a9f1fd1ac234664cb0a2ca011361cae299d5e0a
branch: qwen/qwen-022-botopen-tests
allowed files: tests/test_botopen_analytics.py (new file ONLY)

## Context
Your lane: analytics accuracy. Bot-open filtering (shipped earlier) marks machine opens
(bot_open=1) so hot-lead analytics reflect humans. If the filter misfires, the call list
and funnel analytics lie. Read the analytics queries in app/outreach.py + app/ses.py for
how bot_open is set (tracking pixel logic) and consumed.

## Implement
tests/test_botopen_analytics.py — synthetic:
1. A dot with 3 bot opens + 0 human opens must NOT appear as a hot lead
   (the notifications/hot-lead query or its underlying logic).
2. Same dot + 1 human open DOES appear with correct count (humans only).
3. Mixed: open counts in analytics count human opens only.
4. The bot/heuristic classification itself: document what marks bot_open=1
   (user-agent? timing?) with one positive and one negative case per the implementation.
Pin permissive sending_policy if touching dispatch. Deterministic, no network.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_botopen_analytics.py --no-header -p no:warnings
then full suite. Paste real output.
