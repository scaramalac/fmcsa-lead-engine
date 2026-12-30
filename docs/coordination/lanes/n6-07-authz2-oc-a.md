# Lane n6-07-authz2 — Operator API authorization probe round 2 (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-07-authz2-<your-worker-id>.

Probe workspace isolation and authorization enforcement across operator-facing API endpoints: cross-workspace reads/writes, IDOR on ids, membership edge cases (empty email, case variants), privilege escalation via role manipulation, unauthenticated access to every endpoint. tests/test_n6_authz.py + docs/coordination/findings/n6-07-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master. Your tests MUST execute the real system code — vacuous tests that only exercise library primitives or print PASS are rejected on sight.
