# QWEN-068 — sender throttle-record correctness proofs
worker: OC-4 — branch qwen/qwen-068-throttle-record-tests — base 7f5fb1bec46e99e749278542c48c619704005d9f
allowed: tests/test_throttle_record.py ONLY

Read record_throttle + the throttle-aware sender selection in app/ses.py; pin ACTUAL behavior: (1) a throttled sender is deprioritized/excluded per the real rule for the real cooling window; (2) cooling expiry restores eligibility exactly at the boundary; (3) throttle on sender A never affects sender B; (4) repeated throttles compound or cap per actual implementation — pin whichever; (5) throttle state survives process restart (db-persisted, not in-memory). Synthetic fixtures, exact behavior from code, full suite green, draft PR, real output.
