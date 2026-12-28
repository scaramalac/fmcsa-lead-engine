# QWEN-085 — idempotency-key proofs
worker: OC-7 — branch qwen/qwen-085-idempotency-integrity-tests — base b436f6fb2ce9f9a6b09d83e6521d4c3b44c974ad
allowed: tests/test_idempotency_integrity.py ONLY
Pin ACTUAL idempotency behavior: replayed request_id returns stored response without double-insert, keys expire correctly, cross-endpoint key collision impossible. Pin clock_override where time matters; monkeypatch recipient_valid in dispatch fixtures. Synthetic fixtures, full suite green modulo documented pre-existing wall-clock failures, draft PR, REAL output.
