# QWEN-086 — deliverability probe-math proofs
worker: OC-4 — branch qwen/qwen-086-probe-math-tests — base e598ab283dd55c0b82c8a5e7534551ac03335401
allowed: tests/test_probe_math.py ONLY
Pin ACTUAL deliverability/probe computations (app/deliverability.py, app/mailprobe.py): (1) placement-rate denominators never zero-divide and partial probes count honestly; (2) domain auth-check aggregation per-domain sums match totals; (3) catchall detection logic exact on synthetic fixtures; (4) verification-state transitions honest (unknown never displayed as passed). Synthetic fixtures, pin clock where relevant, full suite green modulo documented pre-existing wall-clock failures, draft PR, real output.
