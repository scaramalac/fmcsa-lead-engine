# QWEN-082 — inbox assignment correctness proofs
worker: OC-7 — branch qwen/qwen-082-assignment-tests — base ff4a03ef5901a4414033e4d9fd862f712593604c
allowed: tests/test_assignment_integrity.py ONLY
Pin ACTUAL thread-assignment behavior (app/assignments.py + workspace surfaces): (1) workspace-scoped — cross-tenant assignment invisible/denied; (2) reassign/unassign transitions exact; (3) assigned-to-me filter returns exactly the operator's threads; (4) assignment survives reply threading. Pin clock_override in time-sensitive fixtures. Synthetic fixtures, draft PR, real output.
