# Lane n6-02-posguard — Positive-path collateral probe (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-02-posguard-<your-worker-id>.

The squashed matching pass broadened negative detection. Quantify collateral: generate realistic business replies (interested, questions, objections that are NOT opt-outs, 'stop by our office' phrasing, industry jargon) and measure false-suppression rate. Also verify positive replies never get suppressed through any normalization path. tests/test_n6_posguard.py + docs/coordination/findings/n6-02-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
