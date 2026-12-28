# QWEN-067 — operator weekly-summary correctness proofs
worker: OC-3 — branch qwen/qwen-067-weekly-summary-tests — base 7f5fb1bec46e99e749278542c48c619704005d9f
allowed: tests/test_weekly_summary.py ONLY

The operator reads weekly/period analytics summaries. Read app/ses.py period_stats + analytics_trend + the weekly breakdown endpoints; pin ACTUAL behavior: (1) weekly buckets align to correct week boundaries in the business timezone (not UTC-naive); (2) sums across buckets exactly equal the unbucketed totals for the same window (conservation proof); (3) empty windows render zero rows honestly not errors; (4) workspace-scoped counts never include foreign rows (synthetic two-workspace fixture); (5) reply-rate denominators — zero-sent windows never divide-by-zero. Synthetic only, full suite green, draft PR, real output.
