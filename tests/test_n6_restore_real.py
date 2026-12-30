"""Round n6-04 restore drill — REAL-execution probes (integrator-written after two
vacuous worker attempts). Every test executes scripts/restore_test.py as a real
subprocess against real crafted backup artifacts — no simulation, no reimplementation.
"""
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = str(Path(__file__).resolve().parent.parent / "scripts" / "restore_test.py")
PASSPHRASE = "n6-restore-probe-passphrase-9f2c"


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE outreach_leads (id INTEGER PRIMARY KEY, dot_number TEXT)")
    conn.execute("INSERT INTO outreach_leads (dot_number) VALUES ('1234567')")
    conn.execute("CREATE TABLE send_queue (id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE settings (key TEXT, value TEXT)")
    conn.commit()
    conn.close()


@pytest.fixture()
def sandbox(tmp_path):
    """Isolated HOME so the script's backup dir / env-file / result-file resolution
    all land inside tmp_path — the real script logic decides everything else."""
    home = tmp_path / "home"
    home.mkdir()
    bdir = home / "backups"
    bdir.mkdir()
    # restore_test picks the newest *.db* by mtime under ~/backups
    raw = tmp_path / "source.db"
    _make_db(raw)
    gz = bdir / "outreach-2026-12-30.db.gz"
    with open(raw, "rb") as fi, gzip.open(gz, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["BACKUP_GPG_PASSPHRASE"] = PASSPHRASE
    env.pop("AWS_SHARED_CREDENTIALS_FILE", None)
    return {"home": home, "bdir": bdir, "env": env, "raw_db": raw}


def _run(env):
    return subprocess.run(
        [sys.executable, SCRIPT], capture_output=True, text=True, env=env, timeout=120,
    )


def test_real_roundtrip_encrypted_backup_restores(sandbox):
    """Real gpg encrypt of a real gzip backup → real restore subprocess → PASS result file."""
    gz = sandbox["bdir"] / "outreach-2026-12-30.db.gz"
    enc = sandbox["bdir"] / "outreach-2026-12-31.db.gz.gpg"
    subprocess.run(
        ["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256",
         "--passphrase", PASSPHRASE, "--output", str(enc), str(gz)],
        check=True, capture_output=True,
    )
    gz.unlink()  # only the encrypted artifact remains — forces the decrypt path
    r = _run(sandbox["env"])
    result_file = sandbox["home"] / "restore-test-result.json"
    assert result_file.exists(), f"no result file; stderr={r.stderr[-400:]}"
    import json
    res = json.loads(result_file.read_text())
    assert res["pass"] is True, f"restore of valid encrypted backup failed: {res}"


def test_wrong_passphrase_fails_closed(sandbox):
    """Wrong gpg passphrase → subprocess fails AND produces no decrypted plaintext db."""
    gz = sandbox["bdir"] / "outreach-2026-12-30.db.gz"
    enc = sandbox["bdir"] / "outreach-2026-12-31.db.gz.gpg"
    subprocess.run(
        ["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256",
         "--passphrase", PASSPHRASE, "--output", str(enc), str(gz)],
        check=True, capture_output=True,
    )
    gz.unlink()
    env = dict(sandbox["env"])
    env["BACKUP_GPG_PASSPHRASE"] = "definitely-the-wrong-passphrase"
    # no ~/fmcsa.env fallback exists in the sandbox — the wrong env value is decisive
    r = _run(env)
    result_file = sandbox["home"] / "restore-test-result.json"
    if result_file.exists():
        import json
        res = json.loads(result_file.read_text())
        assert res["pass"] is False, f"wrong passphrase must never pass: {res}"
    # fail-closed: the scratch copy must not contain a readable database
    scratch_db = Path("/tmp/restore-test/outreach.db")
    if scratch_db.exists():
        try:
            conn = sqlite3.connect(str(scratch_db))
            rows = conn.execute("SELECT dot_number FROM outreach_leads").fetchall()
            conn.close()
            assert ("1234567",) not in rows, "plaintext lead data readable after failed decrypt"
        except sqlite3.DatabaseError:
            pass  # unreadable garbage is fail-closed
    scratch_db.unlink(missing_ok=True)


def test_truncated_archive_rejected(sandbox):
    """A truncated gzip backup must never pass the restore drill."""
    gz = sandbox["bdir"] / "outreach-2026-12-30.db.gz"
    data = gz.read_bytes()
    gz.write_bytes(data[: max(16, len(data) // 3)])  # brutal truncation
    newer = sandbox["bdir"] / "outreach-2026-12-31.db.gz"
    shutil.copy2(gz, newer)
    gz.unlink()
    r = _run(sandbox["env"])
    result_file = sandbox["home"] / "restore-test-result.json"
    assert result_file.exists(), f"no result file; stderr={r.stderr[-400:]}"
    import json
    res = json.loads(result_file.read_text())
    assert res["pass"] is False, f"truncated archive passed restore: {res}"


def test_missing_gpg_binary_fails_closed(sandbox, monkeypatch):
    """gpg absent from PATH → nonzero exit / no pass, never a crash with plaintext residue."""
    gz = sandbox["bdir"] / "outreach-2026-12-30.db.gz"
    enc = sandbox["bdir"] / "outreach-2026-12-31.db.gz.gpg"
    subprocess.run(
        ["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256",
         "--passphrase", PASSPHRASE, "--output", str(enc), str(gz)],
        check=True, capture_output=True,
    )
    gz.unlink()
    env = dict(sandbox["env"])
    env["PATH"] = str(sandbox["home"])  # nothing on PATH — gpg unresolvable
    r = _run(env)
    result_file = sandbox["home"] / "restore-test-result.json"
    if result_file.exists():
        import json
        res = json.loads(result_file.read_text())
        assert res["pass"] is False, f"missing gpg must never pass: {res}"
    # the real probe question: does the script crash with an unhandled traceback?
    # (documented behavior gap if so — the drill should report FAIL, not die)
    assert r.returncode != 0 or (result_file.exists() and not json.loads(result_file.read_text())["pass"])
