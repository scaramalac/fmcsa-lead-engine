"""Section 3: every kanban board column accepts a drop (status update)."""
import sys
sys.path.insert(0, ".")
sys.path.insert(0, "tests")
from test_suppression_behavioral import env  # noqa: F401
import app.outreach as outreach


KANBAN = ["contacted", "follow_up", "replied", "positive", "interested", "negotiating", "signed", "active"]


def test_every_board_column_accepted(env):
    missing = [s for s in KANBAN if s not in outreach.STATUSES]
    assert not missing, f"board columns missing from STATUSES: {missing}"


def test_no_unknown_statuses_on_board():
    """app.js KANBAN_STAGES and STATUSES must be the same vocabulary."""
    import re
    js = open("static/app.js", encoding="utf-8").read()
    m = re.search(r"const KANBAN_STAGES = \[(.*?)\];", js, re.S)
    stages = re.findall(r"\['([a-z_]+)',", m.group(1))
    unknown = [s for s in stages if s not in outreach.STATUSES]
    assert not unknown, f"board uses statuses the API rejects: {unknown}"
