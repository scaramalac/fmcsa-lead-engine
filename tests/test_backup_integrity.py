"""Backup/restore integrity proofs.

Pins the in-repo backup mechanism (scripts/backup_outreach.py sqlite online backup
+ gzip) and restore verification (scripts/restore_test.py):
- backup restores to identical row counts on every table
- corrupted/truncated backup restore fails loudly (nonzero / FAIL), never partial
- backup during uncommitted WAL content captures a consistent committed state
"""
import gzip
import importlib
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _make_source_db(path):
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE leads(id INTEGER PRIMARY KEY, name TEXT, email TEXT)")
    conn.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, lead_id INTEGER, kind TEXT)")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    for i in range(25):
        conn.execute("INSERT INTO leads(name,email) VALUES(?,?)", (f"name{i}", f"u{i}@x.com"))
    for i in range(40):
        conn.execute("INSERT INTO events(lead_id,kind) VALUES(?,?)", (i % 25 + 1, "sent"))
    conn.execute("INSERT INTO settings(key,value) VALUES('a','1')")
    conn.execute("INSERT INTO settings(key,value) VALUES('b','2')")
    conn.commit()
    return conn


def _decrypt_gpg(gpg_path, out_gz, passphrase="synthetic-test-pw"):
    import subprocess
    subprocess.run(
        ["gpg", "--batch", "--yes", "--decrypt", "--passphrase-fd", "0",
         "--output", str(out_gz), str(gpg_path)],
        input=passphrase.encode(), check=True, capture_output=True)


def _table_row_counts(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        counts = {}
        for t in tables:
            counts[t] = conn.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0]
        return counts
    finally:
        conn.close()


def _import_backup_module():
    # import fresh so monkeypatched globals don't leak across tests
    mod = importlib.import_module("scripts.backup_outreach")
    return importlib.reload(mod)


def _import_restore_module():
    mod = importlib.import_module("scripts.restore_test")
    return importlib.reload(mod)


def test_backup_roundtrip_preserves_row_counts_all_tables(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src_path = tmp_path / "outreach.db"
    src = _make_source_db(src_path)
    src.close()

    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(backup_mod, "DATA", src_path)
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", tmp_path / "no-docs")
    monkeypatch.setattr(backup_mod, "LEADS_DB", tmp_path / "no-leads.db")
    monkeypatch.setattr(backup_mod, "BUCKET", "test-bucket")
    # force S3 path to fail fast but local backup is already written
    monkeypatch.setitem(sys.modules, "boto3", None)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    rc = backup_mod.main()
    assert rc == 1  # S3 upload fails in test env; local backup must still exist

    gpg_files = sorted(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert len(gpg_files) == 1
    assert not sorted(backup_dir.glob("outreach-*.db.gz")), "plaintext backup must not survive"
    dec_gz = tmp_path / "dec.db.gz"
    _decrypt_gpg(gpg_files[0], dec_gz)
    restored = tmp_path / "restored.db"
    with gzip.open(dec_gz, "rb") as f_in, open(restored, "wb") as f_out:
        f_out.write(f_in.read())

    assert _table_row_counts(restored) == _table_row_counts(src_path)
    # sanity: actual expected counts present
    counts = _table_row_counts(restored)
    assert counts["leads"] == 25
    assert counts["events"] == 40
    assert counts["settings"] == 2


def test_restore_corrupted_backup_fails_loudly_no_partial_db(tmp_path, monkeypatch):
    restore_mod = _import_restore_module()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    bad = backup_dir / "outreach-20990101-000000.db.gz"
    # truncated/corrupted gzip payload
    bad.write_bytes(b"not-a-gzip-backup\x00\x01\x02")

    scratch = tmp_path / "scratch"
    result_file = tmp_path / "restore-result.json"
    monkeypatch.setattr(restore_mod, "BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(restore_mod, "SCRATCH", str(scratch))
    monkeypatch.setattr(restore_mod, "RESULT_FILE", str(result_file))

    rc = restore_mod.main()
    assert rc != 0
    result = json.loads(result_file.read_text())
    assert result["pass"] is False
    assert any("FAIL" in step for step in result["steps"])
    # must not yield a usable/validated partial restored db
    restored_db = scratch / "outreach.db"
    if restored_db.exists():
        # if a file was produced, it must not pass restore validation/open-as-good
        # (the script already failed); ensure it's not a complete valid copy of anything
        # by confirming we cannot read required tables as a successful restore would.
        try:
            conn = sqlite3.connect(str(restored_db))
            conn.execute("SELECT COUNT(*) FROM outreach_leads").fetchone()
            conn.close()
            # if outreach_leads is readable, the script should have marked pass/fail accordingly;
            # but our corrupted input cannot produce this legitimate table.
            pytest.fail("corrupted backup yielded a readable outreach_leads table")
        except Exception:
            pass


def test_backup_during_uncommitted_wal_captures_consistent_state(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src_path = tmp_path / "outreach.db"
    writer = _make_source_db(src_path)

    # second connection holds an uncommitted write in WAL mode
    wal_writer = sqlite3.connect(str(src_path))
    wal_writer.execute("PRAGMA journal_mode=WAL")
    wal_writer.execute("BEGIN")
    wal_writer.execute("INSERT INTO leads(name,email) VALUES('uncommitted','bad@x.com')")
    wal_writer.execute("INSERT INTO events(lead_id,kind) VALUES(1,'uncommitted')")

    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(backup_mod, "DATA", src_path)
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", tmp_path / "no-docs")
    monkeypatch.setattr(backup_mod, "LEADS_DB", tmp_path / "no-leads.db")
    monkeypatch.setattr(backup_mod, "BUCKET", "test-bucket")
    monkeypatch.setitem(sys.modules, "boto3", None)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    rc = backup_mod.main()
    assert rc == 1  # local backup created; S3 intentionally unavailable

    # rollback the uncommitted transaction after backup
    wal_writer.rollback()
    wal_writer.close()
    writer.close()

    gpg_files = sorted(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert len(gpg_files) == 1
    dec_gz = tmp_path / "dec.db.gz"
    _decrypt_gpg(gpg_files[0], dec_gz)
    restored = tmp_path / "restored.db"
    with gzip.open(dec_gz, "rb") as f_in, open(restored, "wb") as f_out:
        f_out.write(f_in.read())

    counts = _table_row_counts(restored)
    # consistent committed-only state: no torn rows, no uncommitted rows
    assert counts["leads"] == 25
    assert counts["events"] == 40
    assert counts["settings"] == 2
    # integrity check proves not torn/corrupt
    conn = sqlite3.connect(str(restored))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        names = [r[0] for r in conn.execute("SELECT name FROM leads").fetchall()]
        assert "uncommitted" not in names
    finally:
        conn.close()


def test_backup_fail_closed_without_passphrase_no_plaintext(tmp_path, monkeypatch):
    """n3-06 finding fix contract: no passphrase -> no backup written at all."""
    backup_mod = _import_backup_module()
    src_path = tmp_path / "outreach.db"
    _make_source_db(src_path).close()
    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(backup_mod, "DATA", src_path)
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", tmp_path / "no-docs")
    monkeypatch.setattr(backup_mod, "LEADS_DB", tmp_path / "no-leads.db")
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.setattr(backup_mod.Path, "home", staticmethod(lambda: tmp_path / "nohome"))

    rc = backup_mod.main()
    assert rc == 2
    if backup_dir.exists():
        assert not list(backup_dir.glob("outreach-*.db.gz*")), "no artifact may survive fail-closed"
