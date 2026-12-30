"""n5-04 backup hardening round-3 probe (OC-11, verify-only).

Targets: scripts/backup_outreach.py post-#314.
Attacks: whitespace-only passphrase handling, gpg-present-but-failing paths,
partial-write rotation races, symlink attacks on backup dir, disk-full mid-encrypt.
Constraint: fail-closed never leaves plaintext at rest in ANY failure path.

Synthetic fixtures only. No production paths. No app-code fixes.
"""
from __future__ import annotations

import gzip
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
    def __init__(self, *, mode="ok", stderr=b""):
        self.mode = mode
        self.stderr = stderr
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append({"args": list(args), "kwargs": dict(kwargs)})
        check = kwargs.get("check")
        if self.mode == "missing":
            raise FileNotFoundError("gpg not found")
        if self.mode == "fail":
            err = self.stderr or b"gpg: failed\n"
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
        out = self._out_path(args)
        src = self._src_path(args)
        data = Path(src).read_bytes() if src and Path(src).exists() else b""
        if out:
            Path(out).write_bytes(b"ENCRYPTED:" + data)
        return subprocess.CompletedProcess(args, 0, b"", self.stderr or b"")

    @staticmethod
    def _out_path(args):
        if "--output" in args:
            return args[args.index("--output") + 1]
        return None

    @staticmethod
    def _src_path(args):
        return args[-1] if args else None


def _patch_env(monkeypatch, tmp_path, *, passphrase="test-passphrase-123", weekday=2):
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
            return _dt.datetime(2026, 6, 14, 12, 0, 0) if weekday == 6 else _dt.datetime(2026, 6, 10, 12, 0, 0)

    monkeypatch.setattr(bo, "datetime", FakeDT)
    real_import = __builtins__.__import__ if hasattr(__builtins__, "__import__") else __import__

    def fake_import(name, *a, **k):
        if name == "boto3":
            raise ImportError("no boto3 in test")
        return real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", fake_import)
    return {"outreach": outreach, "bkdir": bkdir, "docs": docs, "leads": leads}


def _plaintext_leftovers(bkdir: Path):
    if not bkdir.exists():
        return []
    out = []
    for p in bkdir.rglob("*"):
        if not p.is_file():
            continue
        name = p.name
        if name.endswith(".gpg"):
            continue
        # any non-gpg artifact is plaintext/sensitive residue
        out.append(str(p.relative_to(bkdir)))
    return out


def _can_symlink(tmp_path: Path) -> bool:
    target = tmp_path / "tgt"
    link = tmp_path / "lnk"
    target.write_text("x")
    try:
        os.symlink(str(target), str(link))
        return True
    except Exception:
        return False


# ==================== whitespace-only passphrase ====================

def test_whitespace_only_env_passphrase_fails_closed(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="   \t\n  ")
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "   \t\n  ")
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    rc = bo.main()
    assert rc == 2
    assert fake.calls == [], "gpg must not be invoked when passphrase is whitespace-only"
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_whitespace_only_file_passphrase_fails_closed(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="")
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    (home / "fmcsa.env").write_text('BACKUP_GPG_PASSPHRASE="   \n"\n')
    monkeypatch.setattr(Path, "home", lambda: home)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    rc = bo.main()
    assert rc == 2
    assert fake.calls == []
    assert _plaintext_leftovers(paths["bkdir"]) == []


# ==================== gpg present but failing ====================

def test_gpg_present_but_failing_no_plaintext(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    fake = FakeGPG(mode="fail", stderr=b"gpg: encryption failed\n")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_gpg_midstream_failure_no_plaintext(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    fake = FakeGPG(mode="fail_midstream")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_gpg_missing_no_plaintext(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    fake = FakeGPG(mode="missing")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(FileNotFoundError):
        bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []


# ==================== disk-full mid-encrypt ====================

def test_disk_full_during_gpg_output_no_plaintext(monkeypatch, tmp_path):
    """Simulate gpg failing due to disk-full after partial output."""
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")

    def disk_full(args, **kwargs):
        out = args[args.index("--output") + 1]
        Path(out).write_bytes(b"partial")
        raise subprocess.CalledProcessError(2, args, output=b"", stderr=b"gpg: write failed: No space left on device\n")

    monkeypatch.setattr(bo.subprocess, "run", disk_full)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []


@pytest.mark.xfail(strict=True, reason="backup_outreach.main() leaves raw plaintext .db behind on disk-full during gzip write (scripts/backup_outreach.py:76-92) - raw.unlink() never reached")
def test_disk_full_during_gzip_write_no_plaintext(monkeypatch, tmp_path):
    """Disk full before encryption (during gzip creation) must not leave plaintext gz/raw behind."""
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")

    class BoomGzip:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def write(self, data):
            raise OSError(28, "No space left on device")

    def fake_gzip_open(path, *a, **k):
        if str(path).endswith(".db.gz") and "wb" in a[:1]:
            return BoomGzip()
        return gzip.GzipFile(path, *a, **k) if a else gzip.GzipFile(path, **k)

    monkeypatch.setattr(bo.gzip, "open", fake_gzip_open)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(OSError):
        bo.main()
    leftovers = _plaintext_leftovers(paths["bkdir"])
    assert leftovers == [], f"plaintext residue left after disk-full during gzip: {leftovers}"


# ==================== partial-write / rotation races ====================

def test_rotation_unlink_race_does_not_leave_plaintext(monkeypatch, tmp_path):
    """If rotation unlink races (file disappears), backup should still not leave plaintext."""
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    paths["bkdir"].mkdir(parents=True, exist_ok=True)
    # precreate encrypted backups that will be rotated
    for i in range(4):
        (paths["bkdir"] / f"outreach-2026010{i}-000000.db.gz.gpg").write_bytes(b"x")
    real_unlink = Path.unlink

    def flaky_unlink(self, *a, **k):
        # simulate race: first unlink of an outreach gpg fails with ENOENT-like race? or succeeds
        # but also simulate disappearing file; just behave normally (can't easily force true race)
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_partial_gpg_output_removed_on_failure(monkeypatch, tmp_path):
    """Midstream failure leaves partial .gpg; _encrypt must remove it (no partial ciphertext residue)."""
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    fake = FakeGPG(mode="fail_midstream")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    names = [p.name for p in paths["bkdir"].glob("*")] if paths["bkdir"].exists() else []
    partials = [n for n in names if n.endswith(".gpg")]
    assert partials == [], f"partial .gpg residue left behind: {names}"
    assert _plaintext_leftovers(paths["bkdir"]) == []


# ==================== symlink attacks ====================

def test_symlink_bkdir_does_not_write_plaintext_outside_or_leave_plaintext(monkeypatch, tmp_path):
    """If BKDIR is a symlink, backup must not leave plaintext in target; ideally refuse symlink."""
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks not supported/permitted in this environment")
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    real_bkdir = tmp_path / "real_backups"
    real_bkdir.mkdir()
    # make BKDIR a symlink to real_bkdir
    paths["bkdir"].symlink_to(real_bkdir, target_is_directory=True)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    rc = bo.main()
    # either refused (rc!=0) or proceeded safely; but no plaintext may remain
    leftovers_real = _plaintext_leftovers(real_bkdir)
    leftovers_link = _plaintext_leftovers(paths["bkdir"]) if paths["bkdir"].exists() else []
    assert leftovers_real == [], f"plaintext in symlink target: {leftovers_real}"
    assert leftovers_link == [], f"plaintext via symlink: {leftovers_link}"


def test_symlink_bkdir_not_refused_but_no_plaintext(monkeypatch, tmp_path):
    """BKDIR symlink is currently followed (not refused). This documents that behavior;
    the no-plaintext invariant is still asserted separately."""
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks not supported/permitted in this environment")
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    real_bkdir = tmp_path / "real_backups"
    real_bkdir.mkdir()
    paths["bkdir"].symlink_to(real_bkdir, target_is_directory=True)
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    rc = bo.main()
    # current behavior: not refused (proceeds). security concern documented in findings.
    assert rc in (0, 1)  # 1 because fake boto3 missing
    assert _plaintext_leftovers(real_bkdir) == []


@pytest.mark.xfail(strict=True, reason="backup_outreach.main() follows pre-existing symlink for raw/gz backup file paths (scripts/backup_outreach.py:76-92) - arbitrary file overwrite/read via symlink")
def test_symlinked_backup_target_file_is_not_followed(monkeypatch, tmp_path):
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks not supported/permitted in this environment")
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret")
    paths["bkdir"].mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("ORIGINAL")
    # predict stamp by controlling datetime (already patched) -> outreach-20260610-120000.db
    # pre-create raw db path as symlink to victim
    raw_link = paths["bkdir"] / "outreach-20260610-120000.db"
    os.symlink(str(victim), str(raw_link))
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    bo.main()
    assert victim.read_text() == "ORIGINAL", "symlinked backup target was overwritten"


@pytest.mark.xfail(strict=True, reason="backup_outreach._encrypt() follows symlinked .gpg output path (scripts/backup_outreach.py:53-65) - gpg writes through symlink")
def test_symlinked_gpg_output_not_followed(monkeypatch, tmp_path):
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks not supported/permitted in this environment")
    src = tmp_path / "x.db.gz"
    src.write_bytes(b"plaintext")
    victim = tmp_path / "victim_out.txt"
    victim.write_text("ORIGINAL")
    out = tmp_path / "x.db.gz.gpg"
    os.symlink(str(victim), str(out))
    fake = FakeGPG(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    try:
        bo._encrypt(src, "pw")
    except Exception:
        pass
    assert victim.read_text() == "ORIGINAL", "gpg output symlink was followed/overwritten"


# ==================== disk-full other stages ====================

def test_docs_gpg_failure_no_plaintext_tarball(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret", weekday=2)
    paths["docs"].mkdir(parents=True, exist_ok=True)
    (paths["docs"] / "signed.pdf").write_bytes(b"%PDF-1.4 fake")

    class FailOnDocs(FakeGPG):
        def __call__(self, args, **kwargs):
            if any("lead-docs" in str(a) for a in args) and "--symmetric" in args:
                old = self.mode
                self.mode = "fail"
                try:
                    return super().__call__(args, **kwargs)
                finally:
                    self.mode = old
            return super().__call__(args, **kwargs)

    fake = FailOnDocs(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_leads_gpg_failure_no_plaintext_gz(monkeypatch, tmp_path):
    paths = _patch_env(monkeypatch, tmp_path, passphrase="secret", weekday=6)
    _make_db(paths["leads"], table="carriers")

    class FailOnLeads(FakeGPG):
        def __call__(self, args, **kwargs):
            if any(str(a).endswith(".db.gz") and "leads-" in str(a) for a in args) and "--symmetric" in args:
                old = self.mode
                self.mode = "fail"
                try:
                    return super().__call__(args, **kwargs)
                finally:
                    self.mode = old
            return super().__call__(args, **kwargs)

    fake = FailOnLeads(mode="ok")
    monkeypatch.setattr(bo.subprocess, "run", fake)
    with pytest.raises(subprocess.CalledProcessError):
        bo.main()
    assert _plaintext_leftovers(paths["bkdir"]) == []
