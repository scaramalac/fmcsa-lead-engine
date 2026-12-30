# Lane n6-10-pdf3 — PDF engine adversarial round 3 (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-10-pdf3-<your-worker-id>.

Post-QR adversarial probe of the report pipeline: token forgery/replay/expiry, cross-session access, workspace branding isolation, QR payload injection, template selection edge cases, concurrent generation isolation. tests/test_n6_pdf.py + docs/coordination/findings/n6-10-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master. Your tests MUST execute the real system code — vacuous tests that only exercise library primitives or print PASS are rejected on sight.
