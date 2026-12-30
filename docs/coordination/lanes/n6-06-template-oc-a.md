# Lane n6-06-template — Template rendering/placeholder probe (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-06-template-<your-worker-id>.

Hunt unrendered placeholder leaks in every template/step/channel, spintax edge cases, injection via lead fields (company names with braces/quotes/unicode), encoding issues in rendered output, missing postal address or unsubscribe in any composition path. tests/test_n6_template.py + docs/coordination/findings/n6-06-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
