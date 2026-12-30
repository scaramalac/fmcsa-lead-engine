"""n4-01 backup encryption adversarial probe (OC-4). Verify-only.
Synthetic drills only. No production paths, no real S3, no real gpg required.
"""
from __future__ import annotations

import gzip
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backup_outreach as b
import restore_test as r


def _db(path: Path, *, rows: int = 1, schema: str = "normal", corrupt: str = ""):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    if schema == "normal":
        conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
        conn.execute("CREATE TABLE send_queue(id INTEGER)")
        conn.execute("CREATE TABLE settings(key TEXT)")
        for i in range(rows):
            conn.execute("INSERT INTO outreach_leads(dot_number) VALUES(?)", (f"D{i}",))
    elif schema == "missing_tables":
        conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
        conn.execute("INSERT INTO outreach_leads(dot_number) VALUES('D0')")
    elif schema == "semantically_wrong":
        conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
        conn.execute("CREATE TABLE send_queue(id INTEGER)")
        conn.execute("CREATE TABLE settings(key TEXT)")
        conn.execute("INSERT INTO outreach_leads(dot_number) VALUES('NOT_A_REAL_DOT')")
        conn.execute("INSERT INTO settings(key) VALUES('corrupted_marker')")
    conn.commit()
    conn.close()
    if corrupt == "truncate":
        data = path.read_bytes()
        path.write_bytes(data[:1024])
    elif corrupt == "header":
        data = path.read_bytes()
        path.write_bytes(b"NOTSQLITE" + data[9:])


def _install_fake_gpg(monkeypatch, tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    py = bin_dir / "gpg_fake.py"
    py.write_text(
        "import os, sys, pathlib\n"
        "args=sys.argv[1:]\n"
        "pw = sys.stdin.buffer.read()\n"
        "mode = None\nout = None\ninp = None\ni=0\n"
        "while i < len(args):\n"
        "    a=args[i]\n"
        "    if a == '--symmetric':\n        mode='enc'\n"
        "    elif a == '--decrypt':\n        mode='dec'\n"
        "    elif a == '--output':\n        i+=1; out=args[i]\n"
        "    elif a.startswith('--passphrase-fd'):\n        pass\n"
        "    elif a in ('--batch','--yes','--cipher-algo','AES256','0'):\n        pass\n"
        "    elif not a.startswith('-'):\n        inp=a\n"
        "    i+=1\n"
        "if os.environ.get('FAKE_GPG_FAIL') == '1':\n"
        "    sys.stderr.write('gpg: simulated failure\\n'); sys.exit(2)\n"
        "if os.environ.get('FAKE_GPG_FAIL_AFTER_WRITE') == '1' and out:\n"
        "    pathlib.Path(out).write_bytes(b'PARTIAL')\n"
        "    sys.stderr.write('gpg: midstream failure\\n'); sys.exit(2)\n"
        "if os.environ.get('FAKE_GPG_LEAK') == '1':\n"
        "    sys.stderr.write('leaked=' + pw.decode('utf-8','ignore') + '\\n'); sys.exit(2)\n"
        "if mode=='enc':\n"
        "    data=pathlib.Path(inp).read_bytes()\n"
        "    pathlib.Path(out).write_bytes(b'GPG1:' + pw + b'\\n' + data)\n"
        "    sys.exit(0)\n"
        "if mode=='dec':\n"
        "    blob=pathlib.Path(inp).read_bytes()\n"
        "    if not blob.startswith(b'GPG1:'):\n"
        "        sys.stderr.write('gpg: bad ciphertext\\n'); sys.exit(2)\n"
        "    expected, data = blob[len(b'GPG1:'):].split(b'\\n',1)\n"
        "    if pw != expected:\n"
        "        sys.stderr.write('gpg: decryption failed: Bad session key\\n'); sys.exit(2)\n"
        "    pathlib.Path(out).write_bytes(data)\n"
        "    sys.exit(0)\n"
        "sys.stderr.write('gpg: unknown mode\\n'); sys.exit(2)\n",
        encoding="utf-8",
    )
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if cmd and isinstance(cmd, (list, tuple)) and cmd[0] == "gpg":
            cmd = [sys.executable, str(py)] + list(cmd[1:])
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(b.subprocess, "run", fake_run)
    monkeypatch.setattr(r.subprocess, "run", fake_run)
    for k, v in env.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    return py


def _set_backup_paths(monkeypatch, tmp_path):
    data = tmp_path / "data"
    bk = tmp_path / "backups"
    docs = tmp_path / "docs"
    monkeypatch.setattr(b, "DATA", data / "outreach.db")
    monkeypatch.setattr(b, "BKDIR", bk)
    monkeypatch.setattr(b, "DOCS_DIR", docs)
    monkeypatch.setattr(b, "LEADS_DB", data / "leads.db")
    return data, bk, docs


class _FakeS3:
    def __init__(self):
        self.uploads = []

    def head_bucket(self, Bucket):
        return {}

    def create_bucket(self, **kw):
        return {}

    def put_public_access_block(self, **kw):
        return {}

    def upload_file(self, Filename, Bucket, Key):
        self.uploads.append((Path(Filename).name, Bucket, Key))

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": []}

    def delete_object(self, **kw):
        return {}


def _install_fake_boto3(monkeypatch):
    s3 = _FakeS3()
    monkeypatch.setitem(sys.modules, "boto3", type("M", (), {"client": staticmethod(lambda *a, **k: s3)}))
    return s3


def _set_dt(monkeypatch, year, month, day):
    class FakeDT:
        @staticmethod
        def utcnow():
            from datetime import datetime

            return datetime(year, month, day, 12, 0, 0)

    monkeypatch.setattr(b, "datetime", FakeDT)


def test_missing_passphrase_fails_closed_no_plaintext(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.setattr(b.Path, "home", staticmethod(lambda: tmp_path / "nohome"))
    _db(b.DATA)

    rc = b.main()

    assert rc == 2
    assert list(bk.glob("*.db")) == []
    assert list(bk.glob("*.gz")) == []
    assert list(bk.glob("*.gpg")) == []


def test_whitespace_only_passphrase_is_not_treated_as_missing(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    # env path returns raw value; whitespace-only is truthy so NOT fail-closed.
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "   \n\t  ")
    monkeypatch.setattr(b.Path, "home", staticmethod(lambda: tmp_path / "nohome"))
    _install_fake_gpg(monkeypatch, tmp_path)
    _db(b.DATA)
    _install_fake_boto3(monkeypatch)
    _set_dt(monkeypatch, 2026, 12, 29)

    rc = b.main()

    # INVERTED post-fix: whitespace-only treated as missing -> fail-closed rc 2, no artifacts
    assert rc == 2
    names = [p.name for p in bk.iterdir()] if bk.exists() else []
    assert not any(n.endswith('.db.gz') or n.endswith('.db.gz.gpg') for n in names), names


def test_happy_path_encrypts_all_artifacts_and_uploads_only_gpg(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path)
    _db(b.DATA)
    docs.mkdir()
    (docs / "signed.pdf").write_bytes(b"%PDF-FAKE")
    _db(b.LEADS_DB)
    s3 = _install_fake_boto3(monkeypatch)
    _set_dt(monkeypatch, 2026, 12, 27)

    rc = b.main()

    assert rc == 0
    names = [p.name for p in bk.iterdir()]
    assert any(n.startswith("outreach-") and n.endswith(".db.gz.gpg") for n in names)
    assert any(n.startswith("lead-docs-") and n.endswith(".tar.gz.gpg") for n in names)
    assert any(n.startswith("leads-") and n.endswith(".db.gz.gpg") for n in names)
    assert not list(bk.glob("*.db"))
    assert not [p for p in bk.glob("*.gz") if not p.name.endswith(".gpg")]
    assert not [p for p in bk.glob("*.tar.gz") if not p.name.endswith(".gpg")]
    assert s3.uploads
    assert all(name.endswith(".gpg") for name, _, _ in s3.uploads)


def test_gpg_missing_leaves_plaintext_gz_unencrypted(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    real_run = subprocess.run

    def boom(cmd, *a, **kw):
        if cmd and isinstance(cmd, (list, tuple)) and cmd[0] == "gpg":
            raise FileNotFoundError("gpg not found")
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(b.subprocess, "run", boom)
    _db(b.DATA)

    with pytest.raises(FileNotFoundError):
        b.main()

    plaintext = [p for p in bk.glob("outreach-*.db.gz") if not p.name.endswith(".gpg")]
    encrypted = list(bk.glob("*.gpg"))
    # INVERTED post-fix: plaintext never survives; partial output cleaned
    assert len(plaintext) == 0
    assert encrypted == []


def test_gpg_midstream_failure_leaves_plaintext_gz(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path, FAKE_GPG_FAIL_AFTER_WRITE="1")
    _db(b.DATA)

    with pytest.raises(subprocess.CalledProcessError):
        b.main()

    plaintext = [p for p in bk.glob("outreach-*.db.gz") if not p.name.endswith(".gpg")]
    # INVERTED post-fix: plaintext never survives midstream failure; partial .gpg removed
    assert len(plaintext) == 0
    assert len(list(bk.glob("*.gpg"))) == 0


def test_rotation_removes_legacy_plaintext_and_caps_encrypted(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path)
    _db(b.DATA)
    bk.mkdir(parents=True, exist_ok=True)
    for i in range(16):
        (bk / f"outreach-20260101-0000{i:02d}.db.gz").write_bytes(b"plain")
        (bk / f"outreach-20260101-0100{i:02d}.db.gz.gpg").write_bytes(b"enc")
        (bk / f"lead-docs-20260101-0000{i:02d}.tar.gz").write_bytes(b"plain")
        (bk / f"lead-docs-20260101-0100{i:02d}.tar.gz.gpg").write_bytes(b"enc")
        (bk / f"leads-20260101-0000{i:02d}.db.gz").write_bytes(b"plain")
    _install_fake_boto3(monkeypatch)
    _set_dt(monkeypatch, 2026, 12, 29)

    rc = b.main()
    assert rc == 0

    assert list(bk.glob("outreach-*.db.gz")) == []
    assert list(bk.glob("lead-docs-*.tar.gz")) == []
    assert list(bk.glob("leads-*.db.gz")) == []
    assert len(sorted(bk.glob("outreach-*.db.gz.gpg"))) <= b.KEEP_LOCAL
    assert len(sorted(bk.glob("lead-docs-*.tar.gz.gpg"))) <= b.KEEP_LOCAL


def test_restore_rejects_missing_required_tables(tmp_path, monkeypatch):
    bk = tmp_path / "backups"
    scratch = tmp_path / "scratch"
    result = tmp_path / "result.json"
    bk.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(r, "BACKUP_DIR", str(bk))
    monkeypatch.setattr(r, "SCRATCH", str(scratch))
    monkeypatch.setattr(r, "RESULT_FILE", str(result))
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path)

    bad = scratch / "bad.db"
    _db(bad, schema="missing_tables")
    gz = scratch / "bad.db.gz"
    with open(bad, "rb") as fi, gzip.open(gz, "wb") as fo:
        fo.write(fi.read())
    enc = bk / "outreach-20261229-000000.db.gz.gpg"
    subprocess.run(["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256", "--passphrase-fd", "0", "--output", str(enc), str(gz)], input=b"test-passphrase", check=True)

    rc = r.main()
    payload = json.loads(result.read_text())
    assert rc == 1
    assert payload["pass"] is False
    assert any("missing tables" in s.lower() for s in payload["steps"])


def test_restore_rejects_corrupt_db_integrity_check(tmp_path, monkeypatch):
    bk = tmp_path / "backups"
    scratch = tmp_path / "scratch"
    result = tmp_path / "result.json"
    bk.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(r, "BACKUP_DIR", str(bk))
    monkeypatch.setattr(r, "SCRATCH", str(scratch))
    monkeypatch.setattr(r, "RESULT_FILE", str(result))
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path)

    bad = scratch / "bad.db"
    _db(bad, schema="normal", corrupt="header")
    gz = scratch / "bad.db.gz"
    with open(bad, "rb") as fi, gzip.open(gz, "wb") as fo:
        fo.write(fi.read())
    enc = bk / "outreach-20261229-000000.db.gz.gpg"
    subprocess.run(["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256", "--passphrase-fd", "0", "--output", str(enc), str(gz)], input=b"test-passphrase", check=True)

    rc = r.main()
    payload = json.loads(result.read_text())
    assert rc == 1
    assert payload["pass"] is False
    assert any("integrity_check" in s.lower() or "fail" in s.lower() for s in payload["steps"])


def test_restore_integrity_gate_bypassed_by_semantically_wrong_db(tmp_path, monkeypatch):
    bk = tmp_path / "backups"
    scratch = tmp_path / "scratch"
    result = tmp_path / "result.json"
    bk.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(r, "BACKUP_DIR", str(bk))
    monkeypatch.setattr(r, "SCRATCH", str(scratch))
    monkeypatch.setattr(r, "RESULT_FILE", str(result))
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path)

    bad = scratch / "bad.db"
    _db(bad, schema="semantically_wrong")
    gz = scratch / "bad.db.gz"
    with open(bad, "rb") as fi, gzip.open(gz, "wb") as fo:
        fo.write(fi.read())
    enc = bk / "outreach-20261229-000000.db.gz.gpg"
    subprocess.run(["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256", "--passphrase-fd", "0", "--output", str(enc), str(gz)], input=b"test-passphrase", check=True)

    rc = r.main()
    payload = json.loads(result.read_text())
    # Adversarial finding: passes integrity_check + required tables + one row => PASS despite wrong meaning.
    assert rc == 0
    assert payload["pass"] is True
    assert any("integrity_check ok" in s for s in payload["steps"])


def test_restore_accepts_valid_encrypted_backup(tmp_path, monkeypatch):
    bk = tmp_path / "backups"
    scratch = tmp_path / "scratch"
    result = tmp_path / "result.json"
    bk.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(r, "BACKUP_DIR", str(bk))
    monkeypatch.setattr(r, "SCRATCH", str(scratch))
    monkeypatch.setattr(r, "RESULT_FILE", str(result))
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "test-passphrase")
    _install_fake_gpg(monkeypatch, tmp_path)

    good = scratch / "good.db"
    _db(good, schema="normal")
    gz = scratch / "good.db.gz"
    with open(good, "rb") as fi, gzip.open(gz, "wb") as fo:
        fo.write(fi.read())
    enc = bk / "outreach-20261229-000000.db.gz.gpg"
    subprocess.run(["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256", "--passphrase-fd", "0", "--output", str(enc), str(gz)], input=b"test-passphrase", check=True)

    rc = r.main()
    payload = json.loads(result.read_text())
    assert rc == 0
    assert payload["pass"] is True


def test_passphrase_not_in_argv_on_gpg_failure_but_stderr_captured(tmp_path, monkeypatch):
    data, bk, docs = _set_backup_paths(monkeypatch, tmp_path)
    secret = "SUPER_SECRET_PASSPHRASE_123"
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", secret)
    _install_fake_gpg(monkeypatch, tmp_path, FAKE_GPG_LEAK="1")
    _db(b.DATA)

    with pytest.raises(subprocess.CalledProcessError) as ei:
        b.main()
    err = ei.value
    rendered_cmd = repr(err.cmd)
    assert secret not in rendered_cmd
    assert "--passphrase-fd" in err.cmd
    stderr = err.stderr or b""
    stderr_text = stderr.decode("utf-8", "ignore") if isinstance(stderr, (bytes, bytearray)) else str(stderr)
    # Finding: capture_output=True attaches gpg stderr to exception object; any leaked secret would be captured.
    assert secret in stderr_text
