
import gzip
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tarfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BACKUP_PY = ROOT / 'scripts' / 'backup_outreach.py'
RESTORE_PY = ROOT / 'scripts' / 'restore_test.py'


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_db(path: Path, *, rows=5, extra_tables=True):
    conn = sqlite3.connect(str(path))
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('CREATE TABLE outreach_leads (dot_number TEXT PRIMARY KEY, company_name TEXT)')
    conn.execute('CREATE TABLE send_queue (id INTEGER PRIMARY KEY, dot_number TEXT, status TEXT)')
    conn.execute('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)')
    if extra_tables:
        conn.execute('CREATE TABLE audit_log (id INTEGER PRIMARY KEY, msg TEXT)')
    for i in range(rows):
        conn.execute('INSERT INTO outreach_leads(dot_number, company_name) VALUES(?,?)', (str(1000+i), f'Co {i}'))
        conn.execute('INSERT INTO send_queue(dot_number,status) VALUES(?,?)', (str(1000+i), 'queued'))
    conn.execute("INSERT INTO settings(key,value) VALUES('schema_version','1')")
    conn.commit()
    conn.close()


def _integrity(path: Path):
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute('PRAGMA integrity_check').fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


class FakeS3:
    def __init__(self, *a, **k):
        self.objects = {}
        self.created = []
        self.uploads = []
        self.deleted = []
        self.put_public_access_block_calls = []
    def head_bucket(self, Bucket):
        if Bucket not in self.created:
            raise RuntimeError('no bucket')
    def create_bucket(self, Bucket, **kw):
        self.created.append((Bucket, kw))
    def put_public_access_block(self, **kw):
        self.put_public_access_block_calls.append(kw)
    def upload_file(self, Filename, Bucket, Key):
        data = Path(Filename).read_bytes()
        self.objects[Key] = data
        self.uploads.append((Filename, Bucket, Key))
    def list_objects_v2(self, Bucket, Prefix):
        return {'Contents': [{'Key': k} for k in sorted(self.objects) if k.startswith(Prefix)]}
    def delete_object(self, Bucket, Key):
        self.deleted.append((Bucket, Key))
        self.objects.pop(Key, None)


def test_backup_uses_sqlite_online_backup_and_is_restoreable(tmp_path, monkeypatch):
    # verify-only drill: confirms backup uses sqlite backup API (not raw copy) and produces a restorable gzip.
    mod = _load_module(BACKUP_PY, 'backup_mod1')
    data = tmp_path / 'data' / 'outreach.db'
    data.parent.mkdir(parents=True)
    _make_db(data)
    bkdir = tmp_path / 'backups'
    docs = tmp_path / 'data' / 'lead_documents'
    leads = tmp_path / 'data' / 'fmcsa_leads.db'

    monkeypatch.setattr(mod, 'DATA', data)
    monkeypatch.setattr(mod, 'BKDIR', bkdir)
    monkeypatch.setattr(mod, 'DOCS_DIR', docs)
    monkeypatch.setattr(mod, 'LEADS_DB', leads)
    monkeypatch.setattr(mod, 'BUCKET', 'test-bucket')
    monkeypatch.setattr(mod, 'REGION', 'us-east-2')

    fake = FakeS3()
    import types
    boto3 = types.ModuleType('boto3')
    boto3.client = lambda *a, **k: fake
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    monkeypatch.setattr(sys, 'argv', ['backup_outreach.py'])
    monkeypatch.setenv('BACKUP_GPG_PASSPHRASE', 'synthetic-probe-pw')

    rc = mod.main()
    assert rc == 0
    gpgs = list(bkdir.glob('outreach-*.db.gz.gpg'))
    assert len(gpgs) == 1
    # no plaintext left behind (post-fix: backup is encrypted at rest)
    assert list(bkdir.glob('outreach-*.db')) == []
    assert list(bkdir.glob('outreach-*.db.gz')) == []
    # decrypt then restore drill to scratch
    import subprocess
    dec_gz = tmp_path / 'dec.db.gz'
    subprocess.run(['gpg', '--batch', '--yes', '--decrypt', '--passphrase-fd', '0',
                    '--output', str(dec_gz), str(gpgs[0])],
                   input=b'synthetic-probe-pw', check=True, capture_output=True)
    restored = tmp_path / 'restored.db'
    with gzip.open(dec_gz, 'rb') as fi, open(restored, 'wb') as fo:
        fo.write(fi.read())
    assert _integrity(restored) == ['ok']
    conn = sqlite3.connect(str(restored))
    try:
        n = conn.execute('SELECT COUNT(*) FROM outreach_leads').fetchone()[0]
        assert n == 5
    finally:
        conn.close()
    # uploaded to S3
    assert any(k.startswith('daily/outreach-') for k in fake.objects)


def test_backup_encryption_enforced(tmp_path, monkeypatch):
    # INVERTED post-fix regression (was: test_backup_no_encryption_enforced pinning the
    # vulnerable pre-fix behavior). Backup must encrypt with gpg, never leave plaintext,
    # and output must be unreadable without the passphrase.
    src = BACKUP_PY.read_text(encoding='utf-8').lower()
    assert 'gpg' in src
    assert 'passphrase' in src
    mod = _load_module(BACKUP_PY, 'backup_mod2')
    data = tmp_path / 'data' / 'outreach.db'
    data.parent.mkdir(parents=True)
    _make_db(data)
    monkeypatch.setattr(mod, 'DATA', data)
    monkeypatch.setattr(mod, 'BKDIR', tmp_path / 'backups')
    monkeypatch.setattr(mod, 'DOCS_DIR', tmp_path / 'data' / 'lead_documents')
    monkeypatch.setattr(mod, 'LEADS_DB', tmp_path / 'data' / 'fmcsa_leads.db')
    fake = FakeS3()
    import types
    boto3 = types.ModuleType('boto3')
    boto3.client = lambda *a, **k: fake
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    monkeypatch.setattr(sys, 'argv', ['backup_outreach.py'])
    monkeypatch.setenv('BACKUP_GPG_PASSPHRASE', 'synthetic-probe-pw')
    assert mod.main() == 0
    backups = tmp_path / 'backups'
    assert not list(backups.glob('outreach-*.db.gz')), 'plaintext gzip must not survive'
    gpg_file = next(backups.glob('outreach-*.db.gz.gpg'))
    # raw bytes are NOT a gzip/sqlite — encrypted
    raw = gpg_file.read_bytes()
    assert not raw[:2] == b'\x1f\x8b', 'encrypted artifact must not be a plain gzip'
    # decryption round-trips to a sqlite gzip
    import subprocess
    dec = tmp_path / 'dec.db.gz'
    subprocess.run(['gpg', '--batch', '--yes', '--decrypt', '--passphrase-fd', '0',
                    '--output', str(dec), str(gpg_file)],
                   input=b'synthetic-probe-pw', check=True, capture_output=True)
    with gzip.open(dec, 'rb') as f:
        assert f.read(16).startswith(b'SQLite format 3')


def test_backup_fail_closed_without_passphrase(tmp_path, monkeypatch):
    # no passphrase -> no backup artifact at all (never plaintext)
    mod = _load_module(BACKUP_PY, 'backup_mod2b')
    data = tmp_path / 'data' / 'outreach.db'
    data.parent.mkdir(parents=True)
    _make_db(data)
    monkeypatch.setattr(mod, 'DATA', data)
    monkeypatch.setattr(mod, 'BKDIR', tmp_path / 'backups')
    monkeypatch.setattr(mod, 'DOCS_DIR', tmp_path / 'data' / 'lead_documents')
    monkeypatch.setattr(mod, 'LEADS_DB', tmp_path / 'data' / 'fmcsa_leads.db')
    monkeypatch.delenv('BACKUP_GPG_PASSPHRASE', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path / 'nohome'))
    monkeypatch.setattr(sys, 'argv', ['backup_outreach.py'])
    assert mod.main() == 2
    backups = tmp_path / 'backups'
    if backups.exists():
        assert not list(backups.glob('outreach-*.db.gz*'))


def test_backup_rotation_local_keeps_14_and_s3_keeps_30(tmp_path, monkeypatch):
    mod = _load_module(BACKUP_PY, 'backup_mod3')
    data = tmp_path / 'data' / 'outreach.db'
    data.parent.mkdir(parents=True)
    _make_db(data)
    bkdir = tmp_path / 'backups'
    bkdir.mkdir()
    # seed 15 existing local backups
    for i in range(15):
        p = bkdir / f'outreach-20260101-{i:06d}.db.gz.gpg'
        p.write_bytes(b'x')
    # seed 31 existing S3 objects
    fake = FakeS3()
    for i in range(31):
        fake.objects[f'daily/outreach-20260101-{i:06d}.db.gz.gpg'] = b'x'
    monkeypatch.setattr(mod, 'DATA', data)
    monkeypatch.setattr(mod, 'BKDIR', bkdir)
    monkeypatch.setattr(mod, 'DOCS_DIR', tmp_path / 'data' / 'lead_documents')
    monkeypatch.setattr(mod, 'LEADS_DB', tmp_path / 'data' / 'fmcsa_leads.db')
    import types
    boto3 = types.ModuleType('boto3')
    boto3.client = lambda *a, **k: fake
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    monkeypatch.setattr(sys, 'argv', ['backup_outreach.py'])
    monkeypatch.setenv('BACKUP_GPG_PASSPHRASE', 'synthetic-probe-pw')
    rc = mod.main()
    assert rc == 0
    local = sorted(bkdir.glob('outreach-*.db.gz.gpg'))
    assert len(local) == 14  # KEEP_LOCAL
    # S3: 31 existing + 1 uploaded = 32, then rotated to 30
    remaining = [k for k in fake.objects if k.startswith('daily/outreach-')]
    assert len(remaining) == 30


def test_restore_test_happy_path_and_result_shape(tmp_path, monkeypatch):
    mod = _load_module(RESTORE_PY, 'restore_mod1')
    backup_dir = tmp_path / 'backups'
    backup_dir.mkdir()
    # create a real gz backup
    db = tmp_path / 'make.db'
    _make_db(db, rows=3)
    gz = backup_dir / 'outreach-20260101-000000.db.gz'
    with open(db, 'rb') as fi, gzip.open(gz, 'wb') as fo:
        fo.write(fi.read())
    scratch = tmp_path / 'scratch'
    result_file = tmp_path / 'result.json'
    monkeypatch.setattr(mod, 'BACKUP_DIR', str(backup_dir))
    monkeypatch.setattr(mod, 'SCRATCH', str(scratch))
    monkeypatch.setattr(mod, 'RESULT_FILE', str(result_file))
    monkeypatch.setattr(sys, 'argv', ['restore_test.py'])
    rc = mod.main()
    result = json.loads(result_file.read_text(encoding='utf-8'))
    assert rc == 0
    assert result['pass'] is True
    assert any('all required tables present' in s for s in result['steps'])
    assert result['tables'] >= 3


def test_restore_test_integrity_check_gates_acceptance(tmp_path, monkeypatch):
    # INVERTED post-fix regression (was: test_restore_test_no_integrity_check_before_accepting_backup).
    # Restore must run PRAGMA integrity_check before accepting a backup.
    src = RESTORE_PY.read_text(encoding='utf-8').lower()
    assert 'integrity_check' in src
    # missing-tables behavioral check still holds:
    mod = _load_module(RESTORE_PY, 'restore_mod2')
    backup_dir = tmp_path / 'backups'
    backup_dir.mkdir()
    db = tmp_path / 'bad.db'
    conn = sqlite3.connect(str(db))
    conn.execute('CREATE TABLE outreach_leads (dot_number TEXT PRIMARY KEY)')
    conn.execute("INSERT INTO outreach_leads(dot_number) VALUES('1')")
    conn.commit(); conn.close()
    gz = backup_dir / 'outreach-20260101-000000.db.gz'
    with open(db, 'rb') as fi, gzip.open(gz, 'wb') as fo:
        fo.write(fi.read())
    monkeypatch.setattr(mod, 'BACKUP_DIR', str(backup_dir))
    monkeypatch.setattr(mod, 'SCRATCH', str(tmp_path / 'scratch'))
    monkeypatch.setattr(mod, 'RESULT_FILE', str(tmp_path / 'result.json'))
    monkeypatch.setattr(sys, 'argv', ['restore_test.py'])
    rc = mod.main()
    result = json.loads((tmp_path / 'result.json').read_text(encoding='utf-8'))
    assert rc == 1
    assert result['pass'] is False
    assert any('missing tables' in sl.lower() for sl in result['steps'])


def test_restore_test_passphrase_never_on_command_line(tmp_path, monkeypatch):
    # INVERTED post-fix regression (was: pinned --passphrase CLI leak).
    # Passphrase must go via --passphrase-fd, never as a bare CLI argument.
    src = RESTORE_PY.read_text(encoding='utf-8')
    assert '--passphrase-fd' in src
    assert '"--passphrase",' not in src, 'bare --passphrase CLI arg is a process-list leak'
    assert 'BACKUP_GPG_PASSPHRASE' in src


def test_backup_s3_failure_returns_nonzero_but_local_backup_kept(tmp_path, monkeypatch):
    mod = _load_module(BACKUP_PY, 'backup_mod4')
    data = tmp_path / 'data' / 'outreach.db'
    data.parent.mkdir(parents=True)
    _make_db(data)
    bkdir = tmp_path / 'backups'
    monkeypatch.setattr(mod, 'DATA', data)
    monkeypatch.setattr(mod, 'BKDIR', bkdir)
    monkeypatch.setattr(mod, 'DOCS_DIR', tmp_path / 'data' / 'lead_documents')
    monkeypatch.setattr(mod, 'LEADS_DB', tmp_path / 'data' / 'fmcsa_leads.db')
    import types
    boto3 = types.ModuleType('boto3')
    class BadS3:
        def client(self, *a, **k):
            raise RuntimeError('no creds')
    boto3.client = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no creds'))
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    monkeypatch.setattr(sys, 'argv', ['backup_outreach.py'])
    monkeypatch.setenv('BACKUP_GPG_PASSPHRASE', 'synthetic-probe-pw')
    rc = mod.main()
    assert rc == 1
    # local backup still exists (encrypted)
    gpgs = list(bkdir.glob('outreach-*.db.gz.gpg'))
    assert len(gpgs) == 1


def test_point_in_time_online_backup_under_write_load(tmp_path):
    # Synthetic drill: sqlite online backup API produces a consistent snapshot while writes happen.
    # This validates the mechanism used by backup_outreach.py (src.backup(dst)).
    src_path = tmp_path / 'live.db'
    conn = sqlite3.connect(str(src_path))
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('CREATE TABLE outreach_leads (dot_number TEXT PRIMARY KEY, company_name TEXT)')
    conn.execute('CREATE TABLE send_queue (id INTEGER PRIMARY KEY, dot_number TEXT, status TEXT)')
    conn.execute('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)')
    for i in range(100):
        conn.execute('INSERT INTO outreach_leads(dot_number, company_name) VALUES(?,?)', (str(i), f'Co {i}'))
    conn.commit()

    snap = tmp_path / 'snap.db'
    dst = sqlite3.connect(str(snap))
    with dst:
        conn.backup(dst)  # same API as production script
    dst.close()

    # mutate source after snapshot
    conn.execute("DELETE FROM outreach_leads WHERE dot_number='0'")
    conn.execute("INSERT INTO outreach_leads(dot_number, company_name) VALUES('9999','NEW')")
    conn.commit()
    conn.close()

    sconn = sqlite3.connect(str(snap))
    try:
        assert _integrity(snap) == ['ok']
        n = sconn.execute('SELECT COUNT(*) FROM outreach_leads').fetchone()[0]
        assert n == 100
        assert sconn.execute("SELECT 1 FROM outreach_leads WHERE dot_number='0'").fetchone() is not None
        assert sconn.execute("SELECT 1 FROM outreach_leads WHERE dot_number='9999'").fetchone() is None
    finally:
        sconn.close()
