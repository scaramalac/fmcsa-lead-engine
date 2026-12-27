# QWEN-084 — profitability math proofs
worker: OC-3 — branch qwen/qwen-084-profitability-math-tests — base b436f6fb2ce9f9a6b09d83e6521d4c3b44c974ad
allowed: tests/test_profitability_math.py ONLY
Pin ACTUAL profitability/cost computations: denominators never zero-divide, revenue attribution exact, per-workspace isolation. Pin clock_override where time matters; monkeypatch recipient_valid in dispatch fixtures. Synthetic fixtures, full suite green modulo documented pre-existing wall-clock failures, draft PR, REAL output.
