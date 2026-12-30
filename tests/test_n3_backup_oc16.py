"""n3 backup/restore drill verification (OC-16, verify-only).

Covers: encryption enforcement, integrity validation before overwrite,
point-in-time consistency (sqlite online backup vs raw file copy), rotation,
secrets handling, restore-time schema compatibility.
Synthetic copies only.
"""
from __future__ import annotations

import gzip
import importlib
import json
import os
import shutil
import sqlite3
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _import_backup_module():
    mod = importlib.import_module("scripts.backup_outreach")
    return importlib.reload(mod)


def _import_restore_module():
    mod = importlib.import_module("scripts.restore_test")
    return importlib.reload(mod)


def _make_source_db(path: Path):
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE leads(id INTEGER PRIMARY KEY, name TEXT, email TEXT)")
    conn.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, lead_id INTEGER, kind TEXT)")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    for i in range(25):
        conn.execute("INSERT INTO leads(name,email) VALUES(?,?)", (f"name{i}", f"u{i}@example.test"))
    for i in range(40):
        conn.execute("INSERT INTO events(lead_id,kind) VALUES(?,?)", (i % 25 + 1, "sent"))
    conn.execute("INSERT INTO settings(key,value) VALUES('a','1')")
    conn.execute("INSERT INTO settings(key,value) VALUES('b','2')")
    conn.commit()
    return conn


def _counts(db_path: Path):
    conn = sqlite3.connect(str(db_path))
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
        return {t: conn.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0] for t in tables}
    finally:
        conn.close()


def _run_backup(tmp_path, monkeypatch, *, data_path=None, docs_dir=None, leads_db=None):
    backup_mod = _import_backup_module()
    src_path = data_path or (tmp_path / "outreach.db")
    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(backup_mod, "DATA", src_path)
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", docs_dir or (tmp_path / "no-docs"))
    monkeypatch.setattr(backup_mod, "LEADS_DB", leads_db or (tmp_path / "no-leads.db"))
    monkeypatch.setattr(backup_mod, "BUCKET", "test-bucket")
    # make S3 unavailable; local backup should still be created
    import types
    fake_boto3 = types.ModuleType("boto3")
    def _boom(*a, **k):
        raise RuntimeError("no s3 in test")
    fake_boto3.client = _boom
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-oc16-pw")
    rc = backup_mod.main()
    return rc, backup_dir


def _decrypt(gpg_path, out_path, pw=b"synthetic-oc16-pw"):
    import subprocess
    subprocess.run(["gpg", "--batch", "--yes", "--decrypt", "--passphrase-fd", "0",
                    "--output", str(out_path), str(gpg_path)],
                   input=pw, check=True, capture_output=True)


# --- encryption enforcement ---

def test_backup_encryption_enforced_no_plaintext(tmp_path, monkeypatch):
    # INVERTED post-fix regression (was: test_backup_has_no_encryption_and_produces_plain_gzip).
    src = _make_source_db(tmp_path / "outreach.db")
    src.close()
    rc, backup_dir = _run_backup(tmp_path, monkeypatch)
    assert rc == 1  # s3 fails
    # encrypted artifact exists, no plaintext survives
    assert list(backup_dir.glob("outreach-*.db.gz")) == []
    gpg_files = sorted(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert len(gpg_files) == 1
    raw = gpg_files[0].read_bytes()
    assert not raw[:2] == b"\x1f\x8b", "must not be a plain gzip"
    # decryption round-trips
    dec = tmp_path / "dec.db.gz"
    _decrypt(gpg_files[0], dec)
    restored = tmp_path / "restored.db"
    with gzip.open(dec, "rb") as f_in, open(restored, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    assert _counts(restored)["leads"] == 25
    # source implements encryption
    src_text = Path("scripts/backup_outreach.py").read_text(encoding="utf-8").lower()
    assert "gpg" in src_text


# --- restore integrity validation ---

def test_restore_corrupted_gzip_fails_loudly(tmp_path, monkeypatch):
    restore_mod = _import_restore_module()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    (backup_dir / "outreach-20990101-000000.db.gz").write_bytes(b"not-a-gzip")
    scratch = tmp_path / "scratch"
    result_file = tmp_path / "restore-result.json"
    monkeypatch.setattr(restore_mod, "BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(restore_mod, "SCRATCH", str(scratch))
    monkeypatch.setattr(restore_mod, "RESULT_FILE", str(result_file))
    rc = restore_mod.main()
    assert rc != 0
    result = json.loads(result_file.read_text())
    assert result["pass"] is False
    assert any("FAIL" in s for s in result["steps"])


def test_restore_valid_gzip_containing_corrupt_sqlite_fails(tmp_path, monkeypatch):
    # This is a stronger case than truncated gzip: decompression succeeds but DB is corrupt.
    restore_mod = _import_restore_module()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    bad_db = tmp_path / "bad.db"
    bad_db.write_bytes(b"SQLite format 3\x00" + b"garbage" * 500)
    gz_path = backup_dir / "outreach-20990101-000000.db.gz"
    with gzip.open(gz_path, "wb") as f:
        f.write(bad_db.read_bytes())
    scratch = tmp_path / "scratch"
    result_file = tmp_path / "restore-result.json"
    monkeypatch.setattr(restore_mod, "BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(restore_mod, "SCRATCH", str(scratch))
    monkeypatch.setattr(restore_mod, "RESULT_FILE", str(result_file))
    rc = restore_mod.main()
    result = json.loads(result_file.read_text())
    # must not report PASS for corrupt sqlite
    assert result["pass"] is False
    assert rc != 0
    # post-fix: restore script has a PRAGMA integrity_check gate (inverted probe pin)
    src_text = Path("scripts/restore_test.py").read_text(encoding="utf-8")
    assert "integrity_check" in src_text


# --- point-in-time correctness ---

def test_sqlite_online_backup_captures_wal_committed_rows_file_copy_misses(tmp_path, monkeypatch):
    # Simulates deploy script's raw file copy risk vs sqlite .backup() API.
    db_path = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES('base')")
    conn.commit()
    # keep conn open and write committed rows that may remain in WAL
    for i in range(100):
        conn.execute("INSERT INTO t(v) VALUES(?)", (f"wal-{i}",))
    conn.commit()
    # force no checkpoint by keeping connection open; do not checkpoint
    conn.execute("PRAGMA wal_autocheckpoint=0")

    # raw file copy (like deploy_production.sh cp)
    copy_path = tmp_path / "copy.db"
    shutil.copy2(db_path, copy_path)
    # sqlite online backup (like backup_outreach.py)
    backup_path = tmp_path / "online.db"
    dst = sqlite3.connect(str(backup_path))
    with dst:
        conn.backup(dst)
    dst.close()

    # online backup must include all committed rows
    bconn = sqlite3.connect(str(backup_path))
    bcount = bconn.execute("SELECT count(*) FROM t").fetchone()[0]
    bconn.close()
    assert bcount == 101

    # raw file copy of only main db file is unsafe without WAL sidecar:
    # may miss schema/rows entirely (common on WAL) or miss committed rows.
    cconn = sqlite3.connect(str(copy_path))
    try:
        ccount = cconn.execute("SELECT count(*) FROM t").fetchone()[0]
    except sqlite3.OperationalError:
        ccount = None
    finally:
        cconn.close()
    assert ccount != bcount

    conn.close()


def test_online_backup_excludes_uncommitted_wal_txn(tmp_path, monkeypatch):
    db_path = tmp_path / "outreach.db"
    writer = _make_source_db(db_path)
    wal = sqlite3.connect(str(db_path))
    wal.execute("PRAGMA journal_mode=WAL")
    wal.execute("BEGIN")
    wal.execute("INSERT INTO leads(name,email) VALUES('uncommitted','bad@example.test')")
    rc, backup_dir = _run_backup(tmp_path, monkeypatch, data_path=db_path)
    wal.rollback()
    wal.close()
    writer.close()
    gpg_files = sorted(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert len(gpg_files) == 1
    dec = tmp_path / "dec.db.gz"
    _decrypt(gpg_files[0], dec)
    restored = tmp_path / "restored.db"
    with gzip.open(dec, "rb") as f_in, open(restored, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    conn = sqlite3.connect(str(restored))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT count(*) FROM leads").fetchone()[0] == 25
        assert conn.execute("SELECT count(*) FROM leads WHERE name='uncommitted'").fetchone()[0] == 0
    finally:
        conn.close()


# --- rotation ---

def test_local_rotation_keeps_last_14_outreach_backups(tmp_path, monkeypatch):
    src = _make_source_db(tmp_path / "outreach.db")
    src.close()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    # precreate 15 old backups
    for i in range(15):
        p = backup_dir / f"outreach-20990101-{i:06d}.db.gz.gpg"
        p.write_bytes(b"x")
    # run backup (will add one more, then rotate)
    backup_mod = _import_backup_module()
    monkeypatch.setattr(backup_mod, "DATA", tmp_path / "outreach.db")
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", tmp_path / "no-docs")
    monkeypatch.setattr(backup_mod, "LEADS_DB", tmp_path / "no-leads.db")
    monkeypatch.setattr(backup_mod, "BUCKET", "test-bucket")
    import types
    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no s3"))
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-oc16-pw")
    backup_mod.main()
    remaining = sorted(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert len(remaining) == 14


def test_lead_docs_backup_rotated_and_legacy_plaintext_removed(tmp_path, monkeypatch):
    # INVERTED post-fix regression (was: test_lead_docs_backup_not_rotated pinning the
    # no-rotation finding). Encrypted docs backups rotate at KEEP_LOCAL; legacy plaintext
    # is removed on the first post-fix run.
    src = _make_source_db(tmp_path / "outreach.db")
    src.close()
    docs_dir = tmp_path / "lead_documents"
    docs_dir.mkdir()
    (docs_dir / "doc.txt").write_text("sensitive", encoding="utf-8")
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    for i in range(20):
        (backup_dir / f"lead-docs-20990101-{i:06d}.tar.gz.gpg").write_bytes(b"x")
    (backup_dir / "lead-docs-20980101-000000.tar.gz").write_bytes(b"legacy-plaintext")
    backup_mod = _import_backup_module()
    monkeypatch.setattr(backup_mod, "DATA", tmp_path / "outreach.db")
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", docs_dir)
    monkeypatch.setattr(backup_mod, "LEADS_DB", tmp_path / "no-leads.db")
    monkeypatch.setattr(backup_mod, "BUCKET", "test-bucket")
    import types
    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no s3"))
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-oc16-pw")
    backup_mod.main()
    # rotation applies: 20 seeded + 1 new -> trimmed to KEEP_LOCAL (14)
    docs_backups = list(backup_dir.glob("lead-docs-*.tar.gz.gpg"))
    assert len(docs_backups) == 14
    # legacy plaintext is gone — never kept at rest
    assert not list(backup_dir.glob("lead-docs-*.tar.gz"))


# --- secrets handling ---

def test_backup_artifact_contains_only_db_not_env(tmp_path, monkeypatch):
    src = _make_source_db(tmp_path / "outreach.db")
    src.close()
    # place a decoy env/secret file nearby; backup should not include it
    (tmp_path / ".env").write_text("SECRET_KEY=supersecret\n", encoding="utf-8")
    rc, backup_dir = _run_backup(tmp_path, monkeypatch)
    gpg_files = sorted(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert len(gpg_files) == 1
    dec = tmp_path / "dec.db.gz"
    _decrypt(gpg_files[0], dec)
    restored = tmp_path / "restored.db"
    with gzip.open(dec, "rb") as f_in, open(restored, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    # restored is a sqlite db, not a tar containing env
    conn = sqlite3.connect(str(restored))
    conn.execute("SELECT count(*) FROM leads").fetchone()
    conn.close()
    raw = gpg_files[0].read_bytes()
    assert b"supersecret" not in raw
    assert b"SECRET_KEY" not in raw


# --- schema compatibility ---

def test_restore_passes_only_required_tables_weak_schema_check(tmp_path, monkeypatch):
    # restore_test checks only existence/readability of outreach_leads, send_queue, settings.
    # A backup missing other real schema tables/columns still passes (weak compatibility guarantee).
    restore_mod = _import_restore_module()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    db = tmp_path / "minimal.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
    conn.execute("CREATE TABLE send_queue(id INTEGER)")
    conn.execute("CREATE TABLE settings(k TEXT)")
    conn.execute("INSERT INTO outreach_leads(dot_number) VALUES('1')")
    conn.commit()
    conn.close()
    gz_path = backup_dir / "outreach-20990101-000000.db.gz"
    with gzip.open(gz_path, "wb") as f, open(db, "rb") as src:
        shutil.copyfileobj(src, f)
    scratch = tmp_path / "scratch"
    result_file = tmp_path / "restore-result.json"
    monkeypatch.setattr(restore_mod, "BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(restore_mod, "SCRATCH", str(scratch))
    monkeypatch.setattr(restore_mod, "RESULT_FILE", str(result_file))
    rc = restore_mod.main()
    result = json.loads(result_file.read_text())
    # passes despite missing many real columns/tables
    assert rc == 0
    assert result["pass"] is True


def test_restore_fails_when_required_table_missing(tmp_path, monkeypatch):
    restore_mod = _import_restore_module()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    db = tmp_path / "missing.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
    conn.execute("INSERT INTO outreach_leads(dot_number) VALUES('1')")
    # missing send_queue and settings
    conn.commit()
    conn.close()
    gz_path = backup_dir / "outreach-20990101-000000.db.gz"
    with gzip.open(gz_path, "wb") as f, open(db, "rb") as src:
        shutil.copyfileobj(src, f)
    scratch = tmp_path / "scratch"
    result_file = tmp_path / "restore-result.json"
    monkeypatch.setattr(restore_mod, "BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(restore_mod, "SCRATCH", str(scratch))
    monkeypatch.setattr(restore_mod, "RESULT_FILE", str(result_file))
    rc = restore_mod.main()
    result = json.loads(result_file.read_text())
    assert rc != 0
    assert result["pass"] is False
    assert any("missing tables" in s for s in result["steps"])
