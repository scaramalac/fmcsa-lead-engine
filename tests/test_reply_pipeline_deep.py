"""Deep proofs for the inbox/reply pipeline in app/ses.py.

Covers, behaviours actually implemented in app/ses.py (not aspirational ones):
  * classification transitions — auto-classification precedence in
    record_inbound_message, llm_classify_reply output parsing, and the manual
    classify/resolve/reopen endpoints including first-resolution-wins;
  * draft generation invariants — llm_draft_reply length/emoji/truncation rules,
    draft_reply_ai endpoint behaviour, pregenerate_reply_drafts eligibility;
  * thread assignment stability — thread_headers_for / match_thread_dot /
    mark_reply(_by_dot) idempotency, plus app.assignments upsert semantics;
  * SLA badge computation edges — app.sla.sla_state sub-minute/clamping edges
    and thread_sla_map scoping/selection edges (app/sla.py is pure; the map
    lives in ses.py).

Synthetic fixtures only. All external services are monkeypatched:
llm_generate (Gemini/Ollama), handle_positive_reply (notifications/SMS),
fire_webhook, and threading.Thread (the background draft spawned by a
positive manual classification).
"""
import sqlite3
import threading

import pytest
from fastapi import HTTPException

import app.ses as ses

LONG_DRAFT = (
    "Thanks for replying — happy to share the full terms and talk through "
    "rates live whenever suits you. The breakdown is simple and there is "
    "no escrow required to get started."
)


# --------------------------------------------------------------------------
# fixtures / seeding helpers
# --------------------------------------------------------------------------

@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Disposable outreach.db + fmcsa.db, wired via the env overrides that
    app.outreach.connect() / app.ses._fmcsa_path_str() read at call time."""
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
    fc.commit()
    fc.close()

    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    c.commit()
    c.close()

    def db():
        conn = sqlite3.connect(str(odb), timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    return {"odb": odb, "fdb": fdb, "ses": ses, "db": db}


def _seed_fmcsa_lead(env, dot="DOT1", email="registry@example.test",
                     company="Acme Haul LLC", state="TX", phone="555-0100"):
    fc = sqlite3.connect(str(env["fdb"]))
    fc.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,phy_state,phone,cell_phone,power_units) "
        "VALUES(?,?,?,?,?,?,1)",
        (dot, company, email, state, phone, phone),
    )
    fc.commit()
    fc.close()


def _seed_thread(env, dot="DOT1", email="carrier@example.test", sequence_id=None,
                 lead_status="follow_up", recipient=None):
    """One sent message + outreach lead + one pending queue row."""
    conn = env["db"]()
    rid = recipient or email
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,sequence_id,current_step,created_at,updated_at) "
        "VALUES(?,?,?,?,?,0,'2026-01-01','2026-01-01')",
        (dot, lead_status, "main", "", sequence_id),
    )
    cur = conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,rfc_message_id,step_order) "
        "VALUES(?,?,?,?, 'sent','2026-01-01T09:00:00Z','<seed@x.test>',1)",
        (dot, rid, "subj", "body"),
    )
    sent_id = cur.lastrowid
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) "
        "VALUES(?,?,?,?, 'pending','2026-01-02','2026-01-01','2026-01-01',2)",
        (dot, rid, "follow up", "body"),
    )
    conn.commit()
    conn.close()
    return sent_id


def _seed_reply(env, dot="DOT1", sender="carrier@example.test", classification="",
                drafted=None, body="hello there, thanks for writing",
                subject="Re: subj", created_at="2026-01-01T10:00:00Z"):
    conn = env["db"]()
    cur = conn.execute(
        "INSERT INTO replies(dot_number,sender,subject,snippet,account_email,classification,body,inbound_msg_id,created_at,drafted_reply) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (dot, sender, subject, body[:200], "stan@test.example", classification,
         body, "<inbound-1@x.test>", created_at, drafted),
    )
    rid = cur.lastrowid
    conn.commit()
    conn.close()
    return rid


def _seed_sequence(env, name, positive_id=None, negative_id=None):
    conn = env["db"]()
    cur = conn.execute(
        "INSERT INTO sequences(name,positive_sequence_id,negative_sequence_id,created_at,updated_at) "
        "VALUES(?,?,?, '2026-01-01','2026-01-01')",
        (name, positive_id, negative_id),
    )
    sid = cur.lastrowid
    conn.commit()
    conn.close()
    return sid


def _row(env, sql, params=()):
    conn = env["db"]()
    try:
        r = conn.execute(sql, params).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def _rows(env, sql, params=()):
    conn = env["db"]()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _attached_conn(env):
    conn = env["db"]()
    ses.ensure_fmcsa_attached(conn)
    return conn


class _CapturedThread:
    """threading.Thread stand-in: records the target instead of running it,
    so tests decide deterministically when (or whether) the background
    draft runs — the real thread races the uncommitted classification."""
    instances = []

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}

    def start(self):
        type(self).instances.append(self)

    def run_now(self):
        self.target(*self.args, **self.kwargs)


@pytest.fixture()
def captured_threads(monkeypatch):
    _CapturedThread.instances = []
    monkeypatch.setattr(threading, "Thread", _CapturedThread)
    return _CapturedThread.instances


def _fake_llm_generate(monkeypatch, out):
    calls = []

    def gen(conn, prompt, temperature=0.3, num_predict=200):
        calls.append({"prompt": prompt, "temperature": temperature,
                      "num_predict": num_predict})
        return out

    monkeypatch.setattr(ses, "llm_generate", gen)
    return calls


# --------------------------------------------------------------------------
# A. Auto-classification precedence (record_inbound_message)
# --------------------------------------------------------------------------

@pytest.fixture()
def inbound_spies(env, monkeypatch):
    positive_calls = []
    monkeypatch.setattr(
        ses, "handle_positive_reply",
        lambda conn, settings, dot, sender, snippet: positive_calls.append((dot, sender)),
    )
    monkeypatch.setattr(ses, "fire_webhook", lambda *a, **k: None)
    return {"positive_calls": positive_calls}


def _record(env, text, subject="Re: subj", mid="<m1@x.test>", sender="carrier@example.test", auth_header=""):
    conn = _attached_conn(env)
    try:
        ok = ses.record_inbound_message(conn, sender, subject, text, mid, "stan@test.example", auth_header=auth_header)
        conn.commit()
        return ok
    finally:
        conn.close()


def _latest_reply(env, dot="DOT1"):
    return _row(env, "SELECT * FROM replies WHERE dot_number=? ORDER BY id DESC LIMIT 1", (dot,))


def test_auto_ooo_beats_negative_and_positive_signals(env, inbound_spies):
    """OOO is checked first for the CLASSIFICATION: an auto-reply that also
    says 'unsubscribe' and 'interested' is stored as 'out_of_office' and the
    sequence pauses. Pinning today's quirk: negative-word suppression keys
    off auto_negative independently of the OOO label, so the unsubscribe
    wording still suppresses the sender (lead -> do_not_contact)."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    text = ("I am out of office until Tuesday with limited access to email. "
            "Unsubscribe me and stop emailing. Also I am interested, tell me more.")
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "out_of_office", rep
    lead = _row(env, "SELECT * FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "do_not_contact"  # suppression side effect (see docstring)
    assert lead["paused_until"]
    queue = _rows(env, "SELECT status FROM send_queue WHERE dot_number='DOT1'")
    assert queue and all(q["status"] == "pending" for q in queue)
    sent = _row(env, "SELECT replied_at, ooo_at FROM sent_messages WHERE dot_number='DOT1'")
    assert sent["replied_at"] is None and sent["ooo_at"]
    assert inbound_spies["positive_calls"] == []
    block = _rows(env, "SELECT value FROM blocklist WHERE kind='email'")
    assert [b["value"] for b in block] == ["carrier@example.test"]


def test_auto_negative_beats_positive_and_suppresses(env, inbound_spies):
    """Negative words win over positive words in the same fresh text
    (auto_positive is gated on `not auto_negative`), and the sender is
    suppressed — which flips the lead to do_not_contact when the registry
    email matches the sender."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    text = "Not interested, unsubscribe me. Also tell me more about how much does it cost?"
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "negative-auto", rep
    assert inbound_spies["positive_calls"] == []
    block = _rows(env, "SELECT * FROM blocklist WHERE kind='email'")
    assert len(block) == 1 and block[0]["value"] == "carrier@example.test"
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "do_not_contact"


def test_auto_positive_skips_llm_and_triggers_hot_path(env, inbound_spies, monkeypatch):
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    llm_calls = []
    monkeypatch.setattr(ses, "llm_classify_reply",
                        lambda c, s, t: llm_calls.append(t) or "negative")
    text = "Yes, I am interested — send me the details and the terms please."
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "positive-auto", rep
    assert llm_calls == [], "regex-positive must not fall through to the LLM"
    assert inbound_spies["positive_calls"] == [("DOT1", "carrier@example.test")]


def test_auto_neutral_long_text_falls_back_to_llm(env, inbound_spies, monkeypatch):
    """No regex signal + >= 8 fresh words => LLM decides; the stored label is
    '<llm>-llm' and the hot-lead path keys off the 'positive' prefix."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    seen = []

    def fake_llm(conn, subject, text):
        seen.append(text)
        return "positive"

    monkeypatch.setattr(ses, "llm_classify_reply", fake_llm)
    text = "Thanks for getting back to me about the opportunity this week"
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "positive-llm", rep
    assert len(seen) == 1
    assert inbound_spies["positive_calls"] == [("DOT1", "carrier@example.test")]


def test_auto_neutral_short_text_never_calls_llm(env, inbound_spies, monkeypatch):
    """< 8 fresh words and no regex signal => classification stays '' and the
    LLM is not consulted at all."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    llm_calls = []
    monkeypatch.setattr(ses, "llm_classify_reply",
                        lambda c, s, t: llm_calls.append(t) or "positive")
    assert _record(env, "Sounds like a plan then") is True
    rep = _latest_reply(env)
    assert rep["classification"] == "", rep
    assert llm_calls == []
    assert inbound_spies["positive_calls"] == []


def test_auto_llm_other_label_is_discarded(env, inbound_spies, monkeypatch):
    """The LLM fallback guards 'other': a (mocked) 'other' verdict leaves the
    classification empty rather than storing a non-canonical label."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    monkeypatch.setattr(ses, "llm_classify_reply", lambda c, s, t: "other")
    text = "Thanks for getting back to me about the opportunity this week"
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "", rep


def test_auto_quoted_tail_cannot_flip_classification(env, inbound_spies):
    """Only the human-typed head counts: a quoted unsubscribe/OOO tail after
    the quote marker cannot turn a positive reply negative or OOO."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    text = ("Yes, I am interested, send me the details please\n"
            "On Tue, someone wrote:\n"
            "> unsubscribe, stop emailing, I am out of office")
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "positive-auto", rep
    assert _rows(env, "SELECT * FROM blocklist") == []


def test_auto_subject_signals_negative_and_ooo_but_not_positive(env, inbound_spies, monkeypatch):
    """Asymmetry pin: subject participates in the negative and OOO checks but
    NOT in the positive check (fresh text only)."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    neutral = "Thanks for getting back to me about the opportunity this week"
    assert _record(env, neutral, subject="Unsubscribe request", mid="<subj-neg@x.test>") is True
    assert _latest_reply(env)["classification"] == "negative-auto"
    assert inbound_spies["positive_calls"] == []

    _seed_fmcsa_lead(env, dot="DOT2", email="two@example.test")
    _seed_thread(env, dot="DOT2", email="two@example.test", recipient="two@example.test")
    llm_seen = []
    monkeypatch.setattr(ses, "llm_classify_reply",
                        lambda c, s, t: llm_seen.append(t) or "wrong_person")
    assert _record(env, neutral, subject="Interested — tell me more",
                   mid="<subj-pos@x.test>", sender="two@example.test") is True
    rep2 = _latest_reply(env, dot="DOT2")
    assert rep2["classification"] == "wrong_person-llm", rep2
    assert len(llm_seen) == 1

    _seed_fmcsa_lead(env, dot="DOT3", email="three@example.test")
    _seed_thread(env, dot="DOT3", email="three@example.test", recipient="three@example.test")
    assert _record(env, neutral, subject="Out of office",
                   mid="<subj-ooo@x.test>", sender="three@example.test") is True
    assert _latest_reply(env, dot="DOT3")["classification"] == "out_of_office"


def test_auto_negative_with_failed_auth_is_held_not_suppressed(env, inbound_spies):
    """SPF+DKIM both failing holds a negative-looking reply for review: the
    'negative-auto' label is still stored, but auto-suppression is skipped."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    # inverted n5-06: auth verdicts are read from the REAL header param only — the old
    # body-scanning behavior this test pinned was itself the forgery vector. the demoted
    # label is now honest: negative-review (not negative-auto).
    text = "Not interested, unsubscribe me, stop emailing me please"
    assert _record(env, text, auth_header="mx.example; spf=fail dkim=fail") is True
    rep = _latest_reply(env)
    assert rep["classification"] == "negative-review", rep
    assert "REVIEW" in (rep.get("auth_results") or ""), rep
    assert _rows(env, "SELECT * FROM blocklist") == [], "auth-failed negatives must not auto-suppress"
    events = _rows(env, "SELECT event_type FROM outreach_events WHERE dot_number='DOT1'")
    assert any(e["event_type"] == "negative_reply_review" for e in events)
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "replied"  # mark_reply ran; suppression did not override


def test_auto_negative_with_one_passing_auth_still_suppresses(env, inbound_spies):
    """Control for the hold: spf=fail but dkim=pass is NOT an auth failure,
    so the negative auto-suppression proceeds."""
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    text = ("Authentication-Results: mx.example; spf=fail dkim=pass\n\n"
            "Not interested, unsubscribe me, stop emailing me please")
    assert _record(env, text) is True
    rep = _latest_reply(env)
    assert rep["classification"] == "negative-auto", rep
    assert "REVIEW" not in (rep.get("auth_results") or "")
    assert len(_rows(env, "SELECT * FROM blocklist WHERE kind='email'")) == 1


def test_record_inbound_unknown_sender_records_nothing(env, inbound_spies):
    _seed_fmcsa_lead(env, email="carrier@example.test")
    _seed_thread(env)
    assert _record(env, "Yes interested, tell me more please",
                   sender="stranger@elsewhere.test") is False
    assert _rows(env, "SELECT * FROM replies") == []


# --------------------------------------------------------------------------
# B. llm_classify_reply parsing (monkeypatched llm_generate)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("positive", "positive"),
    ("Positive.", "positive"),
    ("POSITIVE because they asked for rates", "positive"),
    ("...positive", "positive"),  # strip(". ") eats leading punctuation too
    ("not_interested,", "not_interested"),
    ("negative!", "negative"),
    ("ooo - automated absence", "ooo"),
    ("wrong_person\n", "wrong_person"),
    ("interested", ""),
    ("positiveauto", ""),  # \b fails between 'e' and 'a'
    ("semantics: positive", ""),  # anchored at start
    ("", ""),
    ("   ", ""),
])
def test_llm_classify_output_parsing(monkeypatch, raw, expected):
    _fake_llm_generate(monkeypatch, raw)
    assert ses.llm_classify_reply(None, "subj", "a long enough reply body") == expected


def test_llm_classify_short_snippet_never_calls_model(monkeypatch):
    calls = _fake_llm_generate(monkeypatch, "positive")
    assert ses.llm_classify_reply(None, "s", "") == ""
    assert ses.llm_classify_reply(None, "s", "  \n\t ") == ""
    assert ses.llm_classify_reply(None, "s", "ab") == ""
    assert calls == []
    # exactly 3 collapsed chars reaches the model, at temperature 0 / 16 tokens
    assert ses.llm_classify_reply(None, "s", "abc") == "positive"
    assert len(calls) == 1
    assert calls[0]["temperature"] == 0 and calls[0]["num_predict"] == 16


def test_llm_classify_prompt_collapses_and_truncates(monkeypatch):
    calls = _fake_llm_generate(monkeypatch, "positive")
    body = "word1\n\n  word2\t" + ("x" * 3000)
    ses.llm_classify_reply(None, "s", body)
    prompt = calls[0]["prompt"]
    assert "word1 word2" in prompt
    # snippet is text[:1500] whitespace-collapsed: the tail past ~1500 is absent
    assert prompt.count("x") < 1600


# --------------------------------------------------------------------------
# C. strip_quoted_reply / regex classifier edges (pure)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected_head", [
    ("mine\n> quoted unsubscribe", "mine"),
    ("mine\nOn Mon Jan 1 someone wrote:\n> old", "mine"),
    ("mine\n----Original Message----\nold", "mine"),  # exactly 4 dashes cuts
    ("mine\nFrom: someone@example.com\nold", "mine"),
    ("mine\nSent from my iPhone\nold", "mine"),
    ("mine\nCAUTION: external sender banner\nold", "mine"),
    ("mine\nUnsubscribe: https://example.test/u/1\nstill mine", "mine\nstill mine"),
    ("", ""),
    ("only human text", "only human text"),
])
def test_strip_quoted_reply_cuts(text, expected_head):
    assert ses.strip_quoted_reply(text) == expected_head
    assert ses.strip_quoted_reply(text or "") == expected_head


def test_strip_quoted_reply_separator_variants_that_do_not_cut():
    """Pin today's regex limits honestly: a 5-dash Original Message banner
    and an underscore rule with text in it do NOT match the cut patterns, so
    their tails survive as 'human' text."""
    assert ses.strip_quoted_reply("mine\n-----Original Message-----\nold") == \
        "mine\n-----Original Message-----\nold"
    assert ses.strip_quoted_reply("mine\n_____wtf_____\nold") == "mine\n_____wtf_____\nold"


def test_negative_regex_bare_stop_only_when_standalone():
    assert ses.NEGATIVE_REPLY_RE.search("STOP")
    assert ses.NEGATIVE_REPLY_RE.search("stop.")
    assert ses.NEGATIVE_REPLY_RE.search("please remove me from this list")
    # bare 'stop' mid-sentence is deliberately not a negative signal
    assert not ses.NEGATIVE_REPLY_RE.search("swing by our yard sometime")
    assert not ses.NEGATIVE_REPLY_RE.search("we never stop taking loads")


def test_ooo_and_positive_regex_edges():
    assert ses.OOO_REPLY_RE.search("Currently out of the office")
    assert ses.OOO_REPLY_RE.search("en vacances cette semaine")
    assert not ses.OOO_REPLY_RE.search("back in the office and ready to work")
    assert ses.POSITIVE_REPLY_RE.search("how much is the split?")
    assert ses.POSITIVE_REPLY_RE.search("Count me in")
    # raw regex DOES match 'interested' inside 'not interested' — the pipeline
    # precedence gate (auto_positive = not auto_negative and ...) is what
    # prevents a false positive, not this pattern.
    assert ses.POSITIVE_REPLY_RE.search("not interested at all")


# --------------------------------------------------------------------------
# D. Manual classification transitions (classify_reply / resolve / reopen)
# --------------------------------------------------------------------------

def _mock_req():
    import types
    return types.SimpleNamespace(cookies={}, headers={}, query_params={}, client=None)


def _classify(env, reply_id, classification):
    return ses.classify_reply(object(), {"reply_id": reply_id, "classification": classification})


@pytest.fixture()
def classify_env(env, monkeypatch):
    """LLM off by default (bg draft must not touch a real model). Seeds the actor as
    a workspace-1 owner — reply mutations are tenant-enforced since the hardening, so
    the fixture authenticates realistically rather than bypassing the boundary."""
    _fake_llm_generate(monkeypatch, "")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "op@example.test")
    conn = env["db"]()
    import app.workspaces as _ws
    _ws.ensure_workspace_schema(conn)  # workspace tables + sender_accounts.workspace_id
    cols = [r[1] for r in conn.execute("PRAGMA table_info(workspaces)").fetchall()]
    if cols:
        conn.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(1, 'Primary', 'primary', '2026-01-01')")
    mcols = [r[1] for r in conn.execute("PRAGMA table_info(workspace_memberships)").fetchall()]
    if mcols:
        conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'op@example.test', 'owner', '2026-01-01')")
        conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'second@example.test', 'owner', '2026-01-01')")
    # seeded replies arrive at the stan@test.example mailbox — the sender account must
    # exist and belong to workspace 1 or attribution fails closed (by design)
    sacols = [r[1] for r in conn.execute("PRAGMA table_info(sender_accounts)").fetchall()]
    if sacols and "workspace_id" in sacols:
        conn.execute(
            "INSERT OR IGNORE INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) "
            "VALUES(1,'primary','stan@test.example','Stan',100,1,'2026-01-01',0,1)"
        )
    conn.commit()
    conn.close()
    return env


def test_classify_rejects_noncanonical_labels_without_side_effects(classify_env, captured_threads):
    env = classify_env
    _seed_fmcsa_lead(env)
    seq = _seed_sequence(env, "base")
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env, classification="positive-llm", drafted="keep this draft")
    for bad in ("", "ooo", "out_of_office", "positive-llm", "interested", "unsubscribe"):
        with pytest.raises(HTTPException) as ei:
            _classify(env, rid, bad)
        assert ei.value.status_code == 400, bad
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["classification"] == "positive-llm"
    assert rep["drafted_reply"] == "keep this draft"
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "follow_up"
    assert captured_threads == []


def test_classify_unknown_reply_404(classify_env):
    _seed_fmcsa_lead(classify_env)
    with pytest.raises(HTTPException) as ei:
        _classify(classify_env, 999999, "positive")
    assert ei.value.status_code == 404


def test_classify_positive_without_branch(classify_env, captured_threads):
    env = classify_env
    _seed_fmcsa_lead(env, company="Acme Haul LLC")
    seq = _seed_sequence(env, "base")  # no branches
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env, classification="", drafted="stale draft for old intent")

    out = _classify(env, rid, "POSITIVE")  # case/whitespace-normalised
    assert out == {"ok": True, "classification": "positive",
                   "enrolled_sequence_id": None, "enrolled_sequence_name": ""}
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["classification"] == "positive"
    assert rep["drafted_reply"] is None, "flip must invalidate the prior draft"
    assert rep["resolved_at"] is None
    lead = _row(env, "SELECT sequence_id, status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "positive" and lead["sequence_id"] == seq
    queue = _rows(env, "SELECT status FROM send_queue WHERE dot_number='DOT1'")
    assert all(q["status"] == "pending" for q in queue), "positive must not cancel the queue"
    tasks = _rows(env, "SELECT note FROM tasks WHERE dot_number='DOT1'")
    assert len(tasks) == 1 and "CALL hot lead" in tasks[0]["note"]
    assert len(captured_threads) == 1, "positive classify spawns the background draft"
    events = _rows(env, "SELECT event_type FROM outreach_events WHERE dot_number='DOT1'")
    assert any(e["event_type"] == "reply_classified_positive" for e in events)


def test_classify_positive_with_branch_enrolls(classify_env, captured_threads):
    env = classify_env
    _seed_fmcsa_lead(env)
    pos = _seed_sequence(env, "pos-branch")
    base = _seed_sequence(env, "base", positive_id=pos)
    _seed_thread(env, sequence_id=base)
    rid = _seed_reply(env)
    out = _classify(env, rid, "positive")
    assert out["enrolled_sequence_id"] == pos
    assert out["enrolled_sequence_name"] == "pos-branch"
    lead = _row(env, "SELECT sequence_id, status, current_step FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["sequence_id"] == pos and lead["status"] == "positive"
    assert lead["current_step"] == 0


def test_classify_negative_without_branch_suppresses_and_cancels(classify_env, captured_threads):
    env = classify_env
    # registry email differs from the reply sender, so suppress_email's
    # lead-flip loop finds no match and the classify outcome stays visible
    _seed_fmcsa_lead(env, email="registry@example.test")
    seq = _seed_sequence(env, "base")
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env)
    out = _classify(env, rid, "negative")
    assert out["enrolled_sequence_id"] is None
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["resolved_at"] is None, "negative does NOT auto-resolve (asymmetric pin)"
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "not_interested"
    queue = _rows(env, "SELECT status, error FROM send_queue WHERE dot_number='DOT1'")
    assert queue[0]["status"] == "cancelled" and queue[0]["error"] == "negative reply"
    block = _rows(env, "SELECT value, reason FROM blocklist WHERE kind='email'")
    assert len(block) == 1 and block[0]["value"] == "carrier@example.test"
    assert captured_threads == [], "only positive spawns a background draft"


def test_classify_negative_with_branch_enrolls_follow_up_but_still_suppresses(classify_env):
    env = classify_env
    _seed_fmcsa_lead(env, email="registry@example.test")
    neg = _seed_sequence(env, "neg-branch")
    base = _seed_sequence(env, "base", negative_id=neg)
    _seed_thread(env, sequence_id=base)
    rid = _seed_reply(env)
    out = _classify(env, rid, "negative")
    assert out["enrolled_sequence_id"] == neg
    lead = _row(env, "SELECT sequence_id, status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["sequence_id"] == neg and lead["status"] == "follow_up"
    queue = _rows(env, "SELECT status FROM send_queue WHERE dot_number='DOT1'")
    assert queue[0]["status"] == "pending", "branch enrollment does not cancel pending steps"
    assert len(_rows(env, "SELECT * FROM blocklist WHERE kind='email'")) == 1


def test_classify_negative_suppression_flips_lead_when_registry_matches(classify_env):
    """Ordering pin: classify sets status first, then suppress_email runs and
    (when the sender is the registry contact) rewrites it to do_not_contact."""
    env = classify_env
    _seed_fmcsa_lead(env, email="carrier@example.test")
    seq = _seed_sequence(env, "base")
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env, sender="carrier@example.test")
    _classify(env, rid, "negative")
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "do_not_contact"


def test_classify_not_interested_autoresolves_without_suppressing(classify_env, captured_threads):
    env = classify_env
    _seed_fmcsa_lead(env, email="registry@example.test")
    seq = _seed_sequence(env, "base")
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env)
    out = _classify(env, rid, "not_interested")
    assert out["enrolled_sequence_id"] is None
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["resolved_at"] and rep["resolved_by"] == "op@example.test"
    assert rep["resolution_type"] == "not_interested"
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "not_interested"
    queue = _rows(env, "SELECT status, error FROM send_queue WHERE dot_number='DOT1'")
    assert queue[0]["status"] == "cancelled" and queue[0]["error"] == "not interested"
    assert _rows(env, "SELECT * FROM blocklist") == [], "not_interested must NOT suppress"
    assert captured_threads == []


def test_classify_wrong_person_autoresolves_and_suppresses(classify_env):
    env = classify_env
    _seed_fmcsa_lead(env, email="registry@example.test")
    seq = _seed_sequence(env, "base")
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env)
    _classify(env, rid, "wrong_person")
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["resolution_type"] == "wrong_person" and rep["resolved_by"] == "op@example.test"
    lead = _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")
    assert lead["status"] == "wrong_person"
    queue = _rows(env, "SELECT status, error FROM send_queue WHERE dot_number='DOT1'")
    assert queue[0]["status"] == "cancelled" and queue[0]["error"] == "wrong person"
    assert len(_rows(env, "SELECT * FROM blocklist WHERE kind='email'")) == 1


def test_classify_flips_clear_draft_and_preserve_first_resolution(classify_env, captured_threads):
    """Transition chain: not_interested (resolves) -> wrong_person -> positive.
    Draft is cleared on every flip; the FIRST resolution timestamp/type win
    forever after, even when the lead flips back to positive."""
    env = classify_env
    _seed_fmcsa_lead(env, email="registry@example.test")
    seq = _seed_sequence(env, "base")
    _seed_thread(env, sequence_id=seq)
    rid = _seed_reply(env, drafted="draft-v1")

    _classify(env, rid, "not_interested")
    rep1 = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep1["drafted_reply"] is None and rep1["resolution_type"] == "not_interested"
    first_resolved_at = rep1["resolved_at"]
    assert first_resolved_at

    conn = env["db"]()
    conn.execute("UPDATE replies SET drafted_reply='draft-v2' WHERE id=?", (rid,))
    conn.commit(); conn.close()
    _classify(env, rid, "wrong_person")
    rep2 = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep2["drafted_reply"] is None
    assert rep2["resolved_at"] == first_resolved_at
    assert rep2["resolution_type"] == "not_interested", "first resolution type wins"
    assert _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")["status"] == "wrong_person"

    _classify(env, rid, "positive")
    rep3 = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep3["resolved_at"] == first_resolved_at, "positive never reopens a resolved thread"
    assert rep3["resolution_type"] == "not_interested"
    assert rep3["classification"] == "positive"
    assert _row(env, "SELECT status FROM outreach_leads WHERE dot_number='DOT1'")["status"] == "positive"
    tasks = _rows(env, "SELECT * FROM tasks WHERE dot_number='DOT1'")
    assert len(tasks) == 1


def test_classify_without_outreach_lead_still_updates_reply(classify_env, captured_threads):
    env = classify_env
    _seed_fmcsa_lead(env)
    rid = _seed_reply(env, dot="DOT_NOLEAD")
    out = _classify(env, rid, "not_interested")
    assert out["ok"] is True and out["enrolled_sequence_id"] is None
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["classification"] == "not_interested" and rep["resolved_at"]
    assert _row(env, "SELECT * FROM outreach_leads WHERE dot_number='DOT_NOLEAD'") is None


def test_positive_classify_background_draft_runs_once_after_commit(classify_env, captured_threads, monkeypatch):
    """The bg-draft thread target, run deterministically post-commit, fills
    the cleared draft exactly once; a second run is a no-op (already drafted)."""
    env = classify_env
    _seed_fmcsa_lead(env, company="Acme Haul LLC", state="TX")
    _seed_thread(env)
    rid = _seed_reply(env, drafted="stale")
    calls = _fake_llm_generate(monkeypatch, LONG_DRAFT)

    _classify(env, rid, "positive")
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] is None
    assert len(captured_threads) == 1

    captured_threads[0].run_now()
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] == LONG_DRAFT
    assert "Acme Haul LLC" in calls[-1]["prompt"]
    n_calls = len(calls)

    captured_threads[0].run_now()
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] == LONG_DRAFT
    assert len(calls) == n_calls, "second bg run must early-return on existing draft"


def _patch_actor(monkeypatch, email):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: email)


def test_resolve_first_wins_and_validates(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    rid = _seed_reply(env)
    _patch_actor(monkeypatch, "Op@Example.test")

    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(rid, object(), {"resolution": "bogus"})
    assert ei.value.status_code == 400
    assert _row(env, "SELECT resolved_at FROM replies WHERE id=?", (rid,))["resolved_at"] is None

    out = ses.resolve_reply(rid, object(), {"resolution": "dnc", "note": "  called already  "})
    assert out["resolved_by"] == "op@example.test"  # actor lower-cased
    assert out["resolution_type"] == "dnc" and out["resolution_note"] == "called already"
    first_ts = out["resolved_at"]
    assert first_ts

    _patch_actor(monkeypatch, "second@example.test")
    out2 = ses.resolve_reply(rid, object(), {"resolution": "resolved", "note": "changed mind"})
    assert out2["resolved_at"] == first_ts
    assert out2["resolved_by"] == "op@example.test"
    assert out2["resolution_type"] == "dnc" and out2["resolution_note"] == "called already"


def test_resolve_requires_auth_and_known_reply(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    rid = _seed_reply(env)
    _patch_actor(monkeypatch, "")
    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(rid, object(), {"resolution": "resolved"})
    assert ei.value.status_code == 401
    _patch_actor(monkeypatch, "op@example.test")
    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(999999, object(), {"resolution": "resolved"})
    assert ei.value.status_code == 404
    with pytest.raises(HTTPException) as ei:
        ses.reopen_reply(999999, object())
    assert ei.value.status_code == 404


def test_reopen_clears_then_resolve_starts_fresh(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    rid = _seed_reply(env)
    _patch_actor(monkeypatch, "op@example.test")
    ses.resolve_reply(rid, object(), {"resolution": "no_action", "note": "wait"})
    out = ses.reopen_reply(rid, object())
    assert out == {"ok": True, "id": rid, "resolved_at": None}
    rep = _row(env, "SELECT * FROM replies WHERE id=?", (rid,))
    assert rep["resolved_at"] is None and rep["resolved_by"] == ""
    assert rep["resolution_type"] == "" and rep["resolution_note"] == ""
    # reopen is idempotent
    assert ses.reopen_reply(rid, object())["ok"] is True
    out2 = ses.resolve_reply(rid, object(), {"resolution": "resolved"})
    assert out2["resolution_type"] == "resolved" and out2["resolved_at"]


# --------------------------------------------------------------------------
# E. Draft generation invariants
# --------------------------------------------------------------------------

def test_llm_draft_short_input_never_calls_model(monkeypatch):
    calls = _fake_llm_generate(monkeypatch, LONG_DRAFT)
    assert ses.llm_draft_reply(None, "") == ""
    assert ses.llm_draft_reply(None, "ab") == ""
    assert ses.llm_draft_reply(None, "  x  ") == ""  # collapses to 1 char
    assert calls == []


def test_llm_draft_output_length_gate(monkeypatch):
    _fake_llm_generate(monkeypatch, "x" * 40)
    assert ses.llm_draft_reply(None, "a real reply body here") == ""
    _fake_llm_generate(monkeypatch, "y" * 41)
    assert ses.llm_draft_reply(None, "a real reply body here") == "y" * 41


def test_llm_draft_strips_emoji_and_truncates(monkeypatch):
    noisy = ("Stan here, thanks for the reply and the questions about rates. " * 4) + "🚀✨☀️"
    _fake_llm_generate(monkeypatch, noisy)
    out = ses.llm_draft_reply(None, "a real reply body here")
    assert out and "🚀" not in out and "✨" not in out and "☀" not in out
    assert out.startswith("Stan here")

    _fake_llm_generate(monkeypatch, "z" * 5000)
    out = ses.llm_draft_reply(None, "a real reply body here")
    assert len(out) == 4000


def test_llm_draft_prompt_defaults_temperature_and_truncation(monkeypatch):
    calls = _fake_llm_generate(monkeypatch, LONG_DRAFT)
    ses.llm_draft_reply(None, "hello   there\nfriend", temperature=0.7)
    prompt = calls[-1]["prompt"]
    assert "the carrier" in prompt and "their state" in prompt
    assert "hello there friend" in prompt
    assert calls[-1]["temperature"] == 0.7 and calls[-1]["num_predict"] == 300

    calls.clear()
    ses.llm_draft_reply(None, "a" * 2500, company_name="Beta LLC", state="WA")
    prompt = calls[-1]["prompt"]
    assert "Beta LLC" in prompt and "WA" in prompt
    assert ("a" * 2000) in prompt and ("a" * 2001) not in prompt


def test_draft_endpoint_404_and_503_preserves_prior_draft(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    _seed_thread(env)
    rid = _seed_reply(env, drafted="previous good draft stays here ok")
    _fake_llm_generate(monkeypatch, "short")
    with pytest.raises(HTTPException) as ei:
        ses.draft_reply_ai(rid, _mock_req(), {})
    assert ei.value.status_code == 503
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] == "previous good draft stays here ok"
    with pytest.raises(HTTPException) as ei:
        ses.draft_reply_ai(999999, _mock_req(), {})
    assert ei.value.status_code == 404


def test_draft_endpoint_stores_and_injects_open_count(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    _seed_thread(env)
    conn = env["db"]()
    for i, opened in enumerate((1, 1, 0)):
        conn.execute(
            "UPDATE sent_messages SET opened_at=? WHERE id=(SELECT min(id) FROM sent_messages)" if i == 0 else
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,opened_at) VALUES('DOT1','carrier@example.test','s','b','sent','2026-01-01',?)",
            ("2026-01-01T11:00:00Z",) if i == 0 else (("2026-01-01T11:00:00Z" if opened else None),),
        )
    conn.commit(); conn.close()
    rid = _seed_reply(env, body="Can you send over the terms and rates please?")
    calls = _fake_llm_generate(monkeypatch, LONG_DRAFT)
    out = ses.draft_reply_ai(rid, _mock_req(), {})
    assert out == {"ok": True, "draft": LONG_DRAFT}
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] == LONG_DRAFT
    assert "They opened our emails 2 time(s)." in calls[-1]["prompt"]
    assert calls[-1]["temperature"] == 0.3


def test_draft_endpoint_regenerate_uses_hotter_temperature(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    _seed_thread(env)
    rid = _seed_reply(env, drafted="old draft", body="Can you send over the terms please?")
    calls = _fake_llm_generate(monkeypatch, LONG_DRAFT)
    out = ses.draft_reply_ai(rid, _mock_req(), {"regenerate": True})
    assert out["draft"] == LONG_DRAFT
    assert calls[-1]["temperature"] == 0.85
    assert "noticeably different variation" in calls[-1]["prompt"]
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] == LONG_DRAFT  # overwritten, not appended


def test_draft_endpoint_recreates_missing_column(classify_env, monkeypatch):
    env = classify_env
    _seed_fmcsa_lead(env)
    _seed_thread(env)
    rid = _seed_reply(env, body="Can you send over the terms please?")
    conn = env["db"]()
    conn.execute("ALTER TABLE replies DROP COLUMN drafted_reply")
    conn.commit(); conn.close()
    _fake_llm_generate(monkeypatch, LONG_DRAFT)
    out = ses.draft_reply_ai(rid, _mock_req(), {})
    assert out["draft"] == LONG_DRAFT
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] == LONG_DRAFT


def test_pregenerate_eligibility_exact_match_exclusions(env, monkeypatch):
    """Eligibility is an exact-match SQL NOT IN ('negative','negative-auto',
    'not_interested'): suffixed variants like 'negative-llm' are — today —
    still eligible. Already-drafted rows are always skipped."""
    _seed_fmcsa_lead(env)
    cases = [
        ("", None, True),
        ("positive", None, True),
        ("positive-llm", None, True),
        ("wrong_person", None, True),
        ("negative-llm", None, True),   # exact-match exclusion list: pin actual behaviour
        ("negative", None, False),
        ("negative-auto", None, False),
        ("not_interested", None, False),
        ("positive", "already drafted text here", False),
    ]
    ids = {}
    for i, (cls, drafted, _eligible) in enumerate(cases):
        sender = f"case{i}@example.test"
        rid = _seed_reply(env, dot=f"DOT{i}", sender=sender, classification=cls, drafted=drafted)
        ids[rid] = _eligible
    _fake_llm_generate(monkeypatch, LONG_DRAFT)
    conn = env["db"]()
    try:
        made = ses.pregenerate_reply_drafts(conn, batch=50)
    finally:
        conn.close()
    expected = {rid for rid, eligible in ids.items() if eligible}
    assert made == len(expected)
    for rid, eligible in ids.items():
        rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
        if eligible:
            assert rep["drafted_reply"] == LONG_DRAFT, rid
        else:
            assert rep["drafted_reply"] in (None, "", "already drafted text here"), rid


def test_pregenerate_batch_takes_newest_first(env, monkeypatch):
    _seed_fmcsa_lead(env)
    rids = [_seed_reply(env, dot=f"DOT{i}", sender=f"b{i}@example.test") for i in range(5)]
    _fake_llm_generate(monkeypatch, LONG_DRAFT)
    conn = env["db"]()
    try:
        made = ses.pregenerate_reply_drafts(conn, batch=2)
    finally:
        conn.close()
    assert made == 2
    drafted_ids = {r["id"] for r in _rows(env, "SELECT id FROM replies WHERE coalesce(drafted_reply,'') != ''")}
    assert drafted_ids == set(rids[-2:]), "ORDER BY id DESC LIMIT batch"


def test_pregenerate_empty_llm_and_missing_column(env, monkeypatch):
    _seed_fmcsa_lead(env)
    rid = _seed_reply(env)
    _fake_llm_generate(monkeypatch, "")
    conn = env["db"]()
    try:
        assert ses.pregenerate_reply_drafts(conn, batch=5) == 0
    finally:
        conn.close()
    rep = _row(env, "SELECT drafted_reply FROM replies WHERE id=?", (rid,))
    assert rep["drafted_reply"] in (None, "")

    conn = env["db"]()
    conn.execute("ALTER TABLE replies DROP COLUMN drafted_reply")
    conn.commit()
    try:
        assert ses.pregenerate_reply_drafts(conn, batch=5) == 0
    finally:
        conn.close()


# --------------------------------------------------------------------------
# F. Thread assignment stability
# --------------------------------------------------------------------------

@pytest.fixture()
def mem_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, dot_number TEXT, step_order INTEGER, "
              "status TEXT, rfc_message_id TEXT, recipient TEXT, created_at TEXT, "
              "template_id INTEGER, sequence_id INTEGER, replied_at TEXT, ooo_at TEXT)")
    c.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, assigned_campaign TEXT, "
              "notes TEXT, paused_until TEXT, next_follow_up TEXT, created_at TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, dot_number TEXT, recipient TEXT, status TEXT, "
              "scheduled_at TEXT, step_order INTEGER, error TEXT DEFAULT '', updated_at TEXT)")
    c.execute("CREATE TABLE outreach_events(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT, "
              "channel TEXT, template_id INTEGER, sequence_id INTEGER, notes TEXT, created_at TEXT)")
    yield c
    c.close()


def _mem_sent(conn, sid, dot, step, status, rfc, recipient="lead@example.test"):
    conn.execute(
        "INSERT INTO sent_messages(id,dot_number,step_order,status,rfc_message_id,created_at,template_id,sequence_id,recipient) "
        "VALUES(?,?,?,?,?,'2026-01-01T09:00:00Z',1,1,?)",
        (sid, dot, step, status, rfc, recipient),
    )


def test_thread_headers_step1_has_no_threading_headers(mem_conn):
    _mem_sent(mem_conn, 1, "D1", 1, "sent", "<step1@x.test>")
    for step in (0, 1, None):
        headers, rfc = ses.thread_headers_for(mem_conn, "D1", 99, step, "sender@truck.example")
        assert headers == {"Message-ID": rfc}
        assert rfc.startswith("<") and rfc.endswith("@truck.example>")


def test_thread_headers_later_steps_reference_priors_only(mem_conn):
    _mem_sent(mem_conn, 1, "D1", 1, "sent", "<step1@x.test>")
    _mem_sent(mem_conn, 2, "D1", 2, "sent", "<step2@x.test>")
    _mem_sent(mem_conn, 3, "D1", 2, "sent", "")                    # empty id: excluded
    _mem_sent(mem_conn, 4, "D1", 2, "queued", "<draft@x.test>")    # not sent: excluded
    _mem_sent(mem_conn, 5, "D1", 3, "sent", "<step3@x.test>")      # same step: excluded for step 3
    _mem_sent(mem_conn, 6, "D2", 1, "sent", "<other-dot@x.test>")  # other dot: excluded

    headers, _ = ses.thread_headers_for(mem_conn, "D1", 1, 3, "sender@truck.example")
    assert headers["In-Reply-To"] == "<step1@x.test>", "In-Reply-To is the FIRST prior, not latest"
    assert headers["References"] == "<step1@x.test> <step2@x.test>"

    # audit-corrected contract: sequence_id DOES scope the lookup — a different sequence must
    # never anchor the thread (cross-sequence threading corrupts reply attribution). rows with
    # NULL sequence_id are legacy-era sends and still thread; stamped foreign sequences don't.
    headers2, _ = ses.thread_headers_for(mem_conn, "D1", 12345, 3, "sender@truck.example")
    assert "In-Reply-To" not in headers2
    assert "References" not in headers2


def test_thread_headers_message_id_unique_and_domain_fallback(mem_conn):
    _, rfc1 = ses.thread_headers_for(mem_conn, "D1", 1, 1, "sender@truck.example")
    _, rfc2 = ses.thread_headers_for(mem_conn, "D1", 1, 1, "sender@truck.example")
    assert rfc1 != rfc2
    _, rfc3 = ses.thread_headers_for(mem_conn, "D1", 1, 1, "no-at-sign")
    assert rfc3.endswith("@localhost>")


class _FakeMsg:
    def __init__(self, headers):
        self._h = headers

    def get(self, k, default=None):
        return self._h.get(k, default)


def test_match_thread_dot_precedence_and_caps(mem_conn):
    _mem_sent(mem_conn, 1, "DOTA", 1, "sent", "<a@x.test>")
    _mem_sent(mem_conn, 2, "DOTB", 1, "sent", "<b@x.test>")
    _mem_sent(mem_conn, 3, "DOTQ", 1, "queued", "<queued@x.test>")

    # In-Reply-To is searched before References
    msg = _FakeMsg({"In-Reply-To": "<a@x.test>", "References": "<b@x.test>"})
    assert ses.match_thread_dot(mem_conn, msg) == "DOTA"
    # unknown In-Reply-To falls through to References
    msg = _FakeMsg({"In-Reply-To": "<nope@x.test>", "References": "<b@x.test>"})
    assert ses.match_thread_dot(mem_conn, msg) == "DOTB"
    # non-sent messages never match
    assert ses.match_thread_dot(mem_conn, _FakeMsg({"In-Reply-To": "<queued@x.test>"})) == ""
    # bare ids without angle brackets are not extracted
    assert ses.match_thread_dot(mem_conn, _FakeMsg({"In-Reply-To": "a@x.test"})) == ""
    # missing headers (None) are tolerated
    assert ses.match_thread_dot(mem_conn, _FakeMsg({})) == ""


def test_match_thread_dot_searches_at_most_six_ids(mem_conn):
    _mem_sent(mem_conn, 1, "DOT6", 1, "sent", "<target@x.test>")
    fillers = " ".join(f"<filler{i}@x.test>" for i in range(5))
    msg = _FakeMsg({"References": f"{fillers} <target@x.test>"})  # target is 6th
    assert ses.match_thread_dot(mem_conn, msg) == "DOT6"
    fillers6 = " ".join(f"<filler{i}@x.test>" for i in range(6))
    msg = _FakeMsg({"References": f"{fillers6} <target@x.test>"})  # target is 7th
    assert ses.match_thread_dot(mem_conn, msg) == "", "only the first 6 bracketed ids are searched"


def test_mark_reply_by_dot_first_reply_timestamp_is_stable(mem_conn):
    _mem_sent(mem_conn, 1, "D1", 1, "sent", "<s1@x.test>")
    mem_conn.execute("INSERT INTO outreach_leads VALUES('D1','follow_up','main','','','','2026-01-01','2026-01-01')")
    mem_conn.execute("INSERT INTO send_queue VALUES(1,'D1','lead@example.test','pending','2026-01-02',2,'','2026-01-01')")

    assert ses.mark_reply_by_dot(mem_conn, "D1", "alias@elsewhere.test", False) == "D1"
    first = mem_conn.execute("SELECT replied_at FROM sent_messages WHERE id=1").fetchone()["replied_at"]
    assert first
    assert ses.mark_reply_by_dot(mem_conn, "D1", "alias@elsewhere.test", False) == "D1"
    again = mem_conn.execute("SELECT replied_at FROM sent_messages WHERE id=1").fetchone()["replied_at"]
    assert again == first, "repeated replies must not move replied_at (SLA truth)"
    lead = mem_conn.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    assert lead["status"] == "replied"
    queue = mem_conn.execute("SELECT status, error FROM send_queue WHERE dot_number='D1'").fetchone()
    assert queue["status"] == "cancelled"
    # unknown dot: no match, no lead invented
    assert ses.mark_reply_by_dot(mem_conn, "D404", "x@y.test", False) == ""
    assert mem_conn.execute("SELECT count(*) c FROM outreach_leads WHERE dot_number='D404'").fetchone()["c"] == 0


def test_mark_reply_by_dot_ooo_preserves_status_and_timestamp(mem_conn):
    _mem_sent(mem_conn, 1, "D1", 1, "sent", "<s1@x.test>")
    mem_conn.execute("INSERT INTO outreach_leads VALUES('D1','follow_up','main','','','','2026-01-01','2026-01-01')")
    mem_conn.execute("INSERT INTO send_queue VALUES(1,'D1','lead@example.test','pending','2026-01-02',2,'','2026-01-01')")

    assert ses.mark_reply_by_dot(mem_conn, "D1", "lead@example.test", True, "out of office") == "D1"
    first = mem_conn.execute("SELECT ooo_at, replied_at FROM sent_messages WHERE id=1").fetchone()
    assert first["ooo_at"] and first["replied_at"] is None
    ses.mark_reply_by_dot(mem_conn, "D1", "lead@example.test", True, "out of office")
    again = mem_conn.execute("SELECT ooo_at FROM sent_messages WHERE id=1").fetchone()
    assert again["ooo_at"] == first["ooo_at"]
    lead = mem_conn.execute("SELECT status, paused_until FROM outreach_leads WHERE dot_number='D1'").fetchone()
    # by-dot OOO (unlike mark_reply_ooo) does not stamp paused_until on the lead
    assert lead["status"] == "follow_up" and lead["paused_until"] in (None, "")
    queue = mem_conn.execute("SELECT status FROM send_queue WHERE dot_number='D1'").fetchone()
    assert queue["status"] == "pending", "OOO must shift steps, not cancel them"


def test_mark_reply_matches_latest_sent_case_insensitively(mem_conn):
    _mem_sent(mem_conn, 1, "D1", 1, "sent", "<s1@x.test>", recipient="Lead@Example.Test")
    _mem_sent(mem_conn, 2, "D1", 2, "sent", "<s2@x.test>", recipient="lead@example.test")
    assert ses.mark_reply(mem_conn, "LEAD@EXAMPLE.TEST") == "D1"
    rows = mem_conn.execute("SELECT id, replied_at FROM sent_messages ORDER BY id").fetchall()
    assert rows[0]["replied_at"] is None
    assert rows[1]["replied_at"], "only the latest sent message is stamped replied"
    assert ses.mark_reply(mem_conn, "nobody@elsewhere.test") == ""


def test_normalize_plus_address_edges():
    assert ses.normalize_plus_address("User+tag+more@Example.COM") == "user@example.com"
    assert ses.normalize_plus_address("no-at-sign") == "no-at-sign"
    assert ses.normalize_plus_address("  Spaced@Example.test ") == "spaced@example.test"
    assert ses.normalize_plus_address("+tag@x.test") == "@x.test"
    assert ses.normalize_plus_address("") == ""


@pytest.fixture()
def assign_conn():
    c = sqlite3.connect(":memory:")
    yield c
    c.close()


def test_assign_thread_case_and_whitespace_stability(assign_conn):
    from app.assignments import assign_thread, assignments_map

    assign_thread(assign_conn, 1, "  Fleet@X.com ", "Recruiter@Y.com", "Owner@Z.com")
    assign_thread(assign_conn, 1, "fleet@x.com", "RECRUITER@y.com", "owner@z.com")
    m = assignments_map(assign_conn, 1)
    assert list(m) == ["fleet@x.com"], "same thread, one row, lower-cased key"
    assert m["fleet@x.com"]["assignee_email"] == "recruiter@y.com"
    assert m["fleet@x.com"]["assigned_by"] == "owner@z.com"


def test_assign_thread_reassign_after_done_reopens(assign_conn):
    from app.assignments import assign_thread, assignments_map, set_thread_status

    assign_thread(assign_conn, 1, "a@x.com", "b@y.com", "o@z.com")
    set_thread_status(assign_conn, 1, "a@x.com", "done")
    assign_thread(assign_conn, 1, "a@x.com", "c@y.com", "o@z.com")
    row = assignments_map(assign_conn, 1)["a@x.com"]
    assert row["status"] == "open", "upsert always resets status to open"
    assert row["assignee_email"] == "c@y.com"


def test_assign_thread_status_ops_on_missing_thread_are_noops(assign_conn):
    from app.assignments import assignments_map, set_thread_status, unassign_thread

    set_thread_status(assign_conn, 1, "ghost@x.com", "snoozed")  # UPDATE hits 0 rows
    unassign_thread(assign_conn, 1, "ghost@x.com")
    assert assignments_map(assign_conn, 1) == {}
    with pytest.raises(ValueError):
        set_thread_status(assign_conn, 1, "ghost@x.com", "bogus")


def test_assign_my_assignments_excludes_done_includes_snoozed(assign_conn):
    from app.assignments import assign_thread, my_assignments, set_thread_status

    assign_thread(assign_conn, 1, "a@x.com", "b@y.com", "o@z.com")
    assign_thread(assign_conn, 1, "c@x.com", "b@y.com", "o@z.com")
    set_thread_status(assign_conn, 1, "a@x.com", "snoozed")
    set_thread_status(assign_conn, 1, "c@x.com", "done")
    mine = my_assignments(assign_conn, 1, "  B@Y.COM ")
    assert [r["thread_key"] for r in mine] == ["a@x.com"]
    assert my_assignments(assign_conn, 2, "b@y.com") == [], "workspace isolation"


# --------------------------------------------------------------------------
# G. SLA badge computation edges
# --------------------------------------------------------------------------

def test_sla_state_sub_minute_truncation():
    from app.sla import sla_state

    # 59 seconds elapsed floors to 0 minutes; remaining floors 239m01s to 239
    r = sla_state("2026-01-01T12:00:00Z", "2026-01-01T12:00:59Z", "2026-01-01T13:00:00Z")
    assert r["state"] == "met" and r["minutes_elapsed"] == 0 and r["minutes_remaining"] == 239
    # reply exactly at inbound
    r = sla_state("2026-01-01T12:00:00Z", "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z")
    assert r["state"] == "met" and r["minutes_elapsed"] == 0
    # due + 59s: breached by datetime comparison, yet floored elapsed reads 240
    r = sla_state("2026-01-01T12:00:00Z", "2026-01-01T16:00:59Z", "2026-01-01T17:00:00Z")
    assert r["state"] == "breached" and r["minutes_elapsed"] == 240 and r["minutes_remaining"] == 0


def test_sla_state_now_before_inbound_clamps_elapsed_only():
    from app.sla import sla_state

    r = sla_state("2026-01-01T12:00:00Z", None, "2026-01-01T11:00:00Z")
    assert r["state"] == "pending"
    assert r["minutes_elapsed"] == 0, "negative elapsed is clamped to 0"
    assert r["minutes_remaining"] == 300, "remaining is NOT clamped to the target (window grew)"


def test_sla_state_business_hours_flag_is_reserved_noop():
    from app.sla import sla_state

    plain = sla_state("2026-01-01T12:00:00Z", None, "2026-01-01T13:00:00Z", business_hours_only=False)
    flagged = sla_state("2026-01-01T12:00:00Z", None, "2026-01-01T13:00:00Z", business_hours_only=True)
    assert plain == flagged


def test_sla_state_missing_inbound_ignores_reply_and_bad_inputs_raise():
    from app.sla import sla_state

    r = sla_state(None, "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z")
    assert r == {"state": "pending", "due_at": None, "minutes_elapsed": 0, "minutes_remaining": 0}
    with pytest.raises(ValueError):
        sla_state("not-a-date", None, "2026-01-01T13:00:00Z")
    with pytest.raises(TypeError):
        sla_state(12345, None, "2026-01-01T13:00:00Z")


def test_sla_state_custom_target_and_fractional_seconds():
    from app.sla import sla_state

    r = sla_state("2026-01-01T12:00:00.500Z", "2026-01-01T12:01:00.400Z",
                  "2026-01-01T13:00:00Z", target_minutes=1)
    assert r["state"] == "met" and r["minutes_elapsed"] == 0  # 59.9s floors to 0
    r = sla_state("2026-01-01T12:00:00Z", "2026-01-01T12:01:01Z",
                  "2026-01-01T13:00:00Z", target_minutes=1)
    assert r["state"] == "breached" and r["minutes_elapsed"] == 1


@pytest.fixture()
def sla_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, sender TEXT, account_email TEXT, created_at TEXT)")
    c.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, recipient TEXT, status TEXT, created_at TEXT, sender_account_id INTEGER)")
    c.execute("CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, workspace_id INTEGER)")
    c.execute("INSERT INTO sender_accounts VALUES(1,'ws1@example.test',1)")
    c.execute("INSERT INTO sender_accounts VALUES(2,'ws2@example.test',2)")
    yield c
    c.close()


T0 = "2026-12-20T10:00:00Z"
NOW_FAR = "2026-12-21T10:00:00Z"


def test_thread_sla_map_case_and_duplicate_sender_normalisation(sla_conn):
    sla_conn.execute("INSERT INTO replies VALUES(1,'D1','Lead@CO.test','ws1@example.test',?)", (T0,))
    sla_conn.execute("INSERT INTO sent_messages VALUES(1,'LEAD@co.test','sent','2026-12-20T11:00:00Z',1)")
    m = ses.thread_sla_map(sla_conn, "1", [" lead@co.test ", "LEAD@CO.TEST", "lead@co.test"], now=NOW_FAR)
    assert list(m) == ["lead@co.test"]
    assert m["lead@co.test"]["state"] == "met"


def test_thread_sla_map_ignores_non_sent_and_legacy_null_account_outbound(sla_conn):
    sla_conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.test',?)", (T0,))
    sla_conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','queued','2026-12-20T11:00:00Z',1)")
    sla_conn.execute("INSERT INTO sent_messages VALUES(2,'lead@co.test','sent','2026-12-20T11:00:00Z',NULL)")
    m = ses.thread_sla_map(sla_conn, "1", ["lead@co.test"], now=NOW_FAR)
    assert m["lead@co.test"]["state"] == "breached", \
        "queued rows and NULL-account legacy sends (JOIN-excluded) never satisfy the SLA"


def test_thread_sla_map_first_qualifying_outbound_wins(sla_conn):
    sla_conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.test',?)", (T0,))
    sla_conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent','2026-12-20T11:00:00Z',1)")
    sla_conn.execute("INSERT INTO sent_messages VALUES(2,'lead@co.test','sent','2026-12-20T20:00:00Z',1)")
    m = ses.thread_sla_map(sla_conn, "1", ["lead@co.test"], now=NOW_FAR)
    assert m["lead@co.test"]["state"] == "met", "earliest response counts, not the latest send"
    assert m["lead@co.test"]["minutes_elapsed"] == 60


def test_thread_sla_map_outbound_exactly_at_inbound_counts(sla_conn):
    sla_conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.test',?)", (T0,))
    sla_conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,1)", (T0,))
    m = ses.thread_sla_map(sla_conn, "1", ["lead@co.test"], now=NOW_FAR)
    assert m["lead@co.test"]["state"] == "met" and m["lead@co.test"]["minutes_elapsed"] == 0


def test_thread_sla_map_invalid_inbound_timestamp_drops_sender(sla_conn):
    sla_conn.execute("INSERT INTO replies VALUES(1,'D1','bad@co.test','ws1@example.test','not-a-date')")
    sla_conn.execute("INSERT INTO replies VALUES(2,'D2','good@co.test','ws1@example.test',?)", (T0,))
    m = ses.thread_sla_map(sla_conn, "1", ["bad@co.test", "good@co.test"], now=NOW_FAR)
    assert "bad@co.test" not in m, "unparseable timestamps are skipped, not crashed on"
    assert m["good@co.test"]["state"] == "breached"


def test_thread_sla_map_aggregate_and_garbage_workspace_scopes(sla_conn):
    sla_conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws2@example.test',?)", (T0,))
    sla_conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent','2026-12-20T11:00:00Z',2)")
    for ws in ("", "all"):
        m = ses.thread_sla_map(sla_conn, ws, ["lead@co.test"], now=NOW_FAR)
        assert m["lead@co.test"]["state"] == "met", f"aggregate scope {ws!r} sees both tenants"
    assert ses.thread_sla_map(sla_conn, "garbage", ["lead@co.test"], now=NOW_FAR) == {}
    assert ses.thread_sla_map(sla_conn, "99", ["lead@co.test"], now=NOW_FAR) == {}


def test_canonical_class_sql_collapses_provenance_suffixes():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE replies(classification TEXT)")
    cases = {
        "positive": "positive", "positive-auto": "positive", "positive-llm": "positive",
        "positively thrilled": "positive",
        "not_interested": "not_interested", "not_interested-llm": "not_interested",
        "negative": "not_interested", "negative-llm": "not_interested",
        "ooo": "ooo", "ooo-auto": "ooo",
        "out_of_office": "out_of_office",  # does NOT match 'ooo%' — verbatim pin
        "unsubscribe": "unsubscribe", "unsubscribe-auto": "unsubscribe",
        "interested": "interested",        # verbatim: NOT canonicalised to positive
        "question": "question",
        "": "unknown",
    }
    for raw, expected in cases.items():
        c.execute("DELETE FROM replies")
        c.execute("INSERT INTO replies VALUES(?)", (raw,))
        got = c.execute(f"SELECT {ses.canonical_class_sql()} FROM replies").fetchone()[0]
        assert got == expected, f"{raw!r} -> {got!r}, want {expected!r}"
    c.execute("INSERT INTO replies VALUES(NULL)")
    got = c.execute(f"SELECT {ses.canonical_class_sql()} FROM replies").fetchone()[0]
    assert got == "unknown"
    c.close()


def test_list_replies_attaches_sla_and_skips_unparseable(env):
    _seed_fmcsa_lead(env)
    conn = env["db"]()
    import app.workspaces as _ws
    _ws.ensure_workspace_schema(conn)  # adds sender_accounts.workspace_id
    conn.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) "
        "VALUES(1,'ws1','ws1@example.test','WS1',100,1,'2026-01-01',0,1)"
    )
    now = ses.now_iso()
    conn.execute(
        "INSERT INTO replies(dot_number,sender,subject,snippet,account_email,classification,body,created_at) "
        "VALUES('DOT1','fresh@example.test','Re: x','hi','ws1@example.test','','hi',?)", (now,),
    )
    conn.execute(
        "INSERT INTO replies(dot_number,sender,subject,snippet,account_email,classification,body,created_at) "
        "VALUES('DOT1','broken@example.test','Re: y','hi','ws1@example.test','','hi','not-a-date')",
    )
    conn.commit(); conn.close()

    out = ses.list_replies(limit=50, workspace="1")
    by_sender = {r["sender"]: r for r in out["rows"]}
    assert by_sender["fresh@example.test"]["sla"]["state"] == "pending"
    assert "sla" not in by_sender["broken@example.test"], \
        "senders whose SLA cannot be computed get no badge key at all"
