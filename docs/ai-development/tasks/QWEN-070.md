# QWEN-070 — lead ingestion dedup correctness proofs
worker: OC-7 — branch qwen/qwen-070-dedup-tests — base e6dfbd711d6c027c545424cce1a2f648a727202d
allowed: tests/test_ingest_dedup.py ONLY
Read ingest.py + the lead-upsert paths; pin ACTUAL behavior: (1) same dot_number re-ingested never duplicates the lead row; (2) re-ingest UPDATES mutable fields per actual rules (which fields win — pin exactly); (3) dedup is atomic under concurrent ingestion (no unique-constraint crash paths); (4) ingestion never resurrects suppressed/unsubscribed contacts into active sending; (5) malformed rows (missing dot, bad email) rejected honestly without partial writes. Synthetic fixtures, full suite green, draft PR, real output.
