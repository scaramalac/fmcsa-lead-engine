"""n4-01 adversarial probe: backup encryption (OC-11, verify-only).

Targets: scripts/backup_outreach.py, scripts/restore_test.py (PR #310).
Synthetic only. No production paths. No fixes.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import backup_outreach as bo  # noqa: E402
import restore_test as rt  # noqa: E402


def _make_outreach_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT, v TEXT)")
    conn.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("CREATE TABLE settings(id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO outreach_leads(dot_number, v) VALUES ('12345','lead1')")
    conn.execute("INSERT INTO send_queue(v) VALUES ('q1')")
    conn.execute("INSERT INTO settings(v) VALUES ('s1')")
    conn.commit()
    conn.close()
    return path


def _make_db(path: Path, *, table="t", rows=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, v TEXT)")
    for i in range(rows):
        conn.execute(f"INSERT INTO {table}(v) VALUES (?)", (f"row{i}",))
    conn.commit()
    conn.close()
    return path


class FakeGPG:
    """Controllable fake for subprocess.run used by backup/restore."""

    def __init__(self, *, mode="ok", stderr=b""):
        self.mode = mode
        self.stderr = stderr
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append({"args": list(args), "kwargs": dict(kwargs)})
        inp = kwargs.get("input", b"")
        check = kwargs.get("check")
        if self.mode == "missing":
            raise FileNotFoundError("gpg not found")
        if self.mode == "fail":
            err = self.stderr or b"gpg: decryption failed\n"
            if check:
                raise subprocess.CalledProcessError(2, args, output=b"", stderr=err)
            return subprocess.CompletedProcess(args, 2, b"", err)
        if self.mode == "fail_midstream":
            out = self._out_path(args)
            if out:
                Path(out).write_bytes(b"partial-ciphertext")
            err = self.stderr or b"gpg: fatal midstream\n"
            if check:
                raise subprocess.CalledProcessError(2, args, output=b"", stderr=err)
            return subprocess.CompletedProcess(args, 2, b"", err)
        # ok
        out = self._out_path(args)
        src = self._src_path(args)
        err = self.stderr or b""
        if "--decrypt" in args:
            data = Path(src).read_bytes() if src and Path(src).exists() else b""
            plain = data.replace(b"ENCRYPTED:", b"", 1)
            if out:
                Path(out).write_bytes(plain)
            return subprocess.CompletedProcess(args, 0, b"", err)
        # encrypt
        data = Path(src).read_bytes() if src and Path(src).exists() else b""
        if out:
            Path(out).write_bytes(b"ENCRYPTED:" + data)
        return subprocess.CompletedProcess(args, 0, b"", err)

    @staticmethod
    def _out_path(args):
        if "--output" in args:
            return args[args.index("--output") + 1]
        return None

    @staticmethod
    def _src_path(args):
        return args[-1] if args else None


def _patch_backup_env(monkeypatch, tmp_path, *, passphrase="test-passphrase-123", weekday=2):
    data = tmp_path / "data"
    bkdir = tmp_path / "backups"
    docs = data / "lead_documents"
    leads = data / "fmcsa_leads.db"
    outreach = data / "outreach.db"
    _make_outreach_db(outreach)
    monkeypatch.setattr(bo, "DATA", outreach)
    monkeypatch.setattr(bo, "BKDIR", bkdir)
    monkeypatch.setattr(bo, "DOCS_DIR", docs)
    monkeypatch.setattr(bo, "LEADS_DB", leads)
    monkeypatch.setattr(bo, "KEEP_LOCAL", 2)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", passphrase)

    class FakeDT:
        @staticmethod
        def utcnow():
            import datetime as _dt
            # Sunday=6, Wednesday=2
            if weekday == 6:
                return _dt.datetime(2026, 6, 14, 12, 0, 0)
            return _dt.datetime(2026, 6, 10, 12, 0, 0)

    monkeypatch.setattr(bo, "datetime", FakeDT)
    real_import = __builtins__.__import__ if hasattr(__builtins__, "__import__") else __import__

    def fake_import(name, *a, **k):
        if name == "boto3":
            raise ImportError("no boto3 in test")
        return real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", fake_import)
    return {"outreach": outreach, "bkdir": bkdir, "docs": docs, "leads": leads}


# ---------- passphrase handling / fail-closed ----------

def test_passphrase_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "env-secret")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert bo._passphrase() == "env-secret"


def test_passphrase_from_fmcsa_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    (tmp_path / "fmcsa.env").write_text("OTHER=1\nBACKUP_GPG_PASSPHRASE=\"file-secret\"\n")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert bo._passphrase() == "file-secret"


def test_passphrase_missing_returns_empty(monkeypatch, tmp_path):
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert bo._passphrase() == ""


def test_passphrase_whitespace_only_not_fail_closed(monkeypatch, tmp_path):
    """Whitespace-only passphrase is returned as-is by _passphrase(); main() treats it as present.
    This means backup is NOT fail-closed for whitespace-only secrets."""
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "   \n")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    pw = bo._passphrase()
    # INVERTED post-fix: whitespace-only is treated as missing -> empty return
    assert pw == ""


def test_main_fails_closed_when_passphrase_missing(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="")
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "nohome")
    rc = bo.main()
    assert rc == 2
    leftovers = list(paths["bkdir"].glob("*")) if paths["bkdir"].exists() else []
    plaintext = [p for p in leftovers if not p.name.endswith(".gpg")]
    assert plaintext == [], f"plaintext leftovers: {[p.name for p in plaintext]}"


# ---------- gpg failure / partial failure ----------

def test_gpg_missing_leaves_plaintext_gz(monkeypatch, tmp_path):
    """If gpg binary is missing, _encrypt raises before unlink; plaintext .gz remains."""
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret")
    fake = FakeGPG(mode="missing")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(FileNotFoundError):
        bo.main()
    names = [p.name for p in paths["bkdir"].glob("*")] if paths["bkdir"].exists() else []
    plaintext_gz = [n for n in names if n.endswith(".db.gz") and not n.endswith(".gpg")]
    # INVERTED post-fix: fail-closed cleanup removes plaintext AND partial .gpg on gpg failure
    assert not plaintext_gz, f"plaintext .gz must never survive gpg failure: {names}"
    assert not [n for n in names if n.endswith(".gpg")], f"partial .gpg must not survive: {names}"


def test_gpg_midstream_failure_leaves_plaintext_gz(monkeypatch, tmp_path):
    """On gpg mid-stream failure, source .gz is not unlinked; partial .gpg may exist."""
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret")
    fake = FakeGPG(mode="fail_midstream")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    names = [p.name for p in paths["bkdir"].glob("*")] if paths["bkdir"].exists() else []
    plaintext_gz = [n for n in names if n.endswith(".db.gz") and not n.endswith(".gpg")]
    # INVERTED post-fix: fail-closed cleanup on midstream failure too
    assert not plaintext_gz, f"plaintext .gz must never survive midstream gpg failure: {names}"
    assert not [n for n in names if n.endswith(".gpg")], f"partial .gpg must not survive: {names}"


def test_encrypt_uses_passphrase_fd_not_argv(monkeypatch, tmp_path):
    src = tmp_path / "x.db.gz"
    src.write_bytes(b"data")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo._encrypt(src, "super-secret")
    call = fake.calls[0]
    argv = call["args"]
    assert "--passphrase-fd" in argv
    assert "0" in argv
    assert "super-secret" not in " ".join(argv)
    assert call["kwargs"]["input"] == b"super-secret"


def test_encrypt_unlinks_plaintext_only_after_success(monkeypatch, tmp_path):
    src = tmp_path / "x.db.gz"
    src.write_bytes(b"data")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo._encrypt(src, "pw")
    assert not src.exists()
    assert (tmp_path / "x.db.gz.gpg").exists()


def test_encrypt_does_not_unlink_plaintext_on_failure(monkeypatch, tmp_path):
    src = tmp_path / "x.db.gz"
    src.write_bytes(b"data")
    fake = FakeGPG(mode="fail")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo._encrypt(src, "pw")
    # INVERTED post-fix: plaintext never survives a failed encryption
    assert not src.exists()
    assert not (tmp_path / "x.db.gz.gpg").exists()


# ---------- happy path: no plaintext ----------

def test_happy_path_no_plaintext_left(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=2)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    rc = bo.main()
    assert rc == 1  # S3 upload fails (no boto3) but local encrypted backup created
    names = [p.name for p in paths["bkdir"].glob("**/*") if p.is_file()]
    plaintext = [n for n in names if not n.endswith(".gpg")]
    assert plaintext == [], f"plaintext leftovers: {names}"
    assert any(n.startswith("outreach-") and n.endswith(".db.gz.gpg") for n in names)


def test_docs_backup_no_plaintext_left(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=2)
    paths["docs"].mkdir(parents=True, exist_ok=True)
    (paths["docs"] / "signed.pdf").write_bytes(b"%PDF-1.4 fake")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    names = [p.name for p in paths["bkdir"].glob("*") if p.is_file()]
    plaintext = [n for n in names if not n.endswith(".gpg")]
    assert plaintext == [], f"plaintext leftovers: {names}"
    assert any("lead-docs-" in n and n.endswith(".tar.gz.gpg") for n in names)


def test_leads_registry_weekly_no_plaintext_left(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=6)
    _make_db(paths["leads"], table="carriers")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    names = [p.name for p in paths["bkdir"].glob("*") if p.is_file()]
    plaintext = [n for n in names if not n.endswith(".gpg")]
    assert plaintext == [], f"plaintext leftovers: {names}"
    assert any(n.startswith("leads-") and n.endswith(".db.gz.gpg") for n in names)


def test_docs_encrypt_failure_leaves_plaintext_tarball(monkeypatch, tmp_path):
    """Outreach encrypt succeeds but docs encrypt fails => plaintext docs tarball lingers."""
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=2)
    paths["docs"].mkdir(parents=True, exist_ok=True)
    (paths["docs"] / "signed.pdf").write_bytes(b"%PDF-1.4 fake")

    class FailOnDocs(FakeGPG):
        def __call__(self, args, **kwargs):
            if args[:1] == ["gpg"] and any("lead-docs" in str(a) for a in args):
                old = self.mode
                self.mode = "fail"
                try:
                    return FakeGPG.__call__(self, args, **kwargs)
                finally:
                    self.mode = old
            return super().__call__(args, **kwargs)

    fake = FailOnDocs(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    names = [p.name for p in paths["bkdir"].glob("*") if p.is_file()]
    plaintext_docs = [n for n in names if n.startswith("lead-docs-") and n.endswith(".tar.gz") and not n.endswith(".gpg")]
    # INVERTED post-fix: docs plaintext never survives encrypt failure
    assert not plaintext_docs, f"docs plaintext tarball must never survive encrypt failure: {names}"
    assert not [n for n in names if n.startswith("lead-docs-") and n.endswith(".gpg")], f"partial docs .gpg must not survive: {names}"


def test_leads_encrypt_failure_leaves_plaintext_gz(monkeypatch, tmp_path):
    """Registry encrypt fails => plaintext leads .db.gz lingers."""
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=6)
    _make_db(paths["leads"], table="carriers")

    class FailOnLeads(FakeGPG):
        def __call__(self, args, **kwargs):
            if args[:1] == ["gpg"] and any("leads-" in str(a) and str(a).endswith(".db.gz") for a in args):
                old = self.mode
                self.mode = "fail"
                try:
                    return FakeGPG.__call__(self, args, **kwargs)
                finally:
                    self.mode = old
            return super().__call__(args, **kwargs)

    fake = FailOnLeads(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    names = [p.name for p in paths["bkdir"].glob("*") if p.is_file()]
    plaintext = [n for n in names if n.startswith("leads-") and n.endswith(".db.gz") and not n.endswith(".gpg")]
    # INVERTED post-fix: leads plaintext never survives encrypt failure
    assert not plaintext, f"leads plaintext must never survive encrypt failure: {names}"
    assert not [n for n in names if n.startswith("leads-") and n.endswith(".gpg")], f"partial leads .gpg must not survive: {names}"


# ---------- rotation / mixed states ----------

def test_rotation_removes_legacy_plaintext_and_bounds_encrypted(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=2)
    paths["bkdir"].mkdir(parents=True, exist_ok=True)
    for i in range(4):
        (paths["bkdir"] / f"outreach-2026010{i}-000000.db.gz.gpg").write_bytes(b"x")
        (paths["bkdir"] / f"outreach-2026010{i}-000000.db.gz").write_bytes(b"plaintext")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    names = sorted(p.name for p in paths["bkdir"].glob("outreach-*") if p.is_file())
    gpgs = [n for n in names if n.endswith(".db.gz.gpg")]
    plains = [n for n in names if n.endswith(".db.gz") and not n.endswith(".gpg")]
    assert plains == [], f"legacy plaintext should be removed: {plains}"
    assert len(gpgs) <= 3  # KEEP_LOCAL=2 plus the just-created one


def test_rotation_mixed_state_orphan_plaintext_removed(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="secret", weekday=2)
    paths["bkdir"].mkdir(parents=True, exist_ok=True)
    (paths["bkdir"] / "outreach-20250101-000000.db.gz").write_bytes(b"old-plaintext")
    (paths["bkdir"] / "lead-docs-20250101-000000.tar.gz").write_bytes(b"old-plaintext-docs")
    (paths["bkdir"] / "leads-20250101-000000.db.gz").write_bytes(b"old-plaintext-leads")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    leftovers = [p.name for p in paths["bkdir"].glob("*") if p.is_file() and not p.name.endswith(".gpg")]
    assert leftovers == [], f"legacy plaintext files should be cleaned: {leftovers}"


# ---------- restore_test integrity gate / bypass ----------

def test_restore_accepts_valid_backup(monkeypatch, tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    good = bdir / "outreach-20260610-000000.db"
    _make_outreach_db(good)
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert rc == 0
    assert result["pass"] is True


def test_restore_rejects_corrupt_db(monkeypatch, tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    (bdir / "outreach-20260610-000000.db").write_bytes(b"not a sqlite db")
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert rc != 0
    assert result["pass"] is False


def test_restore_rejects_missing_required_tables(monkeypatch, tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    wrong = bdir / "outreach-20260610-000000.db"
    conn = sqlite3.connect(str(wrong))
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
    conn.execute("INSERT INTO outreach_leads VALUES ('123')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert rc != 0
    assert result["pass"] is False
    assert any("missing tables" in s.lower() for s in result["steps"])


def test_restore_schema_mismatch_missing_dot_number_fails(monkeypatch, tmp_path):
    """Has required table names + integrity ok, but outreach_leads lacks dot_number => fails on read."""
    bdir = tmp_path / "backups"
    bdir.mkdir()
    wrong = bdir / "outreach-20260610-000000.db"
    conn = sqlite3.connect(str(wrong))
    conn.execute("CREATE TABLE outreach_leads(wrong_col TEXT)")
    conn.execute("CREATE TABLE send_queue(wrong_col TEXT)")
    conn.execute("CREATE TABLE settings(wrong_col TEXT)")
    conn.execute("INSERT INTO outreach_leads VALUES ('x')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert rc != 0
    assert result["pass"] is False
    assert any("no such column: dot_number" in s for s in result["steps"])


def test_restore_integrity_gate_bypass_semantically_wrong_but_compatible_schema(monkeypatch, tmp_path):
    """Passes integrity_check + required table names + dot_number readable, but semantically wrong.
    Documents bypass: no schema/value validation beyond those checks."""
    bdir = tmp_path / "backups"
    bdir.mkdir()
    wrong = bdir / "outreach-20260610-000000.db"
    conn = sqlite3.connect(str(wrong))
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")
    conn.execute("CREATE TABLE send_queue(id INTEGER)")
    conn.execute("CREATE TABLE settings(k TEXT)")
    conn.execute("INSERT INTO outreach_leads VALUES ('NOT_A_REAL_DOT')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert rc == 0
    assert result["pass"] is True


def test_restore_accepts_plaintext_unencrypted_backup(monkeypatch, tmp_path):
    """restore_test will restore a plaintext .db backup (no .gpg). This means an attacker who
    plants a plaintext backup file is accepted if it passes integrity/schema-min checks."""
    bdir = tmp_path / "backups"
    bdir.mkdir()
    plain = bdir / "outreach-20260610-000000.db"
    _make_outreach_db(plain)
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert rc == 0
    assert result["pass"] is True
    assert any("copied" in s for s in result["steps"])


def test_restore_encrypted_missing_passphrase_uses_empty(monkeypatch, tmp_path):
    """restore_test reads passphrase from env/file; if missing it passes empty bytes to gpg.
    It does not fail-closed before calling gpg."""
    bdir = tmp_path / "backups"
    bdir.mkdir()
    enc = bdir / "outreach-20260610-000000.db.gz.gpg"
    # build a fake encrypted payload that our fake gpg can "decrypt"
    raw = tmp_path / "raw.db"
    _make_outreach_db(raw)
    gz = tmp_path / "raw.db.gz"
    with open(raw, "rb") as fi, gzip.open(gz, "wb") as fo:
        fo.write(fi.read())
    enc.write_bytes(b"ENCRYPTED:" + gz.read_bytes())

    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "nohome")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(rt.subprocess, "run", fake)
    rt.main()
    assert fake.calls, "gpg should have been called"
    assert fake.calls[0]["kwargs"]["input"] == b""  # empty passphrase passed


# ---------- passphrase / leak surface ----------

def test_no_passphrase_on_command_line_in_backup(monkeypatch, tmp_path):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="TOPSECRET", weekday=2)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    for call in fake.calls:
        argv = " ".join(str(a) for a in call["args"])
        assert "TOPSECRET" not in argv
        assert "--passphrase " not in argv
        assert "--passphrase=" not in argv


def test_gpg_stderr_attached_to_exception_on_failure(monkeypatch, tmp_path):
    """capture_output=True means stderr is attached to CalledProcessError (can leak if logged)."""
    src = tmp_path / "x.db.gz"
    src.write_bytes(b"data")
    secret = b"super-secret-passphrase"
    fake = FakeGPG(mode="fail", stderr=b"gpg: bad passphrase: " + secret)
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError) as ei:
        bo._encrypt(src, secret.decode())
    assert secret in (ei.value.stderr or b"")
    assert secret.decode() not in " ".join(fake.calls[0]["args"])


def test_main_logs_do_not_include_passphrase(monkeypatch, tmp_path, caplog):
    paths = _patch_backup_env(monkeypatch, tmp_path, passphrase="TOPSECRET", weekday=2)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    import logging
    with caplog.at_level(logging.INFO):
        bo.main()
    assert "TOPSECRET" not in caplog.text


def test_restore_gpg_failure_result_does_not_leak_passphrase(monkeypatch, tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    enc = bdir / "outreach-20260610-000000.db.gz.gpg"
    enc.write_bytes(b"ENCRYPTED:dummy")
    monkeypatch.setattr(rt, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(rt, "SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(rt, "RESULT_FILE", str(tmp_path / "result.json"))
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "TOPSECRET")
    fake = FakeGPG(mode="fail", stderr=b"gpg: passphrase TOPSECRET rejected")
    monkeypatch.setattr(rt.subprocess, "run", fake)
    rc = rt.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["pass"] is False
    # result.json steps should not contain the passphrase (stderr is captured by subprocess, not written to steps)
    assert "TOPSECRET" not in json.dumps(result)
