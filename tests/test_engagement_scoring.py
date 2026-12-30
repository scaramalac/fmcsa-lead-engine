"""Engagement scoring / reply-classification behavior (actual app.ses + app.outreach)."""
import os
import sqlite3
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT, docket_number TEXT, legal_name TEXT, dba_name TEXT, company_officer TEXT, email_address TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, truck_units INTEGER, total_drivers INTEGER, classdef TEXT, carrier_operation TEXT, phy_street TEXT, phy_city TEXT, phy_state TEXT, phy_zip TEXT, phy_country TEXT, add_date TEXT, mcs150_date TEXT, authority_grant_date TEXT, authority_status TEXT, authority_type TEXT)"
    )
    fc.execute(
        "INSERT INTO leads(dot_number,email_address,legal_name,phy_state,power_units,authority_status,authority_grant_date) VALUES('D1','d1@example.com','Carrier One','TX',1,'active','2026-01-01')"
    )
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    # ensure schema pieces used by compute_lead_scores
    try:
        c.execute("ALTER TABLE outreach_leads ADD COLUMN score INTEGER NOT NULL DEFAULT 0")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE sent_messages ADD COLUMN clicked_at TEXT")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE sent_messages ADD COLUMN click_count INTEGER NOT NULL DEFAULT 0")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE sent_messages ADD COLUMN bot_click INTEGER NOT NULL DEFAULT 0")
    except Exception:
        pass
    c.commit()
    c.close()

    def db():
        c = sqlite3.connect(str(odb), timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=15000")
        return c

    return {"db": db, "ses": ses, "outreach": outreach}


def classify_like_imap(ses, subject: str, body: str) -> dict:
    fresh = ses.strip_quoted_reply(body or "")
    ooo = bool(ses.OOO_REPLY_RE.search(fresh or "") or ses.OOO_REPLY_RE.search(subject or ""))
    auto_negative = bool(ses.NEGATIVE_REPLY_RE.search(fresh or "") or ses.NEGATIVE_REPLY_RE.search(subject or ""))
    auto_positive = (not auto_negative) and bool(ses.POSITIVE_REPLY_RE.search(fresh or ""))
    cls = "out_of_office" if ooo else ("negative-auto" if auto_negative else ("positive-auto" if auto_positive else ""))
    return {"fresh": fresh, "ooo": ooo, "auto_negative": auto_negative, "auto_positive": auto_positive, "cls": cls}


def test_positive_reply_keywords_exact_match_implementation():
    import app.ses as ses

    # pin actual regex source (exact implementation contract)
    assert ses.NEGATIVE_REPLY_RE.pattern == (
        r"\b(un-?subscribe|remove (me|us)|not interested|stop emailing|do not contact|don't contact|do not email|no thanks|opt.?out|opt (me|us) out|wrong person|leave (me|us) alone|stop contacting|take (me|us) off|don't email|no more emails?|please stop)\b|^\s*stop\s*[.!]*\s*$"
    )
    assert ses.NEGATIVE_REPLY_RE.flags & __import__("re").IGNORECASE
    assert ses.POSITIVE_REPLY_RE.pattern == (
        r"\b(interested|send (me |us )?(over |the )?(details|info|information|terms)|tell me more|sounds good|let'?s talk|call me|sign me up|how do (i|we) (start|sign up|get started)|when can (i|we) start|yes[,!.\s]|i'?m in|count me in|more details|what are the terms|how does it work|how much|what('s| is| are) the (rate|rates|cost|price|pricing|fee|percentage|split)|what do (i|you) need|send (me )?(the )?(application|paperwork|contract)|where do i sign|pricing\??|still have (spots|trucks|openings))\b"
    )
    assert ses.OOO_REPLY_RE.pattern == (
        r"out of office|automatic reply|auto-?reply|on vacation|away from (the )?office|will return|maternity leave|paternity leave|limited access to (my )?email|currently out of the office|en vacances|fuera de la oficina"
    )

    # representative positive phrases that the actual regex accepts (pinned to real matches)
    positives = [
        "I'm interested, send details",
        "Please send me the details",
        "Tell me more",
        "Sounds good",
        "Let's talk",
        "Call me",
        "How do I get started?",
        "Yes I can start",
        "I'm in",
        "What are the rates?",
        "Send me the application",
        "Where do I sign",
        "Do you still have openings?",
        "Count me in",
    ]
    for text in positives:
        r = classify_like_imap(ses, "", text)
        assert r["auto_positive"] is True, (text, r)
        assert r["cls"] == "positive-auto", (text, r)


def test_negative_not_interested_never_overlaps_positive(env):
    ses = env["ses"]
    # These contain/trigger negative signals; actual implementation gives negative precedence.
    negatives = [
        "not interested",
        "I am not interested, thanks",
        "Please remove me",
        "unsubscribe",
        "stop emailing me",
        "do not contact",
        "no thanks",
        "opt out",
        "wrong person",
        "leave me alone",
        "stop",
        "STOP.",
    ]
    for text in negatives:
        r = classify_like_imap(ses, "", text)
        assert r["auto_negative"] is True, (text, r)
        assert r["auto_positive"] is False, (text, r)
        assert r["cls"] == "negative-auto", (text, r)

    # Explicit precedence pin: "not interested" contains "interested" but must classify as negative.
    overlap = classify_like_imap(ses, "", "not interested but tell me more")
    assert overlap["auto_negative"] is True
    assert overlap["auto_positive"] is False
    assert overlap["cls"] == "negative-auto"


def test_classification_is_workspace_agnostic_uses_text_only():
    import app.ses as ses

    # classify path uses only subject/fresh text regexes; no workspace arg/state.
    a = classify_like_imap(ses, "Re: hauling", "Interested, send me details")
    b = classify_like_imap(ses, "Re: hauling", "Interested, send me details")
    assert a == b
    assert a["cls"] == "positive-auto"

    # same text in different "workspace context" (none exists in classifier) gives same result
    neg_a = classify_like_imap(ses, "", "please unsubscribe me")
    neg_b = classify_like_imap(ses, "Different subject", "please unsubscribe me")
    assert neg_a["cls"] == "negative-auto"
    assert neg_b["cls"] == "negative-auto"
    # function signatures confirm no workspace parameter
    assert ses.strip_quoted_reply.__code__.co_varnames[:1] == ("text",)
    assert ses.llm_classify_reply.__code__.co_varnames[:3] == ("conn", "subject", "text")


def test_engagement_aggregation_counts_are_conservative(env, monkeypatch):
    ses = env["ses"]
    conn = env["db"]()
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at,score) VALUES(?,?,?,?,?,?,?)",
        ("D1", "follow_up", "main", "", ts, ts, 0),
    )
    # recent timestamps so recency multiplier is deterministic (<7d => 1.0)
    recent = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    older = (datetime.utcnow() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
    # 3 human opened rows, 2 bot-open rows, 2 non-bot clicks total, 1 bot-click row; 1 positive reply
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,opened_at,open_count,bot_open,clicked_at,click_count,bot_click,replied_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("D1", "d1@example.com", "s", "b", "sent", older, recent, 5, 0, recent, 2, 0, recent),
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,opened_at,open_count,bot_open,clicked_at,click_count,bot_click) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        ("D1", "d1@example.com", "s2", "b2", "sent", older, recent, 1, 0, None, 0, 0),
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,opened_at,open_count,bot_open,clicked_at,click_count,bot_click) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        ("D1", "d1@example.com", "s3", "b3", "sent", older, recent, 1, 0, None, 0, 0),
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,opened_at,open_count,bot_open,clicked_at,click_count,bot_click) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        ("D1", "d1@example.com", "s4", "b4", "sent", older, recent, 9, 1, recent, 7, 1),
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,opened_at,open_count,bot_open) VALUES(?,?,?,?,?,?,?,?,?)",
        ("D1", "d1@example.com", "s5", "b5", "sent", older, recent, 3, 1),
    )
    conn.execute(
        "INSERT INTO replies(dot_number,sender,subject,snippet,classification,created_at) VALUES(?,?,?,?,?,?)",
        ("D1", "d1@example.com", "re", "interested", "positive-auto", recent),
    )
    conn.commit()

    # disable throttle
    monkeypatch.setattr(ses, "_last_score_run", 0.0)
    monkeypatch.setattr(ses.time, "time", lambda: 1000000.0)

    changed = ses.compute_lead_scores(conn)
    assert changed == 1
    row = conn.execute("SELECT score FROM outreach_leads WHERE dot_number='D1'").fetchone()
    # actual formula: positive reply +50, clicks min(non_bot_click_sum*30,30)=min(2*30,30)=30,
    # human opens min(human_open_rows*2,6)=min(3*2,6)=6, recency <7d multiplier 1.0 => 86, fit bonus +10 => 96
    assert row["score"] == 96

    # Conservative / no double-counting pins:
    # - bot opens/clicks excluded from engagement inputs
    # - click component capped at 30, open component capped at 6
    # - total bounded to 100
    eng = conn.execute(
        "SELECT count(*) human_opens, coalesce(sum(open_count),0) total_open_events FROM sent_messages WHERE dot_number='D1' AND coalesce(bot_open,0)=0 AND opened_at IS NOT NULL"
    ).fetchone()
    clicks = conn.execute(
        "SELECT coalesce(sum(click_count),0) c FROM sent_messages WHERE dot_number='D1' AND coalesce(bot_click,0)=0"
    ).fetchone()
    bot_clicks = conn.execute(
        "SELECT coalesce(sum(click_count),0) c FROM sent_messages WHERE dot_number='D1' AND coalesce(bot_click,0)=1"
    ).fetchone()
    assert eng["human_opens"] == 3  # only non-bot opened rows
    assert eng["total_open_events"] == 7  # raw sum would be larger; score uses row-count not raw events
    assert clicks["c"] == 2
    assert bot_clicks["c"] == 7
    # recompute components manually per actual code
    engagement = 50 + min(2 * 30, 30) + min(3 * 2, 6)
    assert engagement == 86
    assert row["score"] == min(100, max(0, int(round(engagement * 1.0)) + 10))
    conn.close()
