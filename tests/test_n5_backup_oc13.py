"""n5-04 backup hardening round-3 probe (OC-13). Verify-only, no fixes.

Independent attack pass on scripts/backup_outreach.py post-#314/#319, focused
on failure paths OC-11/OC-12 suites do not cover:

- CONFIRMED: exception during src.backup() leaves the full-plaintext
  `.bk-tmp-*` temp in BKDIR — no sweep ever matches that prefix, so it
  persists at rest forever (scripts/backup_outreach.py:78-86 vs 161-173).
- CONFIRMED: os.replace()/path.unlink() inside _encrypt sit OUTSIDE the
  try/except (lines 56-57) — a rename failure leaves the plaintext source.
- CONFIRMED: os.replace(gz, gz_final) at line 102 has no handler — a rename
  failure leaves the full-plaintext gzip temp.

Plus passing regression pins: whitespace-only passphrase fail-closed (with a
.bk-tmp-aware leftovers helper), symlink-at-final-path on the gpg SUCCESS
path (OC-11 pinned only a bogus .db name; OC-12 pinned .db.gz with gpg
FAILURE), disk-full mid-tar, rotation purge semantics, rotation crash.

Strict xfail = confirmed vulnerability, pinned until the integrator fixes it.
Synthetic fixtures only; production paths never touched.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import backup_outreach as bo  # noqa: E402


# --------------------------------------------------------------------------
# fixtures / helpers
# --------------------------------------------------------------------------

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


class FakeGPG:
    """Synthetic gpg: ok writes ENCRYPTED:<src bytes> to --output."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if self.mode == "missing":
            raise FileNotFoundError("gpg not found")
        if self.mode == "fail":
            raise subprocess.CalledProcessError(2, args, output=b"", stderr=b"gpg: failed\n")
        out = args[args.index("--output") + 1] if "--output" in args else None
        src = args[-1] if args else None
        data = Path(src).read_bytes() if src and Path(src).exists() else b""
        if out:
            Path(out).write_bytes(b"ENCRYPTED:" + data)
        return subprocess.CompletedProcess(args, 0, b"", b"")


def _patch_env(monkeypatch, tmp_path, *, passphrase="test-passphrase-123"):
    data = tmp_path / "data"
    bkdir = tmp_path / "backups"
    outreach = data / "outreach.db"
    _make_outreach_db(outreach)
    monkeypatch.setattr(bo, "DATA", outreach)
    monkeypatch.setattr(bo, "BKDIR", bkdir)
    monkeypatch.setattr(bo, "DOCS_DIR", data / "no-docs")
    monkeypatch.setattr(bo, "LEADS_DB", data / "no-leads.db")
    if passphrase is not None:
        monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", passphrase)
    else:
        monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)

    class FakeDT:
        @staticmethod
        def utcnow():
            import datetime as _dt
            return _dt.datetime(2026, 6, 10, 12, 0, 0)

    monkeypatch.setattr(bo, "datetime", FakeDT)
    monkeypatch.setitem(sys.modules, "boto3", None)  # import boto3 -> ImportError -> rc 1
    return {"outreach": outreach, "bkdir": bkdir, "data": data}


def _plaintext_leftovers(bkdir: Path):
    """Any non-.gpg file in BKDIR is plaintext/sensitive residue — includes
    `.bk-tmp-*` temps (the gap OC-11/OC-12 helpers never globbed)."""
    if not bkdir.exists():
        return []
    out = []
    for p in bkdir.rglob("*"):
        if p.is_file() and not p.name.endswith(".gpg"):
            out.append(p.name)
    return sorted(out)


def _can_symlink(tmp_path: Path) -> bool:
    target = tmp_path / "tgt"
    target.write_text("x")
    link = tmp_path / "lnk"
    try:
        os.symlink(str(target), str(link))
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# CONFIRMED VULNERABILITIES — strict xfail pins (integrator fixes)
# --------------------------------------------------------------------------

@pytest.mark.xfail(
    strict=True,
    reason="CONFIRMED: src.backup() failure leaves full-plaintext .bk-tmp-* in BKDIR "
           "(backup_outreach.py:78-86 has finally-close only; no sweep matches .bk-tmp-*)",
)
def test_sqlite_backup_failure_leaves_no_plaintext_at_rest(tmp_path, monkeypatch):
    paths = _patch_env(monkeypatch, tmp_path)

    real_connect = sqlite3.connect

    class SrcProxy:
        def __init__(self, real):
            self._real = real

        def backup(self, dst):
            self._real.backup(dst)  # plaintext fully lands in the temp first
            raise OSError(28, "No space left on device")  # ...then the write dies

        def close(self):
            self._real.close()

    class StubSqlite:
        def connect(self, path):
            conn = real_connect(str(path))
            if str(path) == str(paths["outreach"]):
                return SrcProxy(conn)
            return conn

    monkeypatch.setattr(bo, "sqlite3", StubSqlite())

    with pytest.raises(OSError):
        bo.main()

    leftovers = _plaintext_leftovers(paths["bkdir"])
    assert leftovers == [], f"plaintext at rest after backup failure: {leftovers}"


@pytest.mark.xfail(
    strict=True,
    reason="CONFIRMED: os.replace in _encrypt (line 56) is outside the try/except — "
           "rename failure leaves the plaintext source at rest",
)
def test_encrypt_replace_failure_leaves_no_plaintext(tmp_path, monkeypatch):
    _patch_env(monkeypatch, tmp_path)
    payload = tmp_path / "payload.db.gz"
    payload.write_bytes(b"PLAINTEXT-BACKUP-BYTES")

    real_os = os

    class OsFailReplace:
        def __getattr__(self, k):
            return getattr(real_os, k)

        def replace(self, *a, **k):
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(bo, "os", OsFailReplace())
    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))

    with pytest.raises(OSError):
        bo._encrypt(payload, "pw")

    assert not payload.exists(), (
        "plaintext source survived a rename failure inside _encrypt"
    )


@pytest.mark.xfail(
    strict=True,
    reason="CONFIRMED: os.replace(gz, gz_final) at line 102 has no handler — "
           "rename failure leaves the full-plaintext .bk-tmp-* gzip temp at rest",
)
def test_replace_before_encrypt_leaves_no_plaintext(tmp_path, monkeypatch):
    paths = _patch_env(monkeypatch, tmp_path)
    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))

    real_os = os

    class OsFailGzFinal:
        def __getattr__(self, k):
            return getattr(real_os, k)

        def replace(self, src, dst, *a, **k):
            if str(dst).endswith(".db.gz") and not str(dst).endswith(".gpg"):
                raise OSError(28, "No space left on device")
            return real_os.replace(src, dst, *a, **k)

    monkeypatch.setattr(bo, "os", OsFailGzFinal())

    with pytest.raises(OSError):
        bo.main()

    leftovers = _plaintext_leftovers(paths["bkdir"])
    assert leftovers == [], f"plaintext gzip temp survived rename failure: {leftovers}"


# --------------------------------------------------------------------------
# regression pins (post-#319 behavior that must hold)
# --------------------------------------------------------------------------

def test_whitespace_only_passphrase_fails_closed_leaving_nothing(tmp_path, monkeypatch):
    # env whitespace-only -> rc 2; the full backup+gzip ran first, so raw and gz
    # temps must both be gone (incl. any .bk-tmp-*).
    paths = _patch_env(monkeypatch, tmp_path, passphrase="   \n\t  ")
    monkeypatch.setattr(bo.Path, "home", staticmethod(lambda: tmp_path / "nohome"))
    rc = bo.main()
    assert rc == 2
    assert _plaintext_leftovers(paths["bkdir"]) == []
    assert list(paths["bkdir"].glob("*.gpg")) == []


def test_whitespace_only_envfile_passphrase_fails_closed(tmp_path, monkeypatch):
    paths = _patch_env(monkeypatch, tmp_path, passphrase=None)
    home = tmp_path / "home"
    home.mkdir()
    (home / "fmcsa.env").write_text("BACKUP_GPG_PASSPHRASE='   \t  '\n", encoding="utf-8")
    monkeypatch.setattr(bo.Path, "home", staticmethod(lambda: home))

    rc = bo.main()
    assert rc == 2
    assert _plaintext_leftovers(paths["bkdir"]) == []
    assert list(paths["bkdir"].glob("*.gpg")) == []


def test_symlink_at_plaintext_final_not_followed_on_gpg_success(tmp_path, monkeypatch):
    # OC-11 pinned a bogus `outreach-<stamp>.db` name (never written post-#319);
    # OC-12 pinned `.db.gz` only on the gpg-FAILURE path. This pins the real
    # plaintext final name on the gpg SUCCESS path: line 102 must rename over
    # the symlink, never write through it.
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks not supported in this environment")
    paths = _patch_env(monkeypatch, tmp_path)
    paths["bkdir"].mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim_success.txt"
    victim.write_text("ORIGINAL", encoding="utf-8")
    final = paths["bkdir"] / "outreach-20260610-120000.db.gz"
    final.symlink_to(victim)

    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))
    rc = bo.main()

    assert rc == 1  # local backup ok; synthetic boto3 missing -> upload step fails
    assert victim.read_text(encoding="utf-8") == "ORIGINAL", "symlink written through"
    assert list(paths["bkdir"].glob("outreach-*.db.gz.gpg")), "encrypted backup missing"
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_symlink_at_gpg_final_not_followed_on_success(tmp_path, monkeypatch):
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks not supported in this environment")
    paths = _patch_env(monkeypatch, tmp_path)
    paths["bkdir"].mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim_gpg.txt"
    victim.write_text("ORIGINAL", encoding="utf-8")
    final = paths["bkdir"] / "outreach-20260610-120000.db.gz.gpg"
    final.symlink_to(victim)

    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))
    rc = bo.main()

    assert rc == 1
    assert victim.read_text(encoding="utf-8") == "ORIGINAL", "gpg-final symlink written through"
    assert final.is_file() and not final.is_symlink()
    assert _plaintext_leftovers(paths["bkdir"]) == []


def test_disk_full_during_tar_fails_closed(tmp_path, monkeypatch):
    paths = _patch_env(monkeypatch, tmp_path)
    docs = paths["data"] / "lead_documents"
    docs.mkdir(parents=True)
    (docs / "signed.pdf").write_bytes(b"%PDF-1.4 synthetic")
    monkeypatch.setattr(bo, "DOCS_DIR", docs)
    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))

    class BoomTar:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def add(self, *a, **k):
            raise OSError(28, "No space left on device")

    stub = types.SimpleNamespace(open=lambda *a, **k: BoomTar())
    monkeypatch.setitem(sys.modules, "tarfile", stub)

    with pytest.raises(OSError):
        bo.main()

    assert _plaintext_leftovers(paths["bkdir"]) == [], (
        "plaintext tarball temp survived disk-full mid-tar"
    )


def test_rotation_purges_legacy_plaintext_keeps_encrypted(tmp_path, monkeypatch):
    paths = _patch_env(monkeypatch, tmp_path)
    bkdir = paths["bkdir"]
    bkdir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 17):
        (bkdir / f"outreach-202601{i:02d}-000000.db.gz.gpg").write_bytes(b"ENCRYPTED")
    (bkdir / "outreach-legacy.db.gz").write_bytes(b"PLAINTEXT-GZ")
    (bkdir / "lead-docs-legacy.tar.gz").write_bytes(b"PLAINTEXT-TAR")
    (bkdir / "leads-legacy.db.gz").write_bytes(b"PLAINTEXT-LEADS")

    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))
    rc = bo.main()

    assert rc == 1
    # legacy plaintexts purged (line 165), encrypted rotated to KEEP_LOCAL (14)
    assert list(bkdir.glob("outreach-*.db.gz")) == []
    assert list(bkdir.glob("lead-docs-*.tar.gz")) == []
    assert list(bkdir.glob("leads-*.db.gz")) == []
    gpgs = sorted(p.name for p in bkdir.glob("outreach-*.db.gz.gpg"))
    assert len(gpgs) == 14, gpgs  # 16 seeded + 1 new - 3 rotated
    assert _plaintext_leftovers(bkdir) == []


def test_rotation_crash_mid_unlink_leaves_no_plaintext(tmp_path, monkeypatch):
    # Partial rotation (an unlink dies mid-loop) must never expose plaintext:
    # rotation only ever touches .gpg/legacy names, after all plaintext is gone.
    paths = _patch_env(monkeypatch, tmp_path)
    bkdir = paths["bkdir"]
    bkdir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 17):
        (bkdir / f"outreach-202601{i:02d}-000000.db.gz.gpg").write_bytes(b"ENCRYPTED")

    monkeypatch.setattr(bo.subprocess, "run", FakeGPG("ok"))

    real_unlink = Path.unlink
    seen = {"n": 0}

    def flaky_unlink(self, *a, **k):
        if self.name.endswith(".db.gz.gpg"):
            seen["n"] += 1
            if seen["n"] >= 2:
                raise OSError(13, "Permission denied (simulated race)")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)

    with pytest.raises(OSError):
        bo.main()

    assert _plaintext_leftovers(bkdir) == [], (
        "plaintext survived a mid-rotation crash"
    )
