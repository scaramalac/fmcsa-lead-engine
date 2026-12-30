"""n4-02 inbox ambiguity adversarial probe (OC-13).

Attacks PR #311's _ambiguous_quoted_chain fix through the REAL S3 ingest path
(ses.record_inbound_message) with synthetic fixtures — unlike a re-implementation
of the gate, every assertion here exercises the shipped classification code,
LLM-fallback wiring, and suppression side effects end to end.

Compliance question under test: can a real opt-out be misrouted to review (or
worse) and never suppress?
"""
from __future__ import annotations

import re
import sqlite3

import pytest

import app.ses as ses

SENDER = "carrier@example.test"

# positive first block + real human opt-out in second paragraph (unmarked, so
# strip_quoted_reply keeps it — the OC-15 leak precondition). 5 words: below
# the LLM-fallback threshold, so classification is purely rule-driven.
AMBIGUOUS_OPTOUT = "Sounds good\n\nPlease unsubscribe me"
# >=8 words so the LLM fallback fires once cls is empty
AMBIGUOUS_LONG = (
    "Sounds good, I am interested in learning more about your terms and pricing "
    "before we decide anything at all.\n\n"
    "Please unsubscribe me from your list immediately."
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Disposable outreach.db + fmcsa.db, wired like tests/test_reply_pipeline_deep."""
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))

    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb, raising=False)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, "
        "email_address TEXT, phy_state TEXT, company_officer TEXT, phone TEXT, "
        "cell_phone TEXT, power_units INTEGER, authority_grant_date TEXT)"
    )
    fc.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,phy_state,phone,cell_phone,power_units) "
        "VALUES('DOT1','Acme Haul LLC',?,'TX','555-0100','555-0100',1)",
        (SENDER,),
    )
    fc.commit()
    fc.close()

    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    c.execute(
        "CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', "
        "reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)"
    )
    c.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,rfc_message_id,step_order) "
        "VALUES('DOT1',?,'subj','body','sent','2026-01-01T09:00:00Z','<seed@x.test>',1)",
        (SENDER,),
    )
    c.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) "
        "VALUES('DOT1',?,'follow up','body','pending','2026-01-02','2026-01-01','2026-01-01',2)",
        (SENDER,),
    )
    c.commit()
    c.close()

    # side-effect guards: no real notifications / webhooks / SMS
    monkeypatch.setattr(ses, "fire_webhook", lambda *a, **k: None)
    monkeypatch.setattr(ses, "send_notification", lambda *a, **k: None)
    monkeypatch.setattr(ses, "send_lead_sms", lambda *a, **k: False)
    import app.alerts as alerts
    monkeypatch.setattr(alerts, "send_sms", lambda *a, **k: None)

    # controlled LLM fallback (None = not called; tests set a return value)
    holder = {"llm": None, "calls": 0}

    def fake_llm(conn, subject, text):
        holder["calls"] += 1
        return holder["llm"] or ""

    monkeypatch.setattr(ses, "llm_classify_reply", fake_llm)

    def db():
        conn = sqlite3.connect(str(odb), timeout=15)
        conn.row_factory = sqlite3.Row
        ses.ensure_fmcsa_attached(conn)
        return conn

    return {"db": db, "llm": holder}


def _record(env, text, subject="Re: subj", mid="<m1@x.test>"):
    conn = env["db"]()
    try:
        ok = ses.record_inbound_message(conn, SENDER, subject, text, mid, "stan@test.example")
        conn.commit()
        assert ok is True
    finally:
        conn.close()


def _state(env):
    conn = env["db"]()
    try:
        cls = conn.execute(
            "SELECT classification FROM replies ORDER BY id DESC LIMIT 1"
        ).fetchone()
        blocked = conn.execute("SELECT count(*) c FROM blocklist").fetchone()
        lead = conn.execute(
            "SELECT status FROM outreach_leads WHERE dot_number='DOT1'"
        ).fetchone()
        events = [r[0] for r in conn.execute(
            "SELECT event_type FROM outreach_events ORDER BY id"
        ).fetchall()]
        return {
            "classification": cls[0] if cls else None,
            "blocklist": int(blocked["c"]),
            "lead": lead[0] if lead else None,
            "events": events,
        }
    finally:
        conn.close()


# --- the core compliance question ------------------------------------------

def test_real_opt_out_second_paragraph_recorded_for_review_never_suppressed(env):
    # Positive first paragraph + genuine human opt-out in paragraph two.
    # Ambiguity guard fires => classification stays '' (review), no blocklist
    # row, lead untouched by suppression machinery. This IS the misroute:
    # the opt-out never suppresses unless an operator eventually acts.
    _record(env, AMBIGUOUS_OPTOUT)
    s = _state(env)
    assert s["classification"] == ""  # review bucket
    assert s["blocklist"] == 0        # never suppressed
    assert s["lead"] == "replied"     # mark_reply only; no not_interested/dnc
    assert env["llm"]["calls"] == 0   # 5 words: LLM fallback never fires


def test_subject_opt_out_also_quarantined_by_body_ambiguity(env):
    # Subject carries an explicit opt-out, body is ambiguous => the guard's
    # `not ambiguous_chain` gate suppresses the subject signal too.
    _record(env, AMBIGUOUS_OPTOUT, subject="Please unsubscribe")
    s = _state(env)
    assert s["classification"] == ""
    assert s["blocklist"] == 0
    assert s["lead"] == "replied"


def test_subject_opt_out_suppresses_when_body_not_ambiguous(env):
    # Control: benign (non-ambiguous) body + opt-out subject => subject signal
    # alone suppresses, proving the subject channel works without ambiguity.
    _record(env, "Thanks for reaching out, I will review it.", subject="Please unsubscribe")
    s = _state(env)
    assert s["classification"] == "negative-auto"
    assert s["blocklist"] == 1
    assert s["lead"] == "do_not_contact"


def test_intended_quoted_chain_shape_still_routes_to_review(env):
    # OC-15 pattern with unmarked quoted text (marker-free so it survives
    # strip_quoted_reply) => review, not suppression.
    _record(env, "Yes I am interested, tell me more.\n\nsomeone wrote:\nplease unsubscribe me")
    s = _state(env)
    assert s["classification"] == ""
    assert s["blocklist"] == 0


# --- LLM fallback can override the quarantine (both directions) -------------

def test_llm_positive_overrides_quarantine_into_hot_positive(env):
    # >=8 words => LLM fires on the ambiguous reply. A 'positive' answer
    # escalates the very text that contains an opt-out to hot-positive:
    # quarantine defeated in the compliance-worst direction.
    env["llm"]["llm"] = "positive"
    _record(env, AMBIGUOUS_LONG)
    s = _state(env)
    assert env["llm"]["calls"] == 1
    assert s["classification"] == "positive-llm"
    assert s["blocklist"] == 0
    assert s["lead"] == "positive"          # lead escalated, opt-out ignored
    assert "positive_reply_auto" in s["events"]


def test_llm_negative_in_s3_ingest_never_suppresses(env):
    # IMAP wiring converts negative-llm -> auto_negative (ses.py:3162);
    # the S3 record_inbound_message path does NOT. Same reply, same LLM
    # answer: recorded as negative-llm but no blocklist row, no lead change,
    # no queue cancel from suppression machinery.
    env["llm"]["llm"] = "negative"
    _record(env, AMBIGUOUS_LONG)
    s = _state(env)
    assert s["classification"] == "negative-llm"
    assert s["blocklist"] == 0
    assert s["lead"] == "replied"           # NOT not_interested / do_not_contact
    assert "negative_reply_suppressed" not in s["events"]
    assert "negative_reply_auto" not in s["events"]


def test_llm_not_interested_never_suppresses_either_path(env):
    # The most likely LLM label for a polite 'unsubscribe me' is not_interested;
    # neither ingest path maps not_interested-llm to any enforcement action.
    env["llm"]["llm"] = "not_interested"
    _record(env, AMBIGUOUS_LONG)
    s = _state(env)
    assert s["classification"] == "not_interested-llm"
    assert s["blocklist"] == 0
    assert s["lead"] == "replied"


# --- obfuscation defeats both the ambiguity guard and the negative regex ----

def test_zero_width_obfuscated_opt_out_becomes_positive_auto(env):
    # ZWSP inside 'unsubscribe' defeats NEGATIVE_REPLY_RE in block two, so the
    # ambiguity guard never fires either; block-one positive => positive-auto,
    # hot-lead automation runs, nothing suppresses.
    _record(env, "Sounds good\n\nun\u200bsubscribe me")
    s = _state(env)
    assert s["classification"] == "positive-auto"
    assert s["blocklist"] == 0
    assert s["lead"] == "positive"
    assert "positive_reply_auto" in s["events"]


# --- controls: baseline suppression still works through the real path -------

def test_single_newline_keeps_opt_out_in_same_block_and_suppresses(env):
    _record(env, "Sounds good\nPlease unsubscribe me")
    s = _state(env)
    assert s["classification"] == "negative-auto"
    assert s["blocklist"] == 1
    assert s["lead"] == "do_not_contact"
    assert "negative_reply_suppressed" in s["events"]


def test_mixed_same_block_suppresses(env):
    _record(env, "Sounds good but please unsubscribe me")
    s = _state(env)
    assert s["classification"] == "negative-auto"
    assert s["blocklist"] == 1
    assert s["lead"] == "do_not_contact"


# --- source pins: gate parity and the LLM wiring asymmetry ------------------

def _ses_source() -> str:
    import app.ses as m
    with open(m.__file__, encoding="utf-8") as f:
        return f.read()


def test_both_ingest_paths_share_identical_ambiguity_gate():
    src = _ses_source()
    gate_lines = [
        ln.strip() for ln in src.splitlines()
        if "ambiguous_chain = _ambiguous_quoted_chain" in ln
        or ("auto_negative = not ambiguous_chain" in ln)
        or ("auto_positive = (not auto_negative) and not ambiguous_chain" in ln)
    ]
    # exactly three gate lines per ingest path, two paths => 6 lines, 3 unique
    assert len(gate_lines) == 6, gate_lines
    assert len(set(gate_lines)) == 3, gate_lines


def test_imap_wires_negative_llm_to_suppression_but_s3_does_not():
    src = _ses_source()
    # IMAP ingest block (inside the poll loop) converts negative-llm -> auto_negative
    assert 'if cls in ("negative-llm",)' in src
    # ...but record_inbound_message (S3) contains no such conversion
    m = re.search(
        r"def record_inbound_message\(.*?(?=\n\ndef |\n@router)",
        src, re.S,
    )
    assert m, "record_inbound_message not found"
    body = m.group(0)
    assert "negative-llm" not in body
    # positive IS honored in both paths
    assert 'cls in ("positive-llm", "positive")' in src
    assert 'if cls and cls.startswith("positive")' in body
