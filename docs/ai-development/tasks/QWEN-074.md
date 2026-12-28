# QWEN-074 — API endpoint contract proofs
worker: OC-12 — branch qwen/qwen-074-api-contract-tests — base 97cf7a90c9ffdcc66c7459b9ea264a693a386447
allowed: tests/test_api_contracts.py ONLY
Pick the 8-10 highest-traffic GET endpoints in workspace_api.py/ses.py; pin ACTUAL behavior: (1) response envelope keys stable (the frontend depends on them — read static/app.js consumption); (2) unauthenticated requests rejected 401/403 not 500; (3) malformed query params never produce 500s — honest 4xx; (4) workspace param scoping enforced on every workspace-aware endpoint (foreign workspace yields empty/denied, never cross-tenant rows); (5) pagination/limit params honored exactly. Synthetic fixtures via TestClient, full suite green, draft PR, real output.
