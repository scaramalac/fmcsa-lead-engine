"""n5-04 backup hardening round-3 probe (OC-12). Verify-only, no fixes."""
import gzip
import importlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _make_source_db(path):
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE leads(id INTEGER PRIMARY KEY, name TEXT, email TEXT)")
    conn.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, lead_id INTEGER, kind TEXT)")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    for i in range(10):
        conn.execute("INSERT INTO leads(name,email) VALUES(?,?)", (f"name{i}", f"u{i}@x.com"))
    for i in range(15):
        conn.execute("INSERT INTO events(lead_id,kind) VALUES(?,?)", (i % 10 + 1, "sent"))
    conn.execute("INSERT INTO settings(key,value) VALUES('a','1')")
    conn.commit()
    conn.close()


def _import_backup_module():
    mod = importlib.import_module("scripts.backup_outreach")
    return importlib.reload(mod)


def _setup_common(tmp_path, monkeypatch, backup_mod):
    src = tmp_path / "outreach.db"
    _make_source_db(src)
    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(backup_mod, "DATA", src)
    monkeypatch.setattr(backup_mod, "BKDIR", backup_dir)
    monkeypatch.setattr(backup_mod, "DOCS_DIR", tmp_path / "no-docs")
    monkeypatch.setattr(backup_mod, "LEADS_DB", tmp_path / "no-leads.db")
    monkeypatch.setattr(backup_mod, "BUCKET", "test-bucket")
    monkeypatch.setitem(sys.modules, "boto3", None)
    return src, backup_dir


def _assert_no_plaintext_left(backup_dir):
    if not backup_dir.exists():
        return
    bad = list(backup_dir.glob("outreach-*.db")) + list(backup_dir.glob("outreach-*.db.gz")) + list(backup_dir.glob("*.tmp")) + list(backup_dir.glob("*.partial"))
    assert bad == [], f"plaintext/partial leftovers: {[p.name for p in bad]}"


# 1) whitespace-only passphrase handling

def test_whitespace_only_env_passphrase_refused_fail_closed(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "   \n\t  ")
    monkeypatch.setattr(backup_mod.Path, "home", staticmethod(lambda: tmp_path / "nohome"))

    rc = backup_mod.main()
    assert rc == 2
    _assert_no_plaintext_left(backup_dir)
    assert not list(backup_dir.glob("*.gpg"))


def test_whitespace_only_envfile_passphrase_refused_fail_closed(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    (home / "fmcsa.env").write_text("BACKUP_GPG_PASSPHRASE='   \t  '\n", encoding="utf-8")
    monkeypatch.setattr(backup_mod.Path, "home", staticmethod(lambda: home))

    rc = backup_mod.main()
    assert rc == 2
    _assert_no_plaintext_left(backup_dir)
    assert not list(backup_dir.glob("*.gpg"))


# 2) gpg-present-but-failing paths

def test_gpg_nonzero_exit_no_plaintext_left(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    real_run = subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd and str(cmd[0]).endswith("gpg"):
            out = Path(cmd[cmd.index("--output") + 1])
            out.write_bytes(b"partial-ciphertext")
            raise subprocess.CalledProcessError(2, cmd, output=b"", stderr=b"gpg: encryption failed")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        backup_mod.main()

    _assert_no_plaintext_left(backup_dir)
    assert not list(backup_dir.glob("*.gpg")), "partial .gpg must not survive gpg failure"


def test_gpg_missing_binary_no_plaintext_left(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    real_run = subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd and str(cmd[0]).endswith("gpg"):
            raise FileNotFoundError("gpg not found")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    with pytest.raises(FileNotFoundError):
        backup_mod.main()

    _assert_no_plaintext_left(backup_dir)
    assert not list(backup_dir.glob("*.gpg"))


# 3) partial-write / rotation races

def test_partial_gpg_write_on_exception_removed(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    real_run = subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd and str(cmd[0]).endswith("gpg"):
            out = Path(cmd[cmd.index("--output") + 1])
            out.write_bytes(b"NOT-A-REAL-GPG-HEADER-partial")
            raise RuntimeError("simulated mid-encrypt crash")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError):
        backup_mod.main()

    _assert_no_plaintext_left(backup_dir)
    gpgs = list(backup_dir.glob("*.gpg")) if backup_dir.exists() else []
    assert gpgs == [], [p.name for p in gpgs]


# 4) symlink attacks on backup dir

@pytest.mark.xfail(strict=True, reason="confirmed vuln: backup follows symlink on gz output and overwrites victim with plaintext gzipped DB; cleanup removes symlink but leaked plaintext remains at victim path")
def test_symlinked_gz_target_does_not_overwrite_victim_with_plaintext(tmp_path, monkeypatch):
    """CONFIRMED VULN (n5-04/OC-12): pre-created gz symlink is followed by gzip.open('wb'),
    overwriting victim with gzipped DB plaintext before encryption. On gpg failure cleanup
    unlinks the symlink but victim already contains leaked backup bytes (plaintext at rest)."""
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    backup_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    victim = tmp_path / "victim.txt"
    victim.write_text("SECRET-PLAINTEXT", encoding="utf-8")

    class FakeDT:
        @staticmethod
        def utcnow():
            class _D:
                def strftime(self, fmt):
                    return "20990101-000000"
                def weekday(self):
                    return 0
            return _D()
    monkeypatch.setattr(backup_mod, "datetime", FakeDT)

    target_gz = backup_dir / "outreach-20990101-000000.db.gz"
    try:
        target_gz.symlink_to(victim)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"symlinks not supported in this environment: {e}")

    real_run = subprocess.run
    def fake_run(cmd, *a, **k):
        if cmd and str(cmd[0]).endswith("gpg"):
            out = Path(cmd[cmd.index("--output") + 1])
            out.write_bytes(b"partial")
            raise subprocess.CalledProcessError(2, cmd, stderr=b"fail")
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)

    with pytest.raises(subprocess.CalledProcessError):
        backup_mod.main()

    # Secure expectation (currently violated): victim must not be overwritten with backup bytes.
    assert victim.read_text(encoding="utf-8") == "SECRET-PLAINTEXT"
    assert not (backup_dir / "outreach-20990101-000000.db.gz.gpg").exists()


# 5) disk-full mid-encrypt

def test_disk_full_mid_encrypt_no_plaintext_left(tmp_path, monkeypatch):
    backup_mod = _import_backup_module()
    src, backup_dir = _setup_common(tmp_path, monkeypatch, backup_mod)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "synthetic-test-pw")

    real_run = subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd and str(cmd[0]).endswith("gpg"):
            out = Path(cmd[cmd.index("--output") + 1])
            try:
                out.write_bytes(b"partial")
            except Exception:
                pass
            raise OSError(28, "No space left on device")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    with pytest.raises(OSError):
        backup_mod.main()

    _assert_no_plaintext_left(backup_dir)
    assert not list(backup_dir.glob("*.gpg"))
