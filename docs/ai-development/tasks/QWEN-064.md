# QWEN-064 — dispatch retry backoff correctness proofs
worker: OC-2 — branch qwen/qwen-064-dispatch-backoff-tests — base d0e278b18005060d9c530f0c813ccf32915248d2
allowed: tests/test_dispatch_backoff.py ONLY

Prove the retry/backoff contract for failed sends in app/ses.py: read the retry scheduling logic first and test the ACTUAL implementation. Cover: (1) retryable error class (temporary/421/450/452) reschedules with nonzero backoff and preserves the row in pending/retry state; (2) permanent class does NOT retry — terminal state; (3) backoff grows across successive failures (monotonic, whatever the exact schedule); (4) max-retry ceiling — after the implementation's cap, row goes terminal; (5) uncertain class NEVER auto-retries (deliberate quarantine — prove it stays untouched). Synthetic fixtures, exact behavior pinned from code — never guess. Full suite green. Draft PR, actual output pasted.
