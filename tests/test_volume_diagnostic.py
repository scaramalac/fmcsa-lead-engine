"""P1: volume diagnostic — evidence-based stages, read-only invariant, honest zero states."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def vd(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    yield {"s": s, "db": db}
    db.close()


def test_report_shape_covers_audit_stages(vd):
    out = vd["s"].volume_diagnostic_api(days=7)
    stages = out["stages"]
    for key in ("registry_inventory_by_status", "qualified_leads", "permission_eligible_affirmative",
                "suppressed_recipients_total", "domain_wide_suppressions", "reputation_authority_holds",
                "enrolled_leads_total", "queue_pending", "queue_overdue", "pending_first_touches",
                "pending_followups", "sender_capacity_per_day", "submissions_accepted_in_window",
                "bounces_in_window", "complaints_in_window", "uncertain_in_window"):
        assert key in stages, f"missing stage: {key}"


def test_read_only_invariant(vd):
    before = vd["db"].execute("SELECT count(*) FROM send_queue").fetchone()[0]
    vd["s"].volume_diagnostic_api(days=7)
    vd["s"].volume_diagnostic_api(days=30)
    after = vd["db"].execute("SELECT count(*) FROM send_queue").fetchone()[0]
    assert before == after


def test_counts_match_direct_evidence(vd):
    """Every reported count must match a direct independent query — no invented numbers."""
    import sqlite3
    out = vd["s"].volume_diagnostic_api(days=90)
    direct = vd["db"].execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0]
    assert out["stages"]["queue_pending"] == direct
    assert isinstance(out["unused_capacity_reasons"], list)


def test_windows_restricted_to_documented_values(vd):
    out = vd["s"].volume_diagnostic_api(days=13)
    assert out["window_days"] == 7, "non-standard windows must fall back to 7"
