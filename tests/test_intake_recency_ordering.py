"""Intake ordering spec (operator directive 2027-01-01): draw inventory newest-to-oldest.
qualifying_date DESC must be the PRIMARY ordering key; engagement scores may only
tiebreak within same-date cohorts, never dominate recency."""
import re


def test_recency_is_primary_ordering_key():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def auto_queue_leads")
    j = src.find("\ndef ", i + 10)
    seg = src[i:j if j > i else len(src)]
    m = re.search(r"ORDER BY ([^\n]*qualifying_date[^\n]*?)LIMIT", seg)
    assert m, "intake scan must have an ORDER BY"
    order = m.group(1)
    # recency key must come BEFORE the engagement-score interpolation
    assert order.index("l.qualifying_date DESC") < order.index("{state_order_sql}"), \
        "qualifying_date DESC must precede engagement scoring in intake ordering"


def test_engagement_scores_still_present_as_tiebreak():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def auto_queue_leads")
    seg = src[i:i + 12000]
    assert "state_order_sql" in seg and "state_engagement_scores(conn)" in seg
