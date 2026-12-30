# Lane n6-03-queue2 — Dispatch/queue invariants round 2 (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-03-queue2-<your-worker-id>.

Probe send_queue race claims, workspace scoping of queue rows, cancel-during-handoff, uncertain-send quarantine paths, enrollment-scoped cancellation. Verify no send can dispatch to suppressed/do_not_contact/unsubscribed recipients under any race. tests/test_n6_queue.py + docs/coordination/findings/n6-03-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
