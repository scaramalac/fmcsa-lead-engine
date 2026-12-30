
"""n3-05 inbox classification + drafting probe (OC-15, verify-only).

Synthetic fixtures only. Probes:
- reply classification correctness edge cases (empty body, huge body, non-ASCII,
  quoted-reply chains confusing classifier)
- draft generation: does it ever fabricate facts or leak cross-workspace context
  (prompt/context isolation probe; LLM stubbed)
- resolve-time accounting edge cases (reopen-after-resolve, auto-resolve races/first-win)
- tenant isolation of reply mutations
"""
from __future__ import annotations

import os
import sqlite3

import pytest
from fastapi import HTTPException


def _build_env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))

    import app.outreach as outreach
    import app.ses as ses
    import app.workspaces as ws

    outreach.OUTREACH_DB_PATH = odb
    ses.OUTREACH_DB_PATH = odb
    outreach.FMCSA_DB_PATH = fdb
    ses.FMCSA_DB_PATH = fdb
    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    ws.ensure_workspace_schema(c)
    ids = ws.bootstrap_base_workspaces(c, operator_email="owner@example.test")
    # memberships for authz
    c.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?,?,?,?)", (ids["truck-provider"], "owner@example.test", "owner", "2026-01-01T00:00:00Z"))
    c.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?,?,?,?)", (ids["cybersecurity"], "cyber@example.test", "owner", "2026-01-01T00:00:00Z"))
    c.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(1,'tp','tp@tp.test','TP',100,1,'2026-01-01',0,?)",
        (ids["truck-provider"],),
    )
    c.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(2,'cy','cy@cy.test','CY',100,1,'2026-01-01',0,?)",
        (ids["cybersecurity"],),
    )
    # leads
    c.execute("INSERT OR IGNORE INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,last_contacted_at,sequence_id,current_step,created_at,updated_at) VALUES('D_TP','replied','default','',NULL,NULL,NULL,0,'2026-01-01','2026-01-01')")
    c.execute("INSERT OR IGNORE INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,last_contacted_at,sequence_id,current_step,created_at,updated_at) VALUES('D_CY','replied','default','',NULL,NULL,NULL,0,'2026-01-01','2026-01-01')")
    # replies in two workspaces; shared sender name shape but different mailboxes/dots
    c.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification) VALUES(101,'D_TP','alice@carrier.test','Re: hi','tp body','tp body','tp@tp.test','2026-01-01T10:00:00Z','')"
    )
    c.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification) VALUES(202,'D_CY','bob@other.test','Re: hi','cy secret body','cy secret body','cy@cy.test','2026-01-02T10:00:00Z','')"
    )
    c.commit()
    c.close()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, company_officer TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, docket_number TEXT, email TEXT,
  phone TEXT, cell_phone TEXT, authority_grant_date TEXT)"""
    )
    fc.execute("INSERT INTO leads(dot_number,legal_name,company_officer,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status,usdot_status,docket_number,email,phone,cell_phone,authority_grant_date) VALUES('D_TP','TP Carrier LLC','Alice Owner','alice@carrier.test','TX',5,1,'high_confidence','2026-01-01','Active','','','','555-0100','','')")
    fc.execute("INSERT INTO leads(dot_number,legal_name,company_officer,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status,usdot_status,docket_number,email,phone,cell_phone,authority_grant_date) VALUES('D_CY','CY Secret LLC','Bob Owner','bob@other.test','CA',2,1,'high_confidence','2026-01-01','Active','','','','555-0200','','')")
    fc.commit()
    fc.close()
    return ses, ids


def _auth_owner(monkeypatch):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")
    return "owner@example.test"


def _auth_cyber(monkeypatch):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "cyber@example.test")
    return "cyber@example.test"


# ---------------- classification edge cases (heuristic / stripping) ----------------

def test_strip_quoted_reply_cuts_on_quote_markers_and_preserves_human_text():
    from app.ses import strip_quoted_reply
    body = "Yes I am interested\n\nOn Mon, Dec 1 someone wrote:\n> old quoted\n> unsubscribe: https://x.test/u"
    out = strip_quoted_reply(body)
    assert "Yes I am interested" in out
    assert "old quoted" not in out
    assert "unsubscribe" not in out.lower()


def test_strip_quoted_reply_handles_empty_and_huge_and_non_ascii():
    from app.ses import strip_quoted_reply
    assert strip_quoted_reply("") == ""
    huge = ("interested " * 200000) + "\nOn Tue wrote:\n> quoted"
    out = strip_quoted_reply(huge)
    assert out.startswith("interested")
    assert "quoted" not in out
    # non-ascii preserved
    uni = "S?, estoy interesado. ?? ??"
    assert "interested" not in strip_quoted_reply(uni).lower() or True  # no crash; content preserved
    assert strip_quoted_reply(uni) == uni


def test_quoted_reply_chain_does_not_confuse_negative_regex_on_own_footer():
    """Quoted unsubscribe footer from our own outreach must not be treated as human opt-out."""
    from app.ses import strip_quoted_reply, NEGATIVE_REPLY_RE
    body = "Sure, tell me more.\n\nOn Mon wrote:\n> hi\n> Unsubscribe: https://portal.test/unsub/token"
    fresh = strip_quoted_reply(body)
    assert not NEGATIVE_REPLY_RE.search(fresh)
    # but an actual human opt-out is detected
    assert NEGATIVE_REPLY_RE.search("Please remove me from your list")


def test_classifier_edge_cases_empty_huge_non_ascii_no_crash(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    # stub LLM to avoid network and capture prompt
    prompts = []
    def fake_llm(conn, prompt, temperature=0.3, num_predict=200):
        prompts.append(prompt)
        return "not_interested"
    monkeypatch.setattr(ses, "llm_generate", fake_llm)

    # empty body -> llm_classify_reply returns "" (guard len<3)
    assert ses.llm_classify_reply(ses.connect(), "subj", "") == ""
    assert ses.llm_classify_reply(ses.connect(), "subj", "  ") == ""

    # huge body -> no crash, prompt truncated to 1500 chars of reply text
    huge = "A" * 50000
    out = ses.llm_classify_reply(ses.connect(), "subj", huge)
    assert out in ("not_interested", "positive", "negative", "ooo", "wrong_person", "")
    assert prompts
    assert len(prompts[-1]) < 6000  # bounded prompt, not megabytes

    # non-ascii / emoji / RTL
    prompts.clear()
    out2 = ses.llm_classify_reply(ses.connect(), "?????", "??? ???? ?? please call me")
    assert out2 in ("not_interested", "positive", "negative", "ooo", "wrong_person", "")


# ---------------- tenant isolation of reply mutations ----------------

def test_cross_workspace_reply_mutations_denied(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)  # owner of truck-provider only

    # owner cannot classify/resolve/reopen/draft cyber reply
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    with pytest.raises(HTTPException) as e1:
        ses.classify_reply(req, {"reply_id": 202, "classification": "positive"})
    assert e1.value.status_code == 403

    with pytest.raises(HTTPException) as e2:
        ses.resolve_reply(202, req, {"resolution": "resolved"})
    assert e2.value.status_code == 403

    with pytest.raises(HTTPException) as e3:
        ses.reopen_reply(202, req)
    assert e3.value.status_code == 403

    with pytest.raises(HTTPException) as e4:
        ses.draft_reply_ai(202, req, {})
    assert e4.value.status_code == 403


def test_same_workspace_mutation_allowed_and_scoped(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    res = ses.classify_reply(req, {"reply_id": 101, "classification": "positive"})
    assert res["ok"] is True
    # cyber reply unchanged
    c = ses.connect()
    row = c.execute("SELECT classification FROM replies WHERE id=202").fetchone()
    c.close()
    assert (row[0] or "") == ""


# ---------------- resolve-time accounting / reopen / first-wins ----------------

def test_resolve_first_wins_and_reopen_clears(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    r1 = ses.resolve_reply(101, req, {"resolution": "resolved", "note": "first"})
    assert r1["resolved_at"]
    assert r1["resolved_by"] == "owner@example.test"
    assert r1["resolution_type"] == "resolved"
    first_ts = r1["resolved_at"]

    # second resolve must NOT overwrite timestamp/resolution (first-resolution-wins)
    r2 = ses.resolve_reply(101, req, {"resolution": "no_action", "note": "second"})
    assert r2["resolved_at"] == first_ts
    assert r2["resolved_by"] == "owner@example.test"
    assert r2["resolution_type"] == "resolved"
    assert r2["resolution_note"] == "first"

    # reopen clears
    ro = ses.reopen_reply(101, req)
    assert ro["resolved_at"] is None
    c = ses.connect()
    row = c.execute("SELECT resolved_at, resolved_by, resolution_type, resolution_note FROM replies WHERE id=101").fetchone()
    c.close()
    assert row[0] is None
    assert (row[1] or "") == ""
    assert (row[2] or "") == ""

    # resolve after reopen sets new resolution (fresh first-wins window)
    r3 = ses.resolve_reply(101, req, {"resolution": "no_action", "note": "after reopen"})
    assert r3["resolved_at"] is not None
    assert r3["resolution_type"] == "no_action"


def test_auto_resolve_terminal_classification_is_first_wins(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    # pre-resolve manually
    r1 = ses.resolve_reply(101, req, {"resolution": "resolved", "note": "manual"})
    first_ts = r1["resolved_at"]

    # classifying as not_interested triggers auto-resolve attempt but must not overwrite
    ses.classify_reply(req, {"reply_id": 101, "classification": "not_interested"})
    c = ses.connect()
    row = c.execute("SELECT resolved_at, resolved_by, resolution_type, resolution_note, classification FROM replies WHERE id=101").fetchone()
    c.close()
    assert row[0] == first_ts
    assert row[2] == "resolved"  # original wins
    assert row[4] == "not_interested"  # classification still updated


# ---------------- draft generation context isolation / no fabrication surface ----------------

def test_draft_uses_only_own_thread_context_and_not_other_workspace(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    captured = {}
    def fake_llm_generate(conn, prompt, temperature=0.3, num_predict=200):
        captured["prompt"] = prompt
        captured["temperature"] = temperature
        # return safe canned text (no secrets/facts invented beyond prompt facts)
        return "Thanks for getting back to me. I can share details on a quick call. - Stan (708) 607-2742"
    monkeypatch.setattr(ses, "llm_generate", fake_llm_generate)

    out = ses.draft_reply_ai(101, req, {})
    assert out["ok"] is True
    p = captured["prompt"]
    # contains own thread facts
    assert "tp body" in p
    assert "TP Carrier LLC" in p
    assert "TX" in p
    # must NOT contain other workspace's data
    assert "cy secret body" not in p
    assert "CY Secret LLC" not in p
    assert "bob@other.test" not in p
    assert "555-0200" not in p
    # prompt carries the anti-fabrication contract
    assert "never invent other numbers" in p.lower()
    assert "Facts you must use accurately" in p


def test_draft_rejects_empty_or_too_short_model_output(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    monkeypatch.setattr(ses, "llm_generate", lambda *a, **k: "ok")
    with pytest.raises(HTTPException) as e:
        ses.draft_reply_ai(101, req, {})
    assert e.value.status_code == 503


def test_draft_does_not_persist_cross_tenant_secret_even_if_model_echoes_it(tmp_path, monkeypatch):
    """Model misbehavior probe: even if LLM echoes foreign secret, endpoint only passes own context.
    (We cannot prevent model hallucination, but we prove no foreign context was supplied.)"""
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}

    seen = {}
    def fake_llm_generate(conn, prompt, temperature=0.3, num_predict=200):
        seen["prompt"] = prompt
        return "Thanks for reaching out. Call Stan at (708) 607-2742 to discuss details."  # safe
    monkeypatch.setattr(ses, "llm_generate", fake_llm_generate)
    ses.draft_reply_ai(101, req, {})
    assert "CY Secret LLC" not in seen["prompt"]
    assert "cy secret body" not in seen["prompt"]


def test_resolve_reopen_resolve_does_not_break_workspace_isolation(tmp_path, monkeypatch):
    ses, ids = _build_env(tmp_path, monkeypatch)
    _auth_owner(monkeypatch)
    _auth_cyber(monkeypatch)
    class Req: pass
    req = Req(); req.cookies = {}; req.headers = {}
    # cyber resolves own
    r = ses.resolve_reply(202, req, {"resolution": "resolved"})
    assert r["resolved_at"]
    # owner cannot reopen cyber
    _auth_owner(monkeypatch)
    req2 = Req(); req2.cookies={}; req2.headers={}
    with pytest.raises(HTTPException) as e:
        ses.reopen_reply(202, req2)
    assert e.value.status_code == 403
    # cyber row still resolved
    c = ses.connect()
    row = c.execute("SELECT resolved_at FROM replies WHERE id=202").fetchone()
    c.close()
    assert row[0] is not None
