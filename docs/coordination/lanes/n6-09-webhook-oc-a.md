# Lane n6-09-webhook — Webhook/SQS payload security probe (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-09-webhook-<your-worker-id>.

Probe SES webhook and SQS payload processing: forged payloads, missing fields, type confusion, giant payloads, replayed events, suppression-event handling, unsubscribe-event handling. Nothing should crash or corrupt suppression state. tests/test_n6_webhook.py + docs/coordination/findings/n6-09-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master. Your tests MUST execute the real system code — vacuous tests that only exercise library primitives or print PASS are rejected on sight.
