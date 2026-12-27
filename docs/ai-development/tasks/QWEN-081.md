# QWEN-081 — sender warmup ramp-math edge proofs
worker: OC-4 — branch qwen/qwen-081-warmup-edge-tests — base ff4a03ef5901a4414033e4d9fd862f712593604c
allowed: tests/test_warmup_edge_cases.py ONLY
Pin ACTUAL warmup capacity math beyond your conformance suite: (1) ramp boundaries — day 0/1/exactly-at-cap/one-over-cap exact; (2) warmup-disabled senders never cap; (3) multiple senders in one workspace share or isolate capacity — prove which; (4) capacity at send-decision time vs display time consistency. IMPORTANT: pin clock_override in fixtures — YOUR tests must never depend on wall time (the pre-existing wall-clock failures are a documented separate class, not yours). Synthetic fixtures, draft PR, real output.
