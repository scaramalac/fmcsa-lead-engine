from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.calllist_priority import rank_call_list, score_contact


NOW = "2026-01-10T12:00:00Z"


def test_negative_reply_suppresses_everything():
    signals = {
        "opens": 10,
        "last_open_at": "2026-01-10T11:00:00Z",
        "replied_positive": True,
        "replied_negative": True,
        "authority_active": True,
    }
    score, reasons = score_contact(signals, NOW)
    assert score == 0
    assert reasons == ["do not call: negative reply"]


def test_positive_reply_beats_opens_only():
    positive = {
        "opens": 0,
        "replied_positive": True,
        "replied_negative": False,
        "authority_active": False,
    }
    opens_only = {
        "opens": 5,
        "last_open_at": "2026-01-10T11:00:00Z",
        "replied_positive": False,
        "replied_negative": False,
        "authority_active": True,
    }
    pos_score, _ = score_contact(positive, NOW)
    open_score, _ = score_contact(opens_only, NOW)
    assert pos_score > open_score
    assert pos_score == 100
    # opens_only: 10 + 4*5 = 30, +20 recent, +5 authority = 55
    assert open_score == 55


def test_recency_boundary_exactly_48h_counts():
    signals = {
        "opens": 1,
        "last_open_at": "2026-01-08T12:00:00Z",  # exactly 48h before
        "replied_positive": False,
        "replied_negative": False,
    }
    score, reasons = score_contact(signals, NOW)
    assert score == 30  # 10 + 20
    assert "recent open <=48h (+20)" in reasons


def test_recency_just_over_48h_no_boost():
    signals = {
        "opens": 1,
        "last_open_at": "2026-01-08T11:59:59Z",  # 48h + 1s before
        "replied_positive": False,
        "replied_negative": False,
    }
    score, reasons = score_contact(signals, NOW)
    assert score == 10
    assert "recent open <=48h (+20)" not in reasons


def test_diminishing_returns_ordering():
    one_open = {"opens": 1, "last_open_at": "2026-01-01T00:00:00Z"}
    two_opens = {"opens": 2, "last_open_at": "2026-01-01T00:00:00Z"}
    three_opens = {"opens": 3, "last_open_at": "2026-01-01T00:00:00Z"}
    s1, _ = score_contact(one_open, NOW)
    s2, _ = score_contact(two_opens, NOW)
    s3, _ = score_contact(three_opens, NOW)
    assert s1 == 10
    assert s2 == 15
    assert s3 == 20
    assert s2 - s1 == 5
    assert s3 - s2 == 5


def test_authority_active_boost():
    base = {"opens": 0, "authority_active": False}
    boosted = {"opens": 0, "authority_active": True}
    b_score, _ = score_contact(base, NOW)
    a_score, reasons = score_contact(boosted, NOW)
    assert b_score == 0
    assert a_score == 5
    assert "authority active (+5)" in reasons


def test_timezone_mixing_for_recency():
    # last_open_at is 12:00 Chicago on 2026-01-08 == 18:00 UTC on 2026-01-08
    # now is 2026-01-10 18:00:00 UTC => exactly 48h, should count
    signals = {
        "opens": 1,
        "last_open_at": datetime(2026, 1, 8, 12, 0, 0, tzinfo=ZoneInfo("America/Chicago")),
    }
    score, reasons = score_contact(signals, "2026-01-10T18:00:00Z")
    assert score == 30
    assert "recent open <=48h (+20)" in reasons


def test_naive_now_and_last_open_treated_as_utc():
    signals = {
        "opens": 1,
        "last_open_at": datetime(2026, 1, 10, 10, 0, 0),  # naive
    }
    score, _ = score_contact(signals, datetime(2026, 1, 10, 12, 0, 0))  # naive now
    assert score == 30


def test_rank_call_list_sorts_and_excludes_zero():
    contacts = [
        {"dot": "200", "opens": 1, "last_open_at": "2026-01-10T11:00:00Z"},
        {"dot": "100", "opens": 1, "last_open_at": "2026-01-10T11:00:00Z"},
        {"dot": "300", "replied_negative": True, "opens": 5},
        {"dot": "400", "replied_positive": True},
        {"dot": "500", "opens": 0},  # zero score excluded
    ]
    ranked = rank_call_list(contacts, NOW)
    # 400 has 100, 100 and 200 tie at 30 -> dot ascending breaks tie
    assert [r[0] for r in ranked] == ["400", "100", "200"]
    assert ranked[0][1] == 100
    assert ranked[1][1] == 30
    assert ranked[2][1] == 30
    assert "300" not in [r[0] for r in ranked]
    assert "500" not in [r[0] for r in ranked]


def test_rank_call_list_empty():
    assert rank_call_list([], NOW) == []
    assert rank_call_list(None, NOW) == []


def test_rank_call_list_deterministic_tie_break_by_dot():
    contacts = [
        {"dot": "B", "opens": 1, "last_open_at": "2026-01-01T00:00:00Z"},
        {"dot": "A", "opens": 1, "last_open_at": "2026-01-01T00:00:00Z"},
        {"dot": "C", "opens": 1, "last_open_at": "2026-01-01T00:00:00Z"},
    ]
    r1 = rank_call_list(contacts, NOW)
    r2 = rank_call_list(list(reversed(contacts)), NOW)
    assert r1 == r2
    assert [r[0] for r in r1] == ["A", "B", "C"]
