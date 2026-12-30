# Lane n6-08-scoreprobe — FleetScore scoring engine probe (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-08-scoreprobe-<your-worker-id>.

Probe the six-signal scoring engine and report snapshot pipeline: evidence fabrication paths, indeterminate-vs-zero honesty, score consistency between HTML and PDF surfaces, malformed evidence rows, duplicate findings, projection clamping. tests/test_n6_score.py + docs/coordination/findings/n6-08-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master. Your tests MUST execute the real system code — vacuous tests that only exercise library primitives or print PASS are rejected on sight.
