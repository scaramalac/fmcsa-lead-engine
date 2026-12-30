"""n4-01 backup encryption adversarial probe (OC-16, verify-only)."""
from __future__ import annotations
import gzip, importlib, json, os, sqlite3, sys, shutil, subprocess
from pathlib import Path
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def _import_backup():
    mod = importlib.import_module("scripts.backup_outreach")
    return importlib.reload(mod)
def _import_restore():
    mod = importlib.import_module("scripts.restore_test")
    return importlib.reload(mod)
def _make_db(path: Path, rows=5):
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, company_name TEXT)")
    conn.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, dot_number TEXT, status TEXT)")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    for i in range(rows):
        conn.execute("INSERT INTO outreach_leads(dot_number, company_name) VALUES(?,?)", (str(1000+i), f"Co {i}"))
        conn.execute("INSERT INTO send_queue(dot_number,status) VALUES(?,?)", (str(1000+i), "queued"))
    conn.execute("INSERT INTO settings(key,value) VALUES('schema_version','1')")
    conn.commit(); conn.close()
def _fake_s3_fail(monkeypatch):
    import types
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no s3"))
    monkeypatch.setitem(sys.modules, "boto3", fake)

def _base_env(tmp_path, monkeypatch, *, docs=False, leads=False, weekday=0):
    mod = _import_backup()
    data = tmp_path / "outreach.db"
    _make_db(data)
    backup_dir = tmp_path / "backups"
    docs_dir = tmp_path / "lead_documents"
    leads_db = tmp_path / "leads.db"
    if docs:
        docs_dir.mkdir(); (docs_dir / "secret.txt").write_text("signed-carrier-doc", encoding="utf-8")
    if leads:
        _make_db(leads_db, rows=3)
    monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(mod, "BKDIR", backup_dir)
    monkeypatch.setattr(mod, "DOCS_DIR", docs_dir)
    monkeypatch.setattr(mod, "LEADS_DB", leads_db)
    monkeypatch.setattr(mod, "BUCKET", "test-bucket")
    _fake_s3_fail(monkeypatch)
    import datetime as _dt
    base = _dt.datetime(2026, 12, 28, 12, 0, 0)  # Monday
    day = base + _dt.timedelta(days=weekday)
    class FakeDT(_dt.datetime):
        @classmethod
        def utcnow(cls):
            return cls(day.year, day.month, day.day, 12, 0, 0)
    monkeypatch.setattr(mod, "datetime", FakeDT)
    return mod, backup_dir

def _good_gpg_runner(calls):
    def fake_run(cmd, **kw):
        calls.append({"cmd": list(cmd), "input": kw.get("input"), "kwargs": {k:v for k,v in kw.items() if k!='input'}})
        # simulate gpg: read input file, write encrypted output
        args = list(cmd)
        out = args[args.index("--output")+1]
        inp = args[-1]
        Path(out).write_bytes(b"GPG:" + (kw.get("input") or b"") + b":" + Path(inp).read_bytes())
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    return fake_run

def test_happy_path_encrypts_all_artifacts_no_plaintext(tmp_path, monkeypatch):
    mod, backup_dir = _base_env(tmp_path, monkeypatch, docs=True, leads=True, weekday=6)  # Sunday
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    calls=[]
    monkeypatch.setattr(mod.subprocess, "run", _good_gpg_runner(calls))
    rc = mod.main()
    assert rc == 1  # s3 fails
    assert list(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert list(backup_dir.glob("lead-docs-*.tar.gz.gpg"))
    assert list(backup_dir.glob("leads-*.db.gz.gpg"))
    assert not list(backup_dir.glob("*.db.gz"))
    assert not list(backup_dir.glob("*.tar.gz"))
    assert not list(backup_dir.glob("outreach-*.db"))
    assert not list(backup_dir.glob("leads-*.db"))
    # passphrase passed via stdin fd, not argv
    for c in calls:
        assert "passphrase-xq9-unique" not in " ".join(c["cmd"])
        assert c["input"] == b"passphrase-xq9-unique"
        assert "--passphrase-fd" in c["cmd"]

def test_missing_passphrase_fail_closed_no_plaintext_left(tmp_path, monkeypatch):
    mod, backup_dir = _base_env(tmp_path, monkeypatch, docs=True)
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "nohome")
    rc = mod.main()
    assert rc == 2
    assert not list(backup_dir.glob("*.gz"))
    assert not list(backup_dir.glob("*.gpg"))
    assert not list(backup_dir.glob("*.db"))

def test_whitespace_only_passphrase_accepted_currently(tmp_path, monkeypatch):
    # FINDING: whitespace-only passphrase is truthy and accepted (no strip/validation)
    mod, backup_dir = _base_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "   \n")
    monkeypatch.setattr(mod.Path, "home", staticmethod(lambda: tmp_path / "nohome"))
    calls=[]
    monkeypatch.setattr(mod.subprocess, "run", _good_gpg_runner(calls))
    rc = mod.main()
    # INVERTED post-fix: whitespace-only treated as missing -> fail-closed, gpg never runs
    assert rc == 2
    assert not list(backup_dir.glob("outreach-*.db.gz*"))
    assert not calls

def test_gpg_missing_leaves_plaintext_outreach_gz(tmp_path, monkeypatch):
    # FINDING: if gpg binary missing, subprocess.run raises before unlink -> plaintext .gz remains
    mod, backup_dir = _base_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    def boom(cmd, **kw): raise FileNotFoundError("gpg not found")
    monkeypatch.setattr(mod.subprocess, "run", boom)
    with pytest.raises(FileNotFoundError):
        mod.main()
    plaintext = list(backup_dir.glob("outreach-*.db.gz"))
    # INVERTED post-fix: plaintext AND partial .gpg are removed on failure
    assert not plaintext, "plaintext gz must never survive gpg failure"
    assert not list(backup_dir.glob("*.gpg"))

def test_gpg_failure_midstream_leaves_plaintext_outreach_gz(tmp_path, monkeypatch):
    # FINDING: gpg nonzero/CalledProcessError before unlink -> plaintext .gz remains
    mod, backup_dir = _base_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    def fail(cmd, **kw):
        raise subprocess.CalledProcessError(2, cmd, b"", b"gpg: fatal error")
    monkeypatch.setattr(mod.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        mod.main()
    # INVERTED post-fix: plaintext never survives gpg failure
    assert not list(backup_dir.glob("outreach-*.db.gz")), "plaintext gz must never survive gpg failure"
    assert not list(backup_dir.glob("outreach-*.gpg"))

def test_gpg_failure_during_docs_leaves_plaintext_docs_tar(tmp_path, monkeypatch):
    # FINDING: outreach encrypted ok, then docs encrypt fails -> plaintext lead-docs tar remains
    mod, backup_dir = _base_env(tmp_path, monkeypatch, docs=True)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    calls=[]
    def selective(cmd, **kw):
        args=list(cmd); inp=args[-1]; out=args[args.index("--output")+1]
        if "lead-docs" in inp:
            raise subprocess.CalledProcessError(2, cmd, b"", b"simulated failure")
        calls.append(inp)
        Path(out).write_bytes(b"enc:"+Path(inp).read_bytes())
        return subprocess.CompletedProcess(cmd,0,b"",b"")
    monkeypatch.setattr(mod.subprocess, "run", selective)
    with pytest.raises(subprocess.CalledProcessError):
        mod.main()
    assert list(backup_dir.glob("outreach-*.db.gz.gpg"))
    assert not list(backup_dir.glob("outreach-*.db.gz"))
    # INVERTED post-fix: docs plaintext and partial .gpg never survive
    assert not list(backup_dir.glob("lead-docs-*.tar.gz")), "plaintext docs tar must never survive"
    assert not list(backup_dir.glob("lead-docs-*.tar.gz.gpg")), "partial docs .gpg must not survive"

def test_gpg_failure_during_leads_leaves_plaintext_leads_gz(tmp_path, monkeypatch):
    # FINDING: leads registry encrypt fails on Sunday -> plaintext leads .db.gz remains
    mod, backup_dir = _base_env(tmp_path, monkeypatch, leads=True, weekday=6)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    def selective(cmd, **kw):
        args=list(cmd); inp=args[-1]; out=args[args.index("--output")+1]
        if inp.endswith("leads-20270103-120000.db.gz") or "leads-" in inp:
            raise subprocess.CalledProcessError(2, cmd, b"", b"simulated failure")
        Path(out).write_bytes(b"enc:"+Path(inp).read_bytes())
        return subprocess.CompletedProcess(cmd,0,b"",b"")
    monkeypatch.setattr(mod.subprocess, "run", selective)
    with pytest.raises(subprocess.CalledProcessError):
        mod.main()
    # INVERTED post-fix: leads plaintext and partial .gpg never survive
    assert not list(backup_dir.glob("leads-*.db.gz")), "plaintext leads gz must never survive"
    assert not list(backup_dir.glob("leads-*.db.gz.gpg")), "partial leads .gpg must not survive"

def test_passphrase_not_in_logs_or_exception_text(tmp_path, monkeypatch, caplog):
    secret = "SUPER_SECRET_PASSPHRASE_12345"
    mod, backup_dir = _base_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", secret)
    def fail(cmd, **kw):
        # stderr contains generic message, not passphrase; but exception carries cmd (which has no passphrase)
        raise subprocess.CalledProcessError(2, cmd, b"", b"gpg: decryption failed")
    monkeypatch.setattr(mod.subprocess, "run", fail)
    with caplog.at_level("INFO"):
        with pytest.raises(subprocess.CalledProcessError) as ei:
            mod.main()
    text = caplog.text + "\n" + str(ei.value) + "\n" + repr(ei.value.cmd)
    assert secret not in text

def test_rotation_removes_legacy_plaintext(tmp_path, monkeypatch):
    mod, backup_dir = _base_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    monkeypatch.setattr(mod.subprocess, "run", _good_gpg_runner([]))
    backup_dir.mkdir(exist_ok=True)
    (backup_dir / "outreach-20260101-000000.db.gz").write_bytes(b"old")
    (backup_dir / "lead-docs-20260101-000000.tar.gz").write_bytes(b"old")
    (backup_dir / "leads-20260101-000000.db.gz").write_bytes(b"old")
    mod.main()
    assert not list(backup_dir.glob("outreach-*.db.gz"))
    assert not list(backup_dir.glob("lead-docs-*.tar.gz"))
    assert not list(backup_dir.glob("leads-*.db.gz"))

def test_rotation_mixed_states_leaves_unmanaged_plaintext_names(tmp_path, monkeypatch):
    # FINDING: rotation only removes legacy *.db.gz / *.tar.gz exact patterns and rotates *.gz.gpg names.
    # A stray plaintext file with odd name is unmanaged; also .db.tmp etc not cleaned.
    mod, backup_dir = _base_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    monkeypatch.setattr(mod.subprocess, "run", _good_gpg_runner([]))
    backup_dir.mkdir(exist_ok=True)
    stray = backup_dir / "outreach-20260101-000000.db"  # uncompressed stray
    stray.write_bytes(b"rawdb")
    mod.main()
    # stray uncompressed db not managed by rotation logic
    assert stray.exists(), "uncompressed stray .db not cleaned (mixed-state gap)"

def test_leads_gpg_rotation_only_on_sunday(tmp_path, monkeypatch):
    # FINDING: leads encrypted backups are only rotated on Sunday branch; non-Sunday accumulates
    mod, backup_dir = _base_env(tmp_path, monkeypatch, weekday=1)  # Tuesday
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "passphrase-xq9-unique")
    monkeypatch.setattr(mod.subprocess, "run", _good_gpg_runner([]))
    backup_dir.mkdir(exist_ok=True)
    for i in range(10):
        (backup_dir / f"leads-2026010{i}-000000.db.gz.gpg").write_bytes(b"x")
    mod.main()
    # INVERTED post-fix: leads rotation runs every day now, not just Sundays (keep 4)
    assert len(list(backup_dir.glob("leads-*.db.gz.gpg"))) == 4

def test_restore_integrity_gate_bypassable_by_semantically_wrong_db(tmp_path, monkeypatch):
    # FINDING: restore_test passes when PRAGMA integrity_check=ok and required table names exist,
    # even if schema is semantically wrong / missing real columns.
    restore_mod = _import_restore()
    backup_dir = tmp_path / "backups"; backup_dir.mkdir()
    db = tmp_path / "wrong.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT)")  # missing real columns
    conn.execute("CREATE TABLE send_queue(id INTEGER)")
    conn.execute("CREATE TABLE settings(k TEXT)")  # wrong column names
    conn.execute("INSERT INTO outreach_leads(dot_number) VALUES('1')")
    conn.commit(); conn.close()
    gz = backup_dir / "outreach-20990101-000000.db.gz"
    with gzip.open(gz, "wb") as f, open(db, "rb") as src: shutil.copyfileobj(src, f)
    scratch = tmp_path / "scratch"; result_file = tmp_path / "result.json"
    monkeypatch.setattr(restore_mod, "BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(restore_mod, "SCRATCH", str(scratch))
    monkeypatch.setattr(restore_mod, "RESULT_FILE", str(result_file))
    rc = restore_mod.main()
    result = json.loads(result_file.read_text())
    assert rc == 0 and result["pass"] is True
