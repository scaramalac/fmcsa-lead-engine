"""Additional offline behavioral checks for scaramalac/fmcsa-lead-engine PR 3.

Reviewed head 614f02dfaa7fbb947afd7b210610fb9304de3342. Place in tests/
beside test_review.py and test_fmcsa_release.py in a disposable checkout.
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_fmcsa_round4_dispatch.py
Only synthetic records and the fake provider in the existing fixtures are used.
This suite describes the desired behavior. Preserve all three valid-send controls.
"""
import pytest

from test_review import audit, env  # noqa: F401
from test_fmcsa_release import offline  # noqa: F401


@pytest.mark.parametrize("path", ["worker", "immediate", "manual_due"])
@pytest.mark.parametrize("case", ["valid", "empty_rendered_subject", "no_sender"])
def test_same_final_send_controls(audit, path, case):
    a = audit
    a.prepare()
    tid = a.db.execute("SELECT template_id FROM send_queue").fetchone()[0]
    assert tid is not None
    if case == "empty_rendered_subject":
        # The template is nonempty but the field has no value on this carrier.
        raw = "{{optional_unset_field}}"
        rendered = a.s.render_text(raw, {}, {})
        assert not rendered.strip()
        a.db.execute("UPDATE templates SET subject=? WHERE id=?", (raw, tid))
        # Queue entries contain the pre-rendered result.
        a.db.execute("UPDATE send_queue SET subject=?", (rendered,))
    if case == "no_sender":
        assert a.db.execute("SELECT count(*) FROM sender_accounts").fetchone()[0] > 0
        a.db.execute("UPDATE sender_accounts SET enabled=0")
    if path != "worker":
        # Exercise each manual path without a competing pending job.
        a.db.execute("DELETE FROM send_queue")
    a.db.commit()
    if case == "no_sender":
        assert a.s.volume_diagnostic_api(7)["stages"]["effective_daily_capacity"] == 0
    if path == "worker":
        result = a.s.process_send_queue(1)
    elif path == "immediate":
        result = a.s.send_now({"dot_numbers": ["A1"], "template_id": tid,
                               "stagger": False, "dry_run": False}, a.req)
    else:
        result = a.s.run_due_sending({"limit": 1, "dry_run": False}, a.req)
    expected = ["a1@example.com"] if case == "valid" else []
    assert a.calls == expected, (path, case, result)
    accepted = a.db.execute(
        "SELECT count(*) FROM send_attempts WHERE outcome='accepted'"
    ).fetchone()[0]
    assert accepted == len(expected), (path, case, accepted, result)


@pytest.mark.parametrize("event", ["confirmed", "mailbox_provider", "hard_bounce"])
def test_sender_and_domain_count_real_unsubscribes_once(audit, event):
    a = audit
    a.prepare()
    a.s.process_send_queue(1)
    assert a.calls == ["a1@example.com"]
    token, sender_id = a.db.execute(
        "SELECT tracking_token, sender_account_id FROM sent_messages"
    ).fetchone()
    assert token and sender_id
    if event == "hard_bounce":
        a.s.ensure_fmcsa_attached(a.db)
        a.s.suppress_email(a.db, "a1@example.com", "hard bounce")
        a.db.commit()
        expected = 0
    else:
        # A repeated provider event or confirmation should count only once.
        for _ in range(2):
            assert a.s.perform_unsubscribe(token, kind=event) == "a1@example.com"
        expected = 1
    assert a.db.execute(
        "SELECT count(*) FROM blocklist WHERE kind='email' AND value='a1@example.com'"
    ).fetchone()[0] == 1
    sender = next(s for s in a.s.sender_health_api()["senders"] if s["id"] == sender_id)
    domain = next(d for d in a.s.domain_health()["domains"] if d["domain"] == "example.org")
    assert sender["d7"]["sends"] == sender["d30"]["sends"] == domain["sent_30d"] == 1
    counts = (sender["d7"]["unsubscribes"], sender["d30"]["unsubscribes"], domain["unsubs"])
    assert counts == (expected, expected, expected), (event, counts)
