# QWEN-083 — suppression edge proofs
worker: OC-1 — branch qwen/qwen-083-suppression-edge-cases-tests — base b436f6fb2ce9f9a6b09d83e6521d4c3b44c974ad
allowed: tests/test_suppression_edge_cases.py ONLY
Pin ACTUAL suppression behavior: (1) unsubscribed recipients never receive ANY campaign mail regardless of enrollment state; (2) suppression survives lead re-import; (3) do_not_contact vs suppressed vs bounced semantics never overlap; (4) suppression check happens at dispatch time not just queue time. Pin clock_override where time matters; monkeypatch recipient_valid in dispatch fixtures. Synthetic fixtures, full suite green modulo documented pre-existing wall-clock failures, draft PR, REAL output.
