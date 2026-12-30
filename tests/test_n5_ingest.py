"""n5-06-ingestrobust adversarial probe (OC-18): IMAP + S3 reply ingest fuzzing.

Synthetic fixtures only; all external services (IMAP, S3, webhook, LLM, mail/SMS)
are monkeypatched. Verifies robustness and pins confirmed vulnerabilities with
strict xfail assertions (no production code modified).
"""
import sqlite3

import pytest

import app.outreach as outreach
import app.ses as ses
import app.workspaces as ws

SENDER = "carrier@example.test"
MAILBOX = "me@example.test"
DOT = "D1"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    for mod in (ses, outreach):
        monkeypatch.setattr(mod, "OUTREACH_DB_PATH", odb, raising=False)
        monkeypatch.setattr(mod, "FMCSA_DB_PATH", fdb, raising=False)
    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, "
        "phy_state TEXT, company_officer TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, "
        "authority_grant_date TEXT)"
    )
    fc.execute(
        "INSERT INTO leads VALUES(?,?,?,?,?,?,?,?,?)",
        (DOT, "Fixture Haul LLC", SENDER, "TX", "Pat", "555-0100", "555-0100", 5, None),
    )
    fc.commit()
    fc.close()
    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    ws.ensure_workspace_schema(c)
    c.execute("CREATE TABLE IF NOT EXISTS imap_processed(message_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)")
    c.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('imap_enabled','1','now')")
    c.execute(
        "INSERT INTO sender_accounts(label,sender_email,smtp_username,app_password,enabled,created_at) "
        "VALUES('Fixture',?,?,?,1,'2026-12-29T00:00:00Z')",
        (MAILBOX, MAILBOX, ses.enc_password("fixture-pass")),
    )
    c.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) "
        "VALUES(?,?,?,?,'sent','2026-12-29T00:00:00Z')",
        (DOT, SENDER, "Re: offer", "fixture"),
    )
    c.commit()
    c.close()
    monkeypatch.setattr(ses, "fire_webhook", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(ses, "llm_generate", lambda *a, **k: "other", raising=False)
    monkeypatch.setattr(ses, "handle_positive_reply", lambda *a, **k: None, raising=False)
    return {"odb": odb, "fdb": fdb}


class _FakeIMAP:
    def __init__(self, raws):
        self.raws = raws

    def login(self, *a):
        pass

    def select(self, *a):
        pass

    def search(self, *a):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.raws)))]

    def fetch(self, num, spec):
        raw = self.raws[int(num) - 1]
        if "HEADER.FIELDS" in spec:
            head = raw.split(b"\r\n\r\n", 1)[0] + b"\r\nMessage-ID: <hdr@fixture.test>\r\n\r\n"
            return "OK", [(b"1 (HEADER)", head)]
        return "OK", [(b"1 (BODY)", raw)]

    def logout(self):
        pass


class _FakeS3:
    def __init__(self, raw):
        self.raw = raw

    def get_object(self, Bucket, Key):
        raw = self.raw
        return {"Body": type("Body", (), {"read": lambda self: raw})()}

    def list_objects_v2(self, Bucket, Prefix, MaxKeys):
        return {"Contents": [{"Key": "inbound/2026/12/30/msg", "LastModified": 1}]}


def _simple(body, headers=""):
    return (
        f"From: {SENDER}\r\nTo: {MAILBOX}\r\nSubject: Re: offer\r\n"
        f"Message-ID: <simple@fixture.test>\r\nMIME-Version: 1.0\r\n"
        "Content-Type: text/plain; charset=\"utf-8\"\r\n"
        f"{headers}Content-Transfer-Encoding: 8bit\r\n\r\n"
    ).encode() + body


def _multipart(parts):
    head = (
        f"From: {SENDER}\r\nTo: {MAILBOX}\r\nSubject: Re: offer\r\n"
        "Message-ID: <mp@fixture.test>\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/mixed; boundary="BND"\r\n\r\n'
    ).encode()
    body = b""
    for content in parts:
        body += b"--BND\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n" + content + b"\r\n"
    return head + body + b"--BND--\r\n"


def _run_imap(monkeypatch, raws):
    monkeypatch.setattr(ses.imaplib, "IMAP4_SSL", lambda *a, **k: _FakeIMAP(raws))
    return ses.imap_poll_once()


def _run_s3(monkeypatch, raw):
    monkeypatch.setattr(ses, "aws_client", lambda *a, **k: _FakeS3(raw))
    c = ses.connect()
    try:
        return ses.poll_s3_inbound({}, c)
    finally:
        c.close()


def _replies(env):
    c = sqlite3.connect(str(env["odb"]))
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute("SELECT classification, body, snippet, subject FROM replies ORDER BY id")]
    finally:
        c.close()


def _reset(env):
    c = sqlite3.connect(str(env["odb"]))
    c.execute("DELETE FROM replies")
    c.execute("DELETE FROM imap_processed")
    c.execute("DELETE FROM blocklist")
    c.commit()
    c.close()


@pytest.mark.parametrize("raw", [
    b"",
    b"garbage \x00 \xff not a mime message\r\n\r\nhello",
    b"From: <?>\r\nSubject: =?UTF-8?Q?=FF=FE?=\r\n\r\n",
    b"From: carrier@example.test\r\nContent-Type: multipart/mixed; boundary=MISSING\r\n\r\nno boundary here",
])
def test_malformed_mime_missing_headers_never_crash(env, monkeypatch, raw):
    _reset(env)
    out = _run_imap(monkeypatch, [raw])
    assert out["errors"] == []
    _reset(env)
    out = _run_s3(monkeypatch, raw)
    assert out["errors"] == []
    reps = _replies(env)
    assert all((r["classification"] or "") == "" for r in reps)


def test_null_bytes_and_lying_charset_preserve_classification(env, monkeypatch):
    raw = (
        "From: carrier@example.test\r\nTo: me@example.test\r\n"
        "Subject: =?UTF-8?Q?=FF=FE?=\r\nMessage-ID: <lie@fixture.test>\r\n"
        'Content-Type: text/plain; charset="utf-8"\r\n\r\n'.encode()
        + b"Yes I am interested, call me\x00 now. \xa9\xfe\xff"
    )
    for runner in (lambda: _run_imap(monkeypatch, [raw]), lambda: _run_s3(monkeypatch, raw)):
        _reset(env)
        out = runner()
        assert out["errors"] == []
        reps = _replies(env)
        assert len(reps) == 1 and reps[0]["classification"] == "positive-auto"


def test_zero_width_optout_evasion_still_suppresses(env, monkeypatch):
    raw = _simple("Please unsub\u200bscribe me.\r\n".encode("utf-8"))
    for runner in (lambda: _run_imap(monkeypatch, [raw]), lambda: _run_s3(monkeypatch, raw)):
        _reset(env)
        out = runner()
        assert out["errors"] == []
        reps = _replies(env)
        assert len(reps) == 1 and reps[0]["classification"] == "negative-auto"


def test_broken_multipart_boundary_and_invalid_base64_never_crash(env, monkeypatch):
    raw = (
        f"From: {SENDER}\r\nTo: {MAILBOX}\r\nSubject: Re: offer\r\n"
        "Message-ID: <badmp@fixture.test>\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/alternative; boundary="BND"\r\n\r\n'
        "--BND\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nYes I am interested, call me.\r\n"
        "--BND\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: base64\r\n\r\n"
        "!!!not-valid-base64!!!\r\n"
    ).encode()
    for runner in (lambda: _run_imap(monkeypatch, [raw]), lambda: _run_s3(monkeypatch, raw)):
        _reset(env)
        out = runner()
        assert out["errors"] == []
        reps = _replies(env)
        assert len(reps) == 1 and reps[0]["classification"] == "positive-auto"


def test_dedupe_prevents_reprocessing_same_malformed_message(env, monkeypatch):
    raw = _simple(b"Yes I am interested, call me.")
    out1 = _run_imap(monkeypatch, [raw])
    out2 = _run_imap(monkeypatch, [raw])
    assert out1["replies"] == 1 and out2["replies"] == 0
    assert len(_replies(env)) == 1


# RESOLVED n5-06 batch3: scan-full won over scan-caps — the cap-era expectation (tail
# opt-out invisible -> positive-auto) was itself the compliance defect OC-19 pinned.
# Invariant now: both transports scan the full body, AGREE, and the tail opt-out
# suppresses; storage alone is bounded.
def test_s3_huge_body_must_not_flip_classification_vs_imap(env, monkeypatch):
    raw = _simple(b"Yes I am interested, call me.\r\n" + b"A" * 200000 + b"\r\nPlease unsubscribe me.\r\n")
    _reset(env)
    _run_imap(monkeypatch, [raw])
    imap = _replies(env)[0]
    _reset(env)
    _run_s3(monkeypatch, raw)
    s3 = _replies(env)[0]
    assert s3["classification"] == imap["classification"] == "negative-auto"
    assert len(s3["body"]) <= ses.MAX_INGEST_BODY_CHARS and len(s3["body"]) == len(imap["body"])  # storage bound + transport parity


# RESOLVED n5-06 batch3: same scan-full resolution — the multi-part tail opt-out
# must be detected (suppression) while the stored body stays bounded.
def test_imap_total_body_must_be_bounded_across_multipart(env, monkeypatch):
    parts = [b"Yes I am interested, call me.\r\n" + b"A" * 5000 for _ in range(19)]
    parts.append(b"Please unsubscribe me.\r\n")
    raw = _multipart(parts)
    _reset(env)
    out = _run_imap(monkeypatch, [raw])
    assert out["errors"] == []
    assert len(_replies(env)) == 1
    rep = _replies(env)[0]
    assert rep["classification"] == "negative-auto"
    assert len(rep["body"]) <= ses.MAX_INGEST_BODY_CHARS  # storage bound holds


# INVERTED n5: real headers, auth-suspect never suppresses
def test_auth_header_failure_must_hold_optout_for_review(env, monkeypatch):
    raw = (
        f"From: {SENDER}\r\nTo: {MAILBOX}\r\nSubject: Re: offer\r\n"
        "Message-ID: <auth@fixture.test>\r\n"
        "Authentication-Results: mx.example.com; spf=fail; dkim=fail\r\n"
        'Content-Type: text/plain; charset="utf-8"\r\n\r\nPlease unsubscribe me.\r\n'
    ).encode()
    for runner in (lambda: _run_imap(monkeypatch, [raw]), lambda: _run_s3(monkeypatch, raw)):
        _reset(env)
        out = runner()
        assert out["errors"] == []
        reps = _replies(env)
        assert len(reps) == 1 and reps[0]["classification"] == "negative-review"
        c = sqlite3.connect(str(env["odb"]))
        assert c.execute("SELECT count(*) FROM blocklist").fetchone()[0] == 0
        c.close()
