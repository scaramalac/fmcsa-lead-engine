# n3 Backup/Restore Drill Findings (OC-16)

## Scope
- Lane: `docs/coordination/lanes/n3-06.md` (n3, verify-only, report-only)
- Base: `413ececb29bd963fab906671ba342c33e7a6b2be` (`oc/n3-backup`)
- Inspected: `scripts/backup_outreach.py`, `scripts/restore_test.py`, `scripts/deploy_production.sh`, `tests/test_backup_integrity.py`
- Added verify-only tests: `tests/test_n3_backup.py` (synthetic DBs only; no production paths)
- No fixes.

## Validation
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n3_backup.py --no-header -p no:warnings` => `10 passed`

## Findings

### 1) HIGH: No backup encryption enforced/implemented
- `scripts/backup_outreach.py` creates plain `sqlite3` online backup + gzip only (`outreach-*.db.gz`), then uploads to S3. No GPG/age/openssl/KMS/passphrase handling.
- Local artifact is readable without any key/passphrase (test confirmed). S3 upload uses private bucket/public-access-block but no object encryption is configured in code.
- Impact: backup theft (local disk, S3 misconfig, operator machine) exposes full DB contents in plaintext.

### 2) HIGH: Restore does not validate integrity before/after copy
- `scripts/restore_test.py` decompresses/copies then runs only `SELECT COUNT(*) FROM outreach_leads` and checks for presence of `outreach_leads, send_queue, settings`.
- No `PRAGMA integrity_check`, no schema/version migration check, no row-count/checksum invariants.
- A valid-gzip file containing corrupt SQLite was detected only indirectly by exception; the script has no explicit integrity gate (test documents behavior). Corrupted gzip fails loudly (good) but leaves no structured integrity verdict.

### 3) HIGH: Deploy backup uses raw file copy (unsafe point-in-time vs WAL)
- `scripts/deploy_production.sh` does `cp data/outreach.db "data/pre-deploy-backup-$STAMP.db"` then rotates/gzips.
- Raw copy of a WAL-mode DB without the WAL sidecar can miss committed rows/schema state (test reproduced: copied DB missing WAL-committed rows while sqlite online backup captured full committed state).
- `scripts/backup_outreach.py` correctly uses `sqlite3.Connection.backup()` (good), but deploy path does not.

### 4) MEDIUM: Backup rotation incomplete for non-outreach artifacts
- Outreach DB backups rotated to keep 14 local (`outreach-*.db.gz`). Leads DB rotated to keep 4 (`leads-*.db.gz`).
- `lead-docs-*.tar.gz` backups are created but never rotated locally (test shows accumulation beyond 20). S3 rotation keeps only 30 objects under `daily/` total, which can evict DB backups when docs/leads also upload.

### 5) MEDIUM: Secrets handling / leakage surface
- Backup artifact contains DB only (no env files bundled; test confirms no `SECRET_KEY` marker leaked). Good.
- But DB itself may contain sensitive operational data and is unencrypted (see Finding 1). Restore script can read `BACKUP_GPG_PASSPHRASE` from `~/fmcsa.env` but backup script never encrypts; dead/confusing control path.

### 6) MEDIUM: Restore-time schema compatibility is weak
- Restore "pass" requires only three table names present and one row readable from `outreach_leads`. It does not verify required columns/indexes/migrations/app compatibility.
- Test shows a minimal DB missing real schema passes restore check (false confidence).

### 7) LOW: Backup during WAL write is consistent for committed data
- `sqlite3` online backup captured committed state and excluded an uncommitted WAL transaction; `PRAGMA integrity_check=ok` on restored DB (test confirms). This is the correct mechanism.

## Commands / evidence
- `scripts/backup_outreach.py` inspection: `sqlite3 backup`, gzip level 9, local rotate 14, S3 upload/rotate 30 objects, no encryption.
- `scripts/restore_test.py` inspection: gzip/gpg decrypt support, copy/decompress, no integrity_check, table-existence checks only.
- `scripts/deploy_production.sh` inspection: raw `cp` pre-deploy backup.
- `tests/test_n3_backup.py` synthetic drills (10 passed).
