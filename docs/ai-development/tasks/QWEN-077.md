# QWEN-077 — conversation threading correctness proofs
worker: OC-14 — branch qwen/qwen-077-threading-tests — base db11efc22b9f5826f9d7ce428b491e55bff887d7
allowed: tests/test_threading_correctness.py ONLY
Read the reply/conversation/threading paths in app/ses.py + workspace_api.py; pin ACTUAL behavior: (1) thread association is by exact reply identity — never cross-contact bleed; (2) conversation ordering is chronological and stable; (3) multi-workspace shared leads never expose cross-tenant messages (regression-anchor for #147/#160 class); (4) thread read/unread state transitions are exact; (5) replies to bounce/cancelled sends still associate correctly or are honestly orphaned — pin whichever is actual. Synthetic fixtures, full suite green, draft PR, real output.
