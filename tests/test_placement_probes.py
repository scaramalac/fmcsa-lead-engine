"""QWEN-052: placement-probe lifecycle regression tests.

Covers:
- pending -> inbox / spam classification is exact
- never-answered probes stay pending (undetermined) until timeout, then expire to lost
  (never silently counted as inbox)
- probe tokens are unique per probe
- probe attribution stays on the correct sender account

Synthetic fixtures, no network.
"""
from datetime import datetime, timedelta

import pytest

import app.clock as clock
import app.outreach as outreach
import app.ses as ses


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    ses.ensure_placement_schema(conn)
    conn.commit()
    conn.close()

    # no network
    monkeypatch.setattr(ses, "mail_client", lambda settings: object())
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: False)

    old = clock.clock_override
    clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
    yield {"odb": odb, "fdb": fdb, "ses": ses}
    clock.clock_override = old


def _db(env):
    c = env["ses"].connect()
    c.row_factory = __import__("sqlite3").Row
    return c


def _add_ses_sender(conn, *, sid, email):
    ts = "2026-01-01 00:00:00"
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"s{sid}", email, "S", email, "pw", "reply@example.com", 200, 1, 0,
         "2026-01-01", "", 0, "", 0, "ses", ts),
    )


def _add_gmail_inbox(conn, *, sid, email):
    ts = "2026-01-01 00:00:00"
    conn.execute(
        """INSERT INTO sender_accounts(id,label,sender_email,sender_name,smtp_username,app_password,reply_to,
           daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"g{sid}", email, "G", email, "encpw", "reply@example.com", 200, 1, 0,
         "2026-01-01", "", 0, "imap.gmail.com", 993, "gmail", ts),
    )


def _insert_probe(conn, *, token, sender_id, sender_email, probe_inbox, sent_at, result="pending", folder="", checked_at=None):
    conn.execute(
        """INSERT INTO placement_probes(token,sender_account_id,sender_email,probe_inbox,sent_at,result,folder,checked_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (token, sender_id, sender_email, probe_inbox, sent_at, result, folder, checked_at),
    )


class FakeMailbox:
    def __init__(self, messages_by_folder):
        # messages_by_folder: {"INBOX": [subject...], "[Gmail]/Spam": [...]}
        self.messages_by_folder = messages_by_folder
        self.selected = None
        self.moves = []
        self.copies = []
        self.store_calls = []
        self.expunge_calls = 0

    def login(self, user, pw):
        self.user = user
        self.pw = pw

    def select(self, folder, readonly=False):
        self.selected = folder.strip('"')
        return ("OK", [b"1"])

    def search(self, charset, criteria):
        # criteria like '(SUBJECT "Placement check TOKEN")'
        subj = criteria
        if 'SUBJECT "' in subj:
            needle = subj.split('SUBJECT "')[1].rsplit('"', 1)[0]
        else:
            needle = ""
        msgs = self.messages_by_folder.get(self.selected, [])
        hits = [str(i + 1).encode() for i, s in enumerate(msgs) if needle in s]
        if not hits:
            return ("OK", [b""])
        return ("OK", [b" ".join(hits)])

    def move(self, num, dest):
        self.moves.append((self.selected, num, dest))
        return ("OK", [b""])

    def copy(self, num, dest):
        self.copies.append((self.selected, num, dest))
        return ("OK", [b""])

    def store(self, num, flagsop, flags):
        self.store_calls.append((self.selected, num, flagsop, flags))
        return ("OK", [b""])

    def expunge(self):
        self.expunge_calls += 1
        return ("OK", [b""])

    def logout(self):
        return ("BYE", [b""])


def test_send_probe_creates_pending_with_unique_token_and_sender_attribution(env, monkeypatch):
    conn = _db(env)
    _add_ses_sender(conn, sid=1, email="sender1@alpha.com")
    _add_ses_sender(conn, sid=2, email="sender2@alpha.com")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('placement_probe_inbox','probe-inbox@example.com','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('placement_probes_enabled','1','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('placement_probes_per_day','4','2026-01-01')")
    conn.commit()

    sent = []

    def fake_send_email(client, settings, recipient, subject, body, **kwargs):
        sent.append({"recipient": recipient, "subject": subject, "body": body, "account": kwargs.get("account")})
        return "msg-id"

    monkeypatch.setattr(env["ses"], "send_email", fake_send_email)

    settings = {}
    ok1 = env["ses"].send_placement_probe(conn, settings)
    # advance clock so spacing gate allows second probe
    clock.clock_override = datetime(2026, 1, 10, 14, 0, 0)
    ok2 = env["ses"].send_placement_probe(conn, settings)
    conn.commit()

    assert ok1 is True
    assert ok2 is True
    assert len(sent) == 2
    assert all(m["recipient"] == "probe-inbox@example.com" for m in sent)

    rows = conn.execute("SELECT * FROM placement_probes ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["result"] == "pending"
    assert rows[1]["result"] == "pending"
    assert rows[0]["token"] != rows[1]["token"]
    assert rows[0]["token"].startswith("pp")
    assert rows[1]["token"].startswith("pp")
    # round-robin attribution: first uses account 1 (total before insert 0), second uses account 2
    assert rows[0]["sender_account_id"] == 1
    assert rows[0]["sender_email"] == "sender1@alpha.com"
    assert rows[1]["sender_account_id"] == 2
    assert rows[1]["sender_email"] == "sender2@alpha.com"
    # token present in subject for IMAP lookup
    assert rows[0]["token"] in sent[0]["subject"]
    assert rows[1]["token"] in sent[1]["subject"]
    conn.close()


def test_check_classifies_inbox_and_spam_exactly(env, monkeypatch):
    conn = _db(env)
    _add_gmail_inbox(conn, sid=10, email="probe-inbox@example.com")
    _insert_probe(conn, token="tok-inbox", sender_id=1, sender_email="s1@alpha.com", probe_inbox="probe-inbox@example.com", sent_at="2026-01-10T10:00:00Z")
    _insert_probe(conn, token="tok-spam", sender_id=2, sender_email="s2@beta.com", probe_inbox="probe-inbox@example.com", sent_at="2026-01-10T10:00:00Z")
    conn.commit()

    fake = FakeMailbox({
        "INBOX": ["Placement check tok-inbox"],
        "[Gmail]/Spam": ["Placement check tok-spam"],
    })
    monkeypatch.setattr(env["ses"].imaplib, "IMAP4_SSL", lambda host, port: fake)
    monkeypatch.setattr(env["ses"], "dec_password", lambda v: "pw")

    found = env["ses"].check_placement_probes(conn, {})
    rows = {r["token"]: dict(r) for r in conn.execute("SELECT * FROM placement_probes").fetchall()}

    assert found == 2
    assert rows["tok-inbox"]["result"] == "inbox"
    assert rows["tok-inbox"]["folder"] == "INBOX"
    assert rows["tok-inbox"]["checked_at"] is not None
    assert rows["tok-spam"]["result"] == "spam"
    assert rows["tok-spam"]["folder"] == "[Gmail]/Spam"
    assert rows["tok-spam"]["checked_at"] is not None
    # sender attribution preserved (not overwritten by checker)
    assert rows["tok-inbox"]["sender_email"] == "s1@alpha.com"
    assert rows["tok-spam"]["sender_email"] == "s2@beta.com"
    conn.close()


def test_never_answered_probe_stays_pending_then_times_out_as_lost_not_inbox(env, monkeypatch):
    conn = _db(env)
    _add_gmail_inbox(conn, sid=10, email="probe-inbox@example.com")
    # sent 30 min ago: eligible window but not found in either folder
    _insert_probe(conn, token="tok-missing", sender_id=1, sender_email="s1@alpha.com", probe_inbox="probe-inbox@example.com", sent_at="2026-01-10T11:30:00Z")
    conn.commit()

    fake = FakeMailbox({"INBOX": [], "[Gmail]/Spam": []})
    monkeypatch.setattr(env["ses"].imaplib, "IMAP4_SSL", lambda host, port: fake)
    monkeypatch.setattr(env["ses"], "dec_password", lambda v: "pw")

    # First check: probe is not found, but must remain pending (honest undetermined) - NOT inbox/spam
    found = env["ses"].check_placement_probes(conn, {})
    row = conn.execute("SELECT result, checked_at FROM placement_probes WHERE token='tok-missing'").fetchone()
    assert found == 0
    assert row["result"] == "pending"
    assert row["checked_at"] is None

    # Still pending after another check while within 2-day window
    clock.clock_override = datetime(2026, 1, 11, 12, 0, 0)
    found2 = env["ses"].check_placement_probes(conn, {})
    row2 = conn.execute("SELECT result FROM placement_probes WHERE token='tok-missing'").fetchone()
    assert found2 == 0
    assert row2["result"] == "pending"

    # After 2 days it becomes lost (honest timeout), never inbox
    clock.clock_override = datetime(2026, 1, 13, 12, 0, 0)
    found3 = env["ses"].check_placement_probes(conn, {})
    row3 = conn.execute("SELECT result, checked_at FROM placement_probes WHERE token='tok-missing'").fetchone()
    assert found3 == 0
    assert row3["result"] == "lost"
    assert row3["checked_at"] is not None
    # confirm no inbox/spam misclassification happened
    bad = conn.execute("SELECT count(*) c FROM placement_probes WHERE token='tok-missing' AND result IN ('inbox','spam')").fetchone()["c"]
    assert bad == 0
    conn.close()


def test_probe_attribution_preserved_for_distinct_senders(env, monkeypatch):
    conn = _db(env)
    _add_gmail_inbox(conn, sid=10, email="probe-inbox@example.com")
    # two probes, different sender identities, only second lands in inbox
    _insert_probe(conn, token="tok-a", sender_id=101, sender_email="sender-a@brand1.com", probe_inbox="probe-inbox@example.com", sent_at="2026-01-10T10:00:00Z")
    _insert_probe(conn, token="tok-b", sender_id=202, sender_email="sender-b@brand2.com", probe_inbox="probe-inbox@example.com", sent_at="2026-01-10T10:05:00Z")
    conn.commit()

    fake = FakeMailbox({
        "INBOX": ["Placement check tok-b"],
        "[Gmail]/Spam": [],
    })
    monkeypatch.setattr(env["ses"].imaplib, "IMAP4_SSL", lambda host, port: fake)
    monkeypatch.setattr(env["ses"], "dec_password", lambda v: "pw")

    found = env["ses"].check_placement_probes(conn, {})
    rows = {r["token"]: dict(r) for r in conn.execute("SELECT token,sender_account_id,sender_email,result FROM placement_probes").fetchall()}

    assert found == 1
    assert rows["tok-a"]["sender_account_id"] == 101
    assert rows["tok-a"]["sender_email"] == "sender-a@brand1.com"
    assert rows["tok-a"]["result"] == "pending"  # not found, not misattributed
    assert rows["tok-b"]["sender_account_id"] == 202
    assert rows["tok-b"]["sender_email"] == "sender-b@brand2.com"
    assert rows["tok-b"]["result"] == "inbox"
    conn.close()
