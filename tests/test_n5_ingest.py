"""Round n5-06 (OC-19) — ingest robustness fuzz: IMAP + S3 reply ingest.

Card: fuzz the reply ingest paths (IMAP + S3) with malformed MIME, missing
headers, huge bodies, null bytes, encoding declarations that lie, multipart
boundary violations. Nothing should crash ingest or corrupt classification.

Two harnesses drive the REAL poll functions end-to-end against tmp DBs:
  * S3:  ses.poll_s3_inbound (fake aws_client/FakeS3) -> record_inbound_message
  * IMAP: ses.imap_poll_once (FakeIMAP4_SSL) -> inline classification (ses.py:3205+)
Both share decode_mime_header / strip_quoted_reply / intent regexes, so most
cases run through BOTH paths (parametrised by "path").

Confirmed defects are pinned as strict-xfail with file:line evidence in the
test name/reason and in docs/coordination/findings/n5-06-oc-19.md. Everything
else asserts current correct behaviour and must keep passing.
Synthetic fixtures only; all side-effecting collaborators are stubbed.
"""
import base64
import re
import sqlite3

import pytest

import app.outreach as outreach
import app.ses as ses

DOT = "D1"
SENDER = "carrier@smallco.com"
HDR = (b"From: Carrier <carrier@smallco.com>\r\nTo: dispatch@example.test\r\n"
       b"Subject: Re: hi\r\nMessage-ID: <m1@example.test>\r\nMIME-Version: 1.0\r\n")
OPT = b"please unsubscribe me and remove me from your list"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb, raising=False)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)
    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, "
        "email_address TEXT, phy_state TEXT, has_email INTEGER, company_officer TEXT, "
        "phone TEXT, cell_phone TEXT, power_units INTEGER)")
    fc.execute("INSERT INTO leads VALUES('D1','Synthetic Carrier','carrier@smallco.com',"
               "'TX',1,'Officer','555-0100','555-0100',10)")
    fc.commit()
    fc.close()
    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    c.commit()
    c.close()
    # isolate every side effect: no mail, no webhook, no SMS, no LLM network
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: None)
    monkeypatch.setattr(ses, "fire_webhook", lambda *a, **k: None)
    monkeypatch.setattr(ses, "handle_positive_reply", lambda *a, **k: True)
    monkeypatch.setattr(ses, "llm_classify_reply", lambda *a, **k: "other")
    import app.alerts as alerts
    monkeypatch.setattr(alerts, "send_sms", lambda *a, **k: None)
    return {"odb": odb, "fdb": fdb, "ses": ses}


def _reset(env):
    """Clean slate per case. NOTE: creates imap_processed (as the first real
    IMAP poll does, ses.py:3138) so S3 cases run in the post-first-poll state;
    the fresh-DB xfail test drops it again explicitly."""
    c = ses.connect()
    c.execute("CREATE TABLE IF NOT EXISTS imap_processed(message_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)")
    c.execute("DELETE FROM replies")
    c.execute("DELETE FROM blocklist")
    c.execute("DELETE FROM imap_processed")
    c.execute("DELETE FROM outreach_leads")
    c.execute("INSERT OR REPLACE INTO outreach_leads(dot_number,status,next_follow_up,created_at,updated_at)"
              " VALUES('D1','contacted','2001-01-01','2026-01-01','2026-01-01')")
    c.execute("DELETE FROM sent_messages WHERE dot_number='D1'")
    c.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at,rfc_message_id)"
              " VALUES('D1','carrier@smallco.com','hi','body','tok1','sent','2026-01-01T09:00:00Z','<seed@x.test>')")
    c.commit()
    return c


def _state(c):
    row = c.execute("SELECT classification, sender, body FROM replies ORDER BY id DESC LIMIT 1").fetchone()
    lead = c.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    return {
        "cls": row["classification"] if row else None,
        "body_len": len(row["body"] or "") if row else 0,
        "blocked": ses.is_blocked(c, SENDER),
        "lead": lead["status"] if lead else None,
        "n_replies": c.execute("SELECT count(*) FROM replies").fetchone()[0],
    }


class FakeS3:
    def __init__(self, objs, fail_keys=()):
        self.objs = objs  # [(key, raw)]
        self.fail_keys = set(fail_keys)

    def list_objects_v2(self, Bucket=None, Prefix=None, MaxKeys=None):
        return {"Contents": [{"Key": k, "LastModified": i} for i, (k, _) in enumerate(self.objs)]}

    def get_object(self, Bucket=None, Key=None):
        if Key in self.fail_keys:
            raise RuntimeError("transient S3 boom")
        raw = dict(self.objs)[Key]

        class Body:
            def read(self):
                return raw

        return {"Body": Body()}


class FakeIMAP:
    def __init__(self, raws, fail_header_nums=()):
        self.raws = raws
        self.fail_header_nums = set(fail_header_nums)

    def login(self, username, password):
        pass

    def select(self, box):
        return ("OK", [b"1"])

    def search(self, charset, criterion):
        return ("OK", [" ".join(str(i + 1) for i in range(len(self.raws))).encode()])

    def fetch(self, num, spec):
        n = int(num)
        if "HEADER.FIELDS" in spec:
            if n in self.fail_header_nums:
                return ("OK", [])  # malformed server response: no header block at all
            head = self.raws[n - 1].split(b"\r\n\r\n")[0].split(b"\n\n")[0]
            m = re.search(rb"(?im)^Message-ID:.*$", head)
            return ("OK", [(b"hdr", (m.group(0) + b"\r\n") if m else b"")])
        return ("OK", [(b"body", self.raws[n - 1])])

    def logout(self):
        pass


def run_s3(env, monkeypatch, raws, fail_keys=()):
    """raws: bytes or list[bytes]. Returns (poll_result, state_dict)."""
    if isinstance(raws, bytes):
        raws = [raws]
    objs = [("inbound/m%d.eml" % (i + 1), r) for i, r in enumerate(raws)]
    c = _reset(env)
    monkeypatch.setattr(ses, "aws_client", lambda svc, settings: FakeS3(objs, fail_keys))
    try:
        res = ses.poll_s3_inbound({}, c)
        return res, _state(c)
    finally:
        c.close()


def run_imap(env, monkeypatch, raws, fail_header_nums=()):
    if isinstance(raws, bytes):
        raws = [raws]
    c = _reset(env)
    c.execute("DELETE FROM sender_accounts")
    c.execute(
        "INSERT INTO sender_accounts(sender_email,label,sender_name,smtp_username,app_password,"
        "reply_to,daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,"
        "imap_port,provider,created_at) VALUES('dispatch@example.test','a','S',"
        "'dispatch@example.test','pw','r@example.test',200,1,0,'2026-01-01','',0,"
        "'imap.gmail.com',993,'gmail','2026-01-01')")
    c.execute("INSERT OR REPLACE INTO settings(key,value,updated_at)"
              " VALUES('imap_enabled','1','2026-01-01')")
    c.commit()
    monkeypatch.setattr(ses, "dec_password", lambda v: "pw")
    monkeypatch.setattr(ses.imaplib, "IMAP4_SSL",
                        lambda host, port: FakeIMAP(raws, fail_header_nums))
    try:
        res = ses.imap_poll_once()
        return res, _state(c)
    finally:
        c.close()


def both_paths(env, monkeypatch, raw):
    """Run one raw message through S3 then IMAP; return (s3_state, imap_state)."""
    _, s3st = run_s3(env, monkeypatch, raw)
    _, imst = run_imap(env, monkeypatch, raw)
    return s3st, imst


def simple(body, extra_hdr=b"Content-Type: text/plain; charset=utf-8\r\n"):
    return HDR + extra_hdr + b"\r\n" + body


# Corpus shared across path-parametrised cases
def case_boundary_mismatch():
    return (HDR + b'Content-Type: multipart/mixed; boundary="XYZ"\r\n\r\n--ABC\r\n'
            b"Content-Type: text/plain\r\n\r\n" + OPT + b"\r\n--ABC--\r\n")


def case_no_boundary_param():
    return (HDR + b"Content-Type: multipart/mixed\r\n\r\n--ABC\r\n"
            b"Content-Type: text/plain\r\n\r\n" + OPT + b"\r\n--ABC--\r\n")


def case_boundary_in_body():
    return (HDR + b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n--B\r\n'
            b"Content-Type: text/plain\r\n\r\nhello first part\r\n--B\r\n" + OPT + b"\r\n--B--\r\n")


def case_nested():
    return (HDR + b'Content-Type: multipart/mixed; boundary="O"\r\n\r\n--O\r\n'
            b'Content-Type: multipart/alternative; boundary="I"\r\n\r\n--I\r\n'
            b"Content-Type: text/plain\r\n\r\n" + OPT + b"\r\n--I--\r\n--O--\r\n")


def case_attachment_first():
    return (HDR + b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n--B\r\n'
            b"Content-Type: application/octet-stream\r\n"
            b'Content-Disposition: attachment; filename="x.bin"\r\n\r\n\x00\x01\x02binary\r\n--B\r\n'
            b"Content-Type: text/plain\r\n\r\n" + OPT + b"\r\n--B--\r\n")


def case_deep60():
    deep = OPT
    for i in range(60):
        deep = (b'Content-Type: multipart/mixed; boundary="N%d"\r\n\r\n--N%d\r\n' % (i, i)
                + deep + b"\r\n--N%d--\r\n" % i)
    return HDR + deep


def case_deep2000():
    deep = OPT
    for i in range(2000):
        deep = (b'Content-Type: multipart/mixed; boundary="N%d"\r\n\r\n--N%d\r\n' % (i, i)
                + deep + b"\r\n--N%d--\r\n" % i)
    return HDR + deep


def case_many_parts():
    parts = b"".join(b'--B\r\nContent-Type: text/plain\r\n\r\nfiller text here\r\n' for _ in range(50))
    return HDR + b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n' + parts + \
        b"--B\r\nContent-Type: text/plain\r\n\r\n" + OPT + b"\r\n--B--\r\n"


# ---------------- baselines both paths must classify ----------------

def test_baseline_simple_optout_and_positive_both_paths(env, monkeypatch):
    s3st, imst = both_paths(env, monkeypatch, simple(OPT))
    for st in (s3st, imst):
        assert st["cls"] == "negative-auto" and st["blocked"] is True
    pos = b"Yes I am interested, please tell me more about rates"
    s3st, imst = both_paths(env, monkeypatch, simple(pos))
    for st in (s3st, imst):
        assert st["cls"] == "positive-auto" and st["blocked"] is False


def test_empty_message_no_crash_both_paths(env, monkeypatch):
    res, st = run_s3(env, monkeypatch, b"")
    assert res["errors"] == [] and res["replies"] == 0 and st["n_replies"] == 0
    res, st = run_imap(env, monkeypatch, b"")
    assert res["errors"] == [] and res["replies"] == 0 and st["n_replies"] == 0


def test_headerless_body_only_dropped_without_crash(env, monkeypatch):
    """No From/message headers at all: unattributable, dropped silently by both
    paths (ses.py:9069 S3 skip on empty sender; :3205 IMAP same gate). No crash,
    no reply row, no suppression — and no misleading classification."""
    s3st, imst = both_paths(env, monkeypatch, OPT)
    for st in (s3st, imst):
        assert st["n_replies"] == 0 and st["blocked"] is False


@pytest.mark.parametrize("kind", ["b64", "qp"])
def test_proper_transfer_encodings_detected_both_paths(env, monkeypatch, kind):
    if kind == "b64":
        raw = HDR + b"Content-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n" \
            + base64.b64encode(OPT)
    else:
        raw = HDR + b"Content-Type: text/plain\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n" \
            b"please unsubscri=\r\nbe me and remove me"
    s3st, imst = both_paths(env, monkeypatch, raw)
    for st in (s3st, imst):
        assert st["cls"] == "negative-auto" and st["blocked"] is True


DETECT_CASES = [
    ("boundary_mismatch", case_boundary_mismatch),
    ("no_boundary_param", case_no_boundary_param),
    ("boundary_in_body", case_boundary_in_body),
    ("nested_multipart", case_nested),
    ("attachment_first", case_attachment_first),
    ("deep60", case_deep60),
    ("many_parts_50", case_many_parts),
]


@pytest.mark.parametrize("name,make", DETECT_CASES, ids=[n for n, _ in DETECT_CASES])
def test_malformed_multipart_still_detects_optout_both_paths(env, monkeypatch, name, make):
    """Parser robustness that HOLDS: email-lib defect tolerance + walk()
    extraction still surfaces the opt-out (ses.py:3185-3190 / 9054-9066)."""
    s3st, imst = both_paths(env, monkeypatch, make())
    for st in (s3st, imst):
        assert st["cls"] == "negative-auto" and st["blocked"] is True, name


def test_charset_lies_detected_both_paths(env, monkeypatch):
    raw = HDR + b"Content-Type: text/plain; charset=utf-8\r\n\r\ncaf\xe9 please unsubscribe me \xff"
    s3st, imst = both_paths(env, monkeypatch, raw)
    for st in (s3st, imst):
        assert st["blocked"] is True
    # bogus encoded-word charset in Subject: decode fails -> raw returned
    # (ses.py:2301-2305) and the literal word still matches the intent regex.
    raw2 = (b"From: Carrier <carrier@smallco.com>\r\nSubject: =?bogus-xyz?Q?unsubscribe?=\r\n"
            b"Message-ID: <mb@example.test>\r\nContent-Type: text/plain\r\n\r\nhello there friend")
    s3st, imst = both_paths(env, monkeypatch, raw2)
    for st in (s3st, imst):
        assert st["blocked"] is True


def test_singlepart_html_detected_both_paths(env, monkeypatch):
    raw = HDR + b"Content-Type: text/html\r\n\r\n<p>please unsubscribe me</p>"
    s3st, imst = both_paths(env, monkeypatch, raw)
    for st in (s3st, imst):
        assert st["blocked"] is True


def test_display_name_only_optout_not_detected_characterisation(env, monkeypatch):
    """Examined, not pinned as a defect: opt-out words confined to the From
    DISPLAY NAME are not searched (subject+body only, ses.py:3228/8971)."""
    raw = (b"From: Unsubscribe Me <carrier@smallco.com>\r\nSubject: hello\r\n"
           b"Message-ID: <md@example.test>\r\nContent-Type: text/plain\r\n\r\n"
           b"just saying hello there friend")
    s3st, imst = both_paths(env, monkeypatch, raw)
    for st in (s3st, imst):
        assert st["cls"] == "" and st["blocked"] is False


def test_huge_body_s3_detected_and_stored_body_capped(env, monkeypatch):
    raw = simple(b"y" * 2_000_000 + b" " + OPT)
    _, st = run_s3(env, monkeypatch, raw)
    assert st["blocked"] is True
    assert st["body_len"] <= 20000  # storage cap ses.py:8987 holds despite uncapped parse


def test_poison_message_does_not_block_good_message_either_path(env, monkeypatch):
    """A message that makes the parser blow up (2000-deep nesting ->
    RecursionError inside walk) is isolated per-message/per-object: the poll
    returns normally with the error recorded, and the following good message
    is still ingested. ses.py:3373-3374 (IMAP), :9073-9074 (S3)."""
    poison, good = case_deep2000(), simple(OPT)
    res, st = run_s3(env, monkeypatch, [poison, good])
    assert res["errors"] and st["blocked"] is True and st["cls"] == "negative-auto"
    res, st = run_imap(env, monkeypatch, [poison, good])
    assert res["errors"] and st["blocked"] is True and st["cls"] == "negative-auto"


def test_imap_flaky_header_fetch_isolated_and_retriable(env, monkeypatch):
    """Header fetch returning no data raises inside the per-message guard
    (ses.py:3172 hdr_data[0]) — recorded as an error, the NEXT message still
    ingests, and the poisoned message is NOT marked processed (the insert at
    :3180 happens after a successful full fetch), so it retries next poll."""
    res, st = run_imap(env, monkeypatch, [simple(OPT), simple(b"Yes I am interested, tell me more")],
                       fail_header_nums={1})
    assert res["errors"] and st["cls"] == "positive-auto"
    c = ses.connect()
    try:
        processed = {r[0] for r in c.execute("SELECT message_id FROM imap_processed").fetchall()}
    finally:
        c.close()
    assert processed == {"<m1@example.test>"}  # only the good message (same Message-ID)


# ---------------- confirmed defects: strict-xfail pins ----------------
# Each test below encodes the DESIRED compliance/robustness behaviour and
# fails against current master (xfail). Evidence lines cite app/ses.py @20d63db.

@pytest.mark.xfail(strict=True, reason="IMAP caps each part at 5000 chars (ses.py:3188) so an opt-out after char 5000 is invisible on IMAP while S3 detects it — path parity break")
def test_xfail_imap_optout_beyond_5k_part_cap(env, monkeypatch):
    raw = simple(b"x " * 4000 + OPT)  # opt-out starts ~char 8000
    _, s3st = run_s3(env, monkeypatch, raw)
    assert s3st["blocked"] is True  # S3 path (no cap, ses.py:9058) sees it
    _, imst = run_imap(env, monkeypatch, raw)
    assert imst["blocked"] is True  # desired: IMAP parity


@pytest.mark.parametrize("path", ["s3", "imap"])
@pytest.mark.xfail(strict=True, reason="multipart extraction only collects text/plain parts (ses.py:3187 IMAP, :9056 S3); an HTML-only multipart reply's opt-out is never seen")
def test_xfail_html_only_multipart_optout_both_paths(env, monkeypatch, path):
    raw = (HDR + b'Content-Type: multipart/alternative; boundary="B"\r\n\r\n--B\r\n'
           b"Content-Type: text/html\r\n\r\n<html><body><p>please unsubscribe me</p></body></html>\r\n--B--\r\n")
    st = run_s3(env, monkeypatch, raw)[1] if path == "s3" else run_imap(env, monkeypatch, raw)[1]
    assert st["blocked"] is True


@pytest.mark.parametrize("path", ["s3", "imap"])
@pytest.mark.xfail(strict=True, reason="declared base64 with a plain-text body decodes to garbage (ses.py:3188/9058 get_payload(decode=True)); the literal opt-out is lost on both paths")
def test_xfail_b64_declared_plain_body_optout_both_paths(env, monkeypatch, path):
    raw = HDR + b"Content-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n" + OPT
    st = run_s3(env, monkeypatch, raw)[1] if path == "s3" else run_imap(env, monkeypatch, raw)[1]
    assert st["blocked"] is True


@pytest.mark.parametrize("path,body", [
    ("s3", b"please remove\x00me from your list"),
    ("imap", b"please remove\x00me from your list"),
    ("s3", b"please unsub\x00scribe me now"),
    ("imap", b"please unsub\x00scribe me now"),
], ids=["s3-remove-nul-me", "imap-remove-nul-me", "s3-unsub-nul-scribe", "imap-unsub-nul-scribe"])
@pytest.mark.xfail(strict=True, reason="NUL (Cc) survives _norm_for_intent_match which strips only Cf and collapses whitespace (ses.py:2345-2346), splitting opt-out phrases past the regex")
def test_xfail_nul_split_optout_both_paths(env, monkeypatch, path, body):
    raw = simple(body)
    st = run_s3(env, monkeypatch, raw)[1] if path == "s3" else run_imap(env, monkeypatch, raw)[1]
    assert st["blocked"] is True


WORD_SPLIT_CASES = [
    ("entity", b"please unsub&#115;cribe me"),
    ("newline_in_word", b"please unsubscri\nbe me now"),
    ("space_in_word", b"please unsubscri be me now"),
]


@pytest.mark.parametrize("path,body", [
    (p, b) for p, _ in [(p, None) for p in ("s3", "imap")] for _, b in [(n, bb) for n, bb in WORD_SPLIT_CASES]
], ids=["s3-entity", "s3-newline", "s3-space", "imap-entity", "imap-newline", "imap-space"])
@pytest.mark.xfail(strict=True, reason="word-internal splits (HTML entity, newline, space) are not rejoined by _norm_for_intent_match (ses.py:2344-2346) so the opt-out word never matches; phrase-level splits ARE handled there")
def test_xfail_word_internal_split_optout_both_paths(env, monkeypatch, path, body):
    raw = simple(body)
    st = run_s3(env, monkeypatch, raw)[1] if path == "s3" else run_imap(env, monkeypatch, raw)[1]
    assert st["blocked"] is True


@pytest.mark.xfail(strict=True, reason="poll_s3_inbound SELECTs imap_processed (ses.py:9041) but only imap_poll_once CREATEs it (ses.py:3138); on a fresh DB the S3 poll raises OperationalError and the whole batch aborts")
def test_xfail_s3_fresh_db_without_imap_processed_table(env, monkeypatch):
    c = _reset(env)
    c.execute("DROP TABLE imap_processed")
    c.commit()
    monkeypatch.setattr(ses, "aws_client",
                        lambda svc, settings: FakeS3([("inbound/m1.eml", simple(OPT))]))
    try:
        res = ses.poll_s3_inbound({}, c)
        st = _state(c)
    finally:
        c.close()
    assert res["replies"] == 1 and st["blocked"] is True


@pytest.mark.xfail(strict=True, reason="S3 poll marks the object processed BEFORE reading it (ses.py:9047 insert vs :9049 get_object); a transient read failure permanently loses the message — it is never retried")
def test_xfail_s3_transient_read_failure_must_not_mark_processed(env, monkeypatch):
    raw = simple(OPT)
    c = _reset(env)
    monkeypatch.setattr(ses, "aws_client",
                        lambda svc, settings: FakeS3([("inbound/a.eml", raw)], fail_keys={"inbound/a.eml"}))
    res = ses.poll_s3_inbound({}, c)
    assert res["errors"]
    keys = {r[0] for r in c.execute("SELECT message_id FROM imap_processed").fetchall()}
    c.close()
    assert "s3:inbound/a.eml" not in keys  # desired: unmarked -> retried next poll
    _, st = run_s3(env, monkeypatch, raw)  # healthy retry (reset clears processed in this helper


@pytest.mark.parametrize("path", ["s3", "imap"])
@pytest.mark.xfail(strict=True, reason="From-less mail is dropped before thread matching (IMAP sender gate ses.py:3205, S3 skip :9069) even when In-Reply-To/References identify the lead; match_thread_dot (ses.py:2983) is never consulted")
def test_xfail_fromless_thread_matched_optout_both_paths(env, monkeypatch, path):
    raw = (b"To: dispatch@example.test\r\nSubject: Re: hi\r\nIn-Reply-To: <seed@x.test>\r\n"
           b"Message-ID: <m9@example.test>\r\nContent-Type: text/plain\r\n\r\n" + OPT)
    st = run_s3(env, monkeypatch, raw)[1] if path == "s3" else run_imap(env, monkeypatch, raw)[1]
    assert st["n_replies"] >= 1 and st["blocked"] is True


@pytest.mark.xfail(strict=True, reason="direct poll_s3_inbound on a conn without fmcsa attached (ses.connect never attaches, outreach.py:59-69; only the background wrapper attaches, ses.py:5822) leaves lead status='replied' while the sender is blocked; IMAP path sets do_not_contact (ses.py:3362 via suppress_email fmcsa match :9117-9124)")
def test_xfail_s3_lead_status_parity_direct_poll(env, monkeypatch):
    _, st = run_s3(env, monkeypatch, simple(OPT))
    assert st["blocked"] is True
    assert st["lead"] == "do_not_contact"
