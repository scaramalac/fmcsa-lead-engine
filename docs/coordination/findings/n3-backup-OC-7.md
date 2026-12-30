# n3-06 Backup/Restore Drill Verification (OC-7)

## Scope
- Lane: `docs/coordination/lanes/n3-06.md` (read from `origin/master`).
- Branch: `oc/n3-backup` from `413ececb29bd963fab906671ba342c33e7a6b2be`.
- Mode: verify-only, report-only. No fixes. No PR. No production paths touched.
- Artifacts: `tests/test_n3_backup.py` (synthetic drills), this findings file.

## Scripts reviewed
- `scripts/backup_outreach.py` ? daily `outreach.db` backup: sqlite online backup -> gzip -> local rotation + S3 upload.
- `scripts/restore_test.py` ? monthly restore drill: locate latest backup, decrypt/decompress into `/tmp/restore-test` scratch copy, open/read lead, write JSON result.

## Findings

### 1) Encryption NOT enforced (backup can run unencrypted; always does)
- `backup_outreach.py` contains no GPG/encryption/passphrase/KMS path. It always writes a plain `.db.gz` (`gzip.open(..., "wb")`) and uploads that object to S3.
- Synthetic drill (`test_backup_no_encryption_enforced`): backup completes with no secret configured; produced gzip is directly readable and begins with `SQLite format 3`.
- Risk: backups at rest (local disk, S3 object) are unencrypted unless external storage encryption is separately enforced (script does not verify/enforce it).

### 2) Restore does NOT validate integrity before accepting/overwriting target
- `restore_test.py` decompresses/copies into the scratch target (`/tmp/restore-test/outreach.db`) then only runs `SELECT COUNT(*) FROM outreach_leads`, reads one lead, and checks required table names (`outreach_leads`, `send_queue`, `settings`).
- No `PRAGMA integrity_check`, no checksum/signature verification, no schema-version compatibility check. A corrupted-but-partially-readable DB could pass/fail unpredictably; the script does not prove backup integrity.
- The drill writes only to scratch (`SCRATCH=/tmp/restore-test`), not production paths; however it performs no pre-restore integrity gate.
- Synthetic drill (`test_restore_test_no_integrity_check_before_accepting_backup`): missing required tables causes FAIL (table-name gate works); no integrity/hash gate exists in source.

### 3) Point-in-time correctness: sqlite online backup API is used (good); file copy not used
- `backup_outreach.py` uses `src.backup(dst)` (sqlite online backup API) inside a connection context. This is the correct mechanism for a consistent snapshot of a live WAL DB.
- Synthetic drill (`test_point_in_time_online_backup_under_write_load`): snapshot taken via `conn.backup(dst)` remained integrity-ok and contained the pre-mutation rows after source rows were deleted/inserted post-snapshot. Confirms point-in-time consistency for the mechanism used.
- No file-copy backup path exists in the script (good). A raw file copy under write load would be unsafe; not present.

### 4) Backup rotation correctness (local/S3) ? works in synthetic drill, with ordering nuance
- Local rotation: keeps last 14 `outreach-*.db.gz` (`backups[:-KEEP_LOCAL]` after sorting; `KEEP_LOCAL=14`). Synthetic drill with 15 preexisting + 1 new => 14 remain.
- S3 rotation: lists `daily/` objects, sorts by key, deletes all but last 30. Synthetic drill with 31 preexisting + 1 uploaded => 30 remain.
- Ordering nuance: local rotation runs before S3 upload. If S3 upload fails, local backup is still kept (script returns 1) but local rotation has already deleted older local files. S3 rotation runs only on the successful upload path.
- Synthetic drill (`test_backup_s3_failure_returns_nonzero_but_local_backup_kept`): S3 failure => return code 1, local gzip still exists.

### 5) Secrets handling
- Backup script does not log env contents or embed secrets; it relies on boto3 default credential resolution (env/instance role). No secret values printed.
- Restore script handles `BACKUP_GPG_PASSPHRASE`: reads from env or falls back to parsing `~/fmcsa.env`, then passes it on the `gpg` command line via `--passphrase ...` (`test_restore_test_passphrase_on_gpg_command_line`). Command-line arguments can leak via process listings; reading `~/fmcsa.env` broadens secret-file exposure. (No GPG-encrypted backup is produced by the backup script, so this path is only relevant for externally encrypted backups.)
- S3 bucket creation path sets PublicAccessBlock (good) but does not configure encryption policy.

### 6) Restore-time schema compatibility
- No schema version/migration compatibility check. Restore drill only asserts presence of three tables (`outreach_leads`, `send_queue`, `settings`) and readability of one row. It does not validate full schema, migrations, or application compatibility.

### 7) Other observed risks (report-only)
- Hard-coded production paths (`/home/ubuntu/...`, bucket/region) in backup script; no dry-run/target override except by code changes (tests monkeypatch attributes).
- Backup script backs up `lead_documents` and weekly `fmcsa_leads.db` but restore drill only restores/tests `outreach.db`.
- Restore drill searches for `*.db*` broadly and picks latest mtime; could select an unintended file type if present.
- No checksum/manifest emitted for backup artifacts.

## Validation
- `$env:AWS_EC2_METADATA_DISABLED='true'; python -m pytest -q tests/test_n3_backup.py --no-header -p no:warnings` => `8 passed in 4.64s` (synthetic temp paths only).

## Hard blockers
- None for verify-only/report-only scope. Production-path drills were intentionally not run (lane forbids).
