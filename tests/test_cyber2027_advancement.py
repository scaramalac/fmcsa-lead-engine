"""Advancement semantics: the heart of the program. Acceptance-coupled, exactly-once,
never on enqueue/failure/uncertainty, accelerated full-timeline simulation."""
import json
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import cyber2027 as c27


@pytest.fixture(autouse=True)
def _post_warmup_policy_mode(monkeypatch):
    """These modules pin behavior under the standard post-warmup fleet policy
    (15+ band) they were written for. The warmup band itself — 10-14 eligible,
    15+ held-deferred, recheck never size-gated — is pinned explicitly in
    tests/test_cyber2027_warmup_band.py (operator directive Dec 31)."""
    monkeypatch.setattr(c27, "warmup_is_active", lambda conn, on_date=None: False)
from tests.test_cyber2027 import _manifest, _import, _lead, conn as _connfixture  # reuse fixtures

UTC = ZoneInfo("UTC")


@pytest.fixture()
def conn():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER, recipient TEXT, subject TEXT, body TEXT, status TEXT, scheduled_at TEXT,
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT, logical_id TEXT,
        sender_account_id INTEGER, campaign_id INTEGER, enrollment_id INTEGER)""")
    db.execute("""CREATE TABLE send_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, queue_id INTEGER NOT NULL, correlation_id TEXT NOT NULL DEFAULT '',
        attempt_n INTEGER NOT NULL DEFAULT 1, recipient TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL,
        finished_at TEXT, outcome TEXT NOT NULL DEFAULT '', provider_message_id TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '', logical_id TEXT)""")
    db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '', updated_at TEXT)")
    db.execute("INSERT INTO settings(key,value) VALUES('postal_address','123 Test Ave, Dallas TX 75001')")
    db.execute("INSERT INTO settings(key,value) VALUES('public_base_url','https://portal.example.org')")
    db.execute("INSERT INTO settings(key,value) VALUES('cyber2027_content_approvals','{\"c2a_forecast_verified\":true,\"c3_pricing_confirmed\":true,\"c4_targets_confirmed\":true}')")
    c27.ensure_cyber2027_schema(db)
    yield db
    db.close()


def _enqueue(conn, row):
    ts = datetime.now(UTC).isoformat()
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,logical_id,cyber2027_series_id)
           VALUES(?,?,?,?,'pending',?,?,?,?,?)""",
        (row["dot_number"], row["recipient"], row["subject"], row["body"], ts, ts, ts, row["logical_id"], row["series_id"]),
    )
    conn.commit()
    return True


def _lookup(lead):
    return lambda conn, dot: lead


def _enroll_active(conn):
    _import(conn)
    res = c27.enroll_business(conn, 2, _lead(), "SES explicit request documented", "test",
                              "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
    assert res["ok"], res
    return res["business_id"]


def _accept(conn, logical_id, when):
    """Simulate provider acceptance: queue row exists (or create one) + accepted attempt."""
    qrow = conn.execute("SELECT id FROM send_queue WHERE logical_id=?", (logical_id,)).fetchone()
    if qrow is None:
        ts = when.isoformat()
        conn.execute("INSERT INTO send_queue(recipient,subject,body,status,logical_id,created_at,updated_at,scheduled_at) VALUES('x','s','b','sent',?,?,?,?)",
                     (logical_id, ts, ts, ts))
        conn.commit()
        qrow = conn.execute("SELECT id FROM send_queue WHERE logical_id=?", (logical_id,)).fetchone()
    conn.execute(
        "INSERT INTO send_attempts(queue_id, started_at, finished_at, outcome, provider_message_id, logical_id) VALUES(?,?,?,?,?,?)",
        (qrow["id"], when.isoformat(), when.isoformat(), "accepted", f"msg-{logical_id}", logical_id),
    )
    conn.execute("UPDATE send_queue SET status='sent' WHERE id=?", (qrow["id"],))
    conn.commit()


def _series(conn, bid):
    return conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (bid,)).fetchone()


def _run(conn, bid, when, lead=None):
    conn2 = conn
    rows = conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (bid,)).fetchall()
    biz = conn.execute("SELECT * FROM cyber2027_business WHERE id=?", (bid,)).fetchone()
    out = []
    for r in rows:
        out.append(c27.reconcile_series(conn, r, biz, when, enqueue_fn=_enqueue,
                                        eligibility_lookup=_lookup(lead or _lead())))
    return out


def test_enqueued_step_never_advances(conn):
    """The core invariant: enqueue ≠ acceptance. A pending row must produce no advancement."""
    bid = _enroll_active(conn)
    t = _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    lid = c27.logical_id_for(bid, "i", 1)
    qrow = conn.execute("SELECT * FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
    assert qrow is not None and qrow["status"] == "pending"
    s = _series(conn, bid)
    assert json.loads(s["acceptances_json"]) == []  # nothing advanced
    # run again later — still nothing, and no duplicate enqueue
    _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    n = conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid,)).fetchone()["c"]
    assert n == 1


def test_failed_attempt_never_advances(conn):
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    lid = c27.logical_id_for(bid, "i", 1)
    qrow = conn.execute("SELECT id FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
    conn.execute("INSERT INTO send_attempts(queue_id, started_at, finished_at, outcome, error, logical_id) VALUES(?,?,?,?,?,?)",
                 (qrow["id"], "2027-01-05T15:00:00", "2027-01-05T15:00:01", "failed", "bounce", lid))
    conn.commit()
    _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    assert json.loads(_series(conn, bid)["acceptances_json"]) == []


def test_uncertain_attempt_never_advances(conn):
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    lid = c27.logical_id_for(bid, "i", 1)
    qrow = conn.execute("SELECT id FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
    conn.execute("INSERT INTO send_attempts(queue_id, started_at, outcome, logical_id) VALUES(?,?,?,?)",
                 (qrow["id"], "2027-01-05T15:00:00", "", lid))  # unfinished = uncertain
    conn.execute("UPDATE send_queue SET status='uncertain' WHERE id=?", (qrow["id"],))
    conn.commit()
    _run(conn, bid, datetime(2027, 1, 8, 15, tzinfo=UTC))
    assert json.loads(_series(conn, bid)["acceptances_json"]) == []


def test_acceptance_advances_exactly_once(conn):
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    lid = c27.logical_id_for(bid, "i", 1)
    _accept(conn, lid, datetime(2027, 1, 5, 15, 30, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 5, 16, tzinfo=UTC))
    acc = json.loads(_series(conn, bid)["acceptances_json"])
    assert len([a for a in acc if a["kind"] == "intro" and a["n"] == 1]) == 1
    # reconcile again — still exactly one (no double-counting on re-scan)
    _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    acc = json.loads(_series(conn, bid)["acceptances_json"])
    assert len([a for a in acc if a["kind"] == "intro" and a["n"] == 1]) == 1


def test_step2_not_due_before_gap_even_with_acceptance(conn):
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 1), datetime(2027, 1, 5, 16, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 7, 15, tzinfo=UTC))  # day 2 of 5 — too early
    lid2 = c27.logical_id_for(bid, "i", 2)
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid2,)).fetchone()["c"] == 0
    _run(conn, bid, datetime(2027, 1, 10, 15, tzinfo=UTC))  # day 5 — due
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid2,)).fetchone()["c"] == 1


def test_no_catchup_after_pause(conn):
    """Paused/delayed chains never compress: step3 counts 7 days from step2's ACTUAL
    acceptance, whenever that happened — not from the original schedule."""
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 1), datetime(2027, 1, 5, 16, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 10, 15, tzinfo=UTC))
    # step2 accepted LATE (say an outage delayed processing) on jan 20
    _accept(conn, c27.logical_id_for(bid, "i", 2), datetime(2027, 1, 20, 12, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 21, 15, tzinfo=UTC))
    lid3 = c27.logical_id_for(bid, "i", 3)
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid3,)).fetchone()["c"] == 0
    # step3 due jan 27 (7 days after actual acceptance) — not the original jan 17
    _run(conn, bid, datetime(2027, 1, 27, 15, tzinfo=UTC))
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid3,)).fetchone()["c"] == 1


def test_continuation_only_after_all_four_in_order(conn):
    bid = _enroll_active(conn)
    # simulate acceptances for steps 1-3 only
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 1), datetime(2027, 1, 5, 16, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 10, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 2), datetime(2027, 1, 10, 16, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 17, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 3), datetime(2027, 1, 17, 16, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 26, 15, tzinfo=UTC))
    s = _series(conn, bid)
    assert s["phase"] == "intro"  # no continuation without 4th acceptance
    lid4 = c27.logical_id_for(bid, "i", 4)
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid4,)).fetchone()["c"] == 1
    _accept(conn, lid4, datetime(2027, 1, 26, 16, tzinfo=UTC))
    _run(conn, bid, datetime(2027, 1, 27, 15, tzinfo=UTC))
    assert _series(conn, bid)["phase"] == "newsletter"


def test_accelerated_full_timeline_16_messages_no_13th_issue(conn):
    """The acceptance-evidence centerpiece: simulate the entire program for arms A and B
    plus a no-send control, verifying exactly 16 messages, the 14-day transition, and
    that nothing exists after issue 12."""
    bid_a = _enroll_active(conn)
    bid_b = c27.enroll_business(conn, 2, _lead(dot_number="3003", legal_name="Other Carrier Inc",
                                             phy_street="9 Side St", email_address="x@other.example.com"),
                                "SES explicit request documented", "test", "2026-12-27T00:00:00Z",
                                on_date=date(2026, 12, 27))["business_id"]
    # control: enrolled but never accepted — must never progress past step 1 pending
    bid_ctrl = c27.enroll_business(conn, 2, _lead(dot_number="4004", legal_name="Ctrl LLC",
                                                  phy_street="5 Ctrl St", email_address="c@ctrl.example.com"),
                                   "SES explicit request documented", "test", "2026-12-27T00:00:00Z",
                                   on_date=date(2026, 12, 27))["business_id"]

    sim_day = date(2027, 1, 5)
    end = date(2028, 6, 1)
    while sim_day <= end:
        now = datetime(sim_day.year, sim_day.month, sim_day.day, 15, tzinfo=UTC)
        for bid in (bid_a, bid_b, bid_ctrl):
            _run(conn, bid, now)
            # auto-accept anything pending same-day (simulating perfect delivery for A/B only)
            if bid != bid_ctrl:
                for q in conn.execute("SELECT * FROM send_queue WHERE status='pending' AND logical_id LIKE ?",
                                      (f"cyber2027:b{bid}:%",)).fetchall():
                    _accept(conn, q["logical_id"], now)
        sim_day += timedelta(days=1)

    for bid in (bid_a, bid_b):
        acc = json.loads(_series(conn, bid)["acceptances_json"])
        intros = sorted(a["n"] for a in acc if a["kind"] == "intro")
        news = sorted(a["n"] for a in acc if a["kind"] == "newsletter")
        assert intros == [1, 2, 3, 4], f"bid{bid} intros: {intros}"
        assert news == list(range(1, 13)), f"bid{bid} newsletters: {news}"
        assert c27.count_messages(acc) == 16
        assert _series(conn, bid)["phase"] == "done"
        # the 14-day transition: nl1 acceptance date = intro4 + 14
        i4 = next(a for a in acc if a["kind"] == "intro" and a["n"] == 4)
        n1 = next(a for a in acc if a["kind"] == "newsletter" and a["n"] == 1)
        gap = (date.fromisoformat(str(n1["accepted_at"])[:10]) - date.fromisoformat(str(i4["accepted_at"])[:10])).days
        # 14-day base transition + deterministic per-series stagger (operator directive
        # Dec 31: cohorts spread across ~a week, spacing preserved per series)
        expected = 14 + c27.newsletter_stagger_offset(_series(conn, bid)["id"])
        assert gap == expected, f"transition gap {gap} != {expected} (14 + stagger)"
        # nothing pending after completion — no issue 13 anywhere
        pend = conn.execute("SELECT count(*) c FROM send_queue WHERE status='pending' AND logical_id LIKE ?",
                            (f"cyber2027:b{bid}:%",)).fetchone()["c"]
        assert pend == 0
    # control: exactly one row ever enqueued (step 1), zero advancement
    ctrl_acc = json.loads(_series(conn, bid_ctrl)["acceptances_json"])
    assert ctrl_acc == []
    ctrl_rows = conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id LIKE ?",
                             (f"cyber2027:b{bid_ctrl}:%",)).fetchone()["c"]
    assert ctrl_rows == 1


def test_eligibility_loss_mid_series_stops(conn):
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 1), datetime(2027, 1, 5, 16, tzinfo=UTC))
    revoked = _lead(authority_status="revoked")  # authority loss mid-series — the
    # continuing-eligibility invariant. (Fleet SIZE is deliberately NOT one since the
    # Dec 31 warmup directive: the 10-14/15+ band is an intake-time funnel policy —
    # see test_fleet_shrink_mid_series_does_not_stop below.)
    _run(conn, bid, datetime(2027, 1, 10, 15, tzinfo=UTC), lead=revoked)
    assert _series(conn, bid)["phase"] == "stopped"
    lid2 = c27.logical_id_for(bid, "i", 2)
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=? AND status='pending'", (lid2,)).fetchone()["c"] == 0


def test_fleet_shrink_mid_series_does_not_stop(conn):
    """Dec 31 warmup-directive spec pin: the fleet-size band is an intake-time
    policy only. A business enrolled at 55 trucks whose MCS-150 later shows 10
    still completes its series — otherwise every warmup-cohort enrollment would
    be dropped mid-conversation the day warmup ends."""
    bid = _enroll_active(conn)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 1), datetime(2027, 1, 5, 16, tzinfo=UTC))
    shrunk = _lead(truck_units=10, power_units=10)
    _run(conn, bid, datetime(2027, 1, 10, 15, tzinfo=UTC), lead=shrunk)
    assert _series(conn, bid)["phase"] != "stopped"


def test_evergreen_substitution_after_expiry(conn):
    """C1A arm-A intro sends after 2027-01-12 render the evergreen copy instead."""
    bid = _enroll_active(conn)
    biz = conn.execute("SELECT arm FROM cyber2027_business WHERE id=?", (bid,)).fetchone()
    if biz["arm"] != "A":
        pytest.skip("business pinned to arm B — expiry logic is arm-A specific")
    _run(conn, bid, datetime(2027, 1, 20, 15, tzinfo=UTC))  # after expiry
    lid = c27.logical_id_for(bid, "i", 1)
    q = conn.execute("SELECT * FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
    assert q is not None
    assert "evergreen" in q["body"].lower()


def test_corrupted_series_evidence_holds_that_series_without_killing_pass(conn):
    """One malformed acceptances_json must hold ITS series with a reason — the reconcile
    pass continues for every other business."""
    _import(conn)
    lead = _lead(dot_number="7001")
    res = c27.enroll_business(conn, 2, lead, "SES explicit request documented", "test", "2027-01-01T00:00:00Z", on_date=date(2027, 1, 1))
    assert res.get("outcome") == "enrolled", res
    # corrupt the evidence row directly (simulating bit-rot / manual db damage)
    conn.execute("UPDATE cyber2027_series SET acceptances_json='{not json' WHERE business_id=?", (res["business_id"],))
    conn.commit()
    biz = conn.execute("SELECT * FROM cyber2027_business WHERE id=?", (res["business_id"],)).fetchone()
    series = conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (res["business_id"],)).fetchone()
    traces = c27.reconcile_all(conn, datetime(2027, 1, 2, 12, tzinfo=ZoneInfo('UTC')), enqueue_fn=lambda c, r: True,
                               eligibility_lookup=lambda c, d: _lead(dot_number=d))
    assert len(traces) == 1
    assert any("corrupted" in a or "HELD" in a for a in traces[0]["actions"]), traces


def test_anchor_table_exhaustive_29_30_31_never_skips_month():
    """Adversarial: anchors on the 29th/30th/31st across all 12 months of 2027-2028 —
    clamping must never skip a month or land in the wrong one."""
    for month in range(1, 13):
        for day in (29, 30, 31):
            try:
                anchor = date(2027, month, day)
            except ValueError:
                continue
            prev = anchor
            for issue in range(2, 13):
                due = c27.newsletter_due_date(anchor, issue)
                # month advances exactly one per issue
                expected_month = (anchor.month - 1 + (issue - 1)) % 12 + 1
                expected_year = 2027 + (anchor.month - 1 + (issue - 1)) // 12
                assert (due.year, due.month) == (expected_year, expected_month), \
                    f"anchor {anchor} issue {issue}: {(due.year, due.month)} != {(expected_year, expected_month)}"
                assert due > prev or (due.month != prev.month), f"anchor {anchor} issue {issue} did not advance"
                # never lands beyond the month's real length
                import calendar
                assert 1 <= due.day <= calendar.monthrange(due.year, due.month)[1]
                prev = due


def test_reconcile_twice_after_fourth_acceptance_never_double_enqueues_nl1(conn):
    """Continuation atomicity: reconcile twice in a row after the 4th acceptance —
    exactly one NL1 queue row may ever exist."""
    bid = _enroll_active(conn)
    for step, day in [(1, 5), (2, 10), (3, 17), (4, 26)]:
        lid = c27.logical_id_for(bid, "i", step)
        _accept(conn, lid, datetime(2027, 1, day, 15, tzinfo=UTC))
    # run reconcile repeatedly at and after the NL1 due moment (14 days after 4th acceptance)
    nl1_lid = c27.logical_id_for(bid, "n", 1)
    for hour in (0, 1, 2, 5, 30):
        _run(conn, bid, datetime(2027, 2, 9, 15, tzinfo=UTC) + timedelta(hours=hour))
    c = conn.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (nl1_lid,)).fetchone()["c"]
    assert c == 1, f"NL1 enqueued {c} times — continuation not atomic"


def test_out_of_order_acceptance_evidence_halts_series(conn):
    """Evidence corruption: step-4 acceptance timestamped BEFORE step-3 must hold the
    series for manual review — never silently advance on corrupted evidence."""
    bid = _enroll_active(conn)
    _accept(conn, c27.logical_id_for(bid, "i", 1), datetime(2027, 1, 5, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 2), datetime(2027, 1, 10, 15, tzinfo=UTC))
    # corruption: 4 accepted BEFORE 3
    _accept(conn, c27.logical_id_for(bid, "i", 4), datetime(2027, 1, 20, 15, tzinfo=UTC))
    _accept(conn, c27.logical_id_for(bid, "i", 3), datetime(2027, 1, 25, 15, tzinfo=UTC))
    traces = _run(conn, bid, datetime(2027, 1, 26, 15, tzinfo=UTC))
    s = _series(conn, bid)
    assert s["phase"] == "stopped" and "out of order" in (s["stopped_reason"] or ""), dict(s)
    # and nothing further is ever enqueued
    before = conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"]
    _run(conn, bid, datetime(2027, 3, 1, 15, tzinfo=UTC))
    after = conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"]
    assert after == before, "corrupted series kept enqueuing"


def test_newsletter_stagger_deterministic_bounded_and_spacing_preserved(conn):
    """Operator directive Dec 31: newsletters stagger dynamically across ~a week.
    Pins: (a) same series → same offset always (hash parity, no randomness);
    (b) offsets bounded inside the window; (c) a cohort of series spreads across
    multiple distinct offsets; (d) jitter shifts but never reorders monthly spacing —
    consecutive issues for one series remain exactly one month apart."""
    # (a)+(b) determinism and bounds
    for sid in range(1, 40):
        o1 = c27.newsletter_stagger_offset(sid)
        o2 = c27.newsletter_stagger_offset(sid)
        assert o1 == o2
        assert 0 <= o1 < c27.NEWSLETTER_STAGGER_DAYS
    # (c) cohort spread: 40 series must not all land on the same day
    offsets = {c27.newsletter_stagger_offset(sid) for sid in range(1, 41)}
    assert len(offsets) >= 3, f"cohort insufficiently spread: {sorted(offsets)}"
    # (d) spacing preserved: jitter is constant per series, so issue N and N+1 dues
    # remain exactly one month apart for the same series state
    from datetime import date as _date
    base = {"id": 7, "phase": "newsletter", "newsletter_issue": 2,
            "nl1_anchor": "2027-03-01", "acceptances": [
                {"kind": "newsletter", "n": 1, "accepted_at": "2027-03-01T15:00:00+00:00"},
            ]}
    a2 = c27.next_action(dict(base, newsletter_issue=2), _date(2027, 3, 1))
    a3 = c27.next_action(dict(base, newsletter_issue=3), _date(2027, 4, 1))
    assert a2 and a3 and a2["n"] == 2 and a3["n"] == 3
    gap_months = (a3["due"].year - a2["due"].year) * 12 + (a3["due"].month - a2["due"].month)
    assert gap_months == 1 and a3["due"].day == a2["due"].day
