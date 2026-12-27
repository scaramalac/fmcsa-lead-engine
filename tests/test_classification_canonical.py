"""Phase 13: canonical classification counting."""
def test_positive_counts_include_provenance_variants():
    src = open("app/ses.py", encoding="utf-8").read()
    # no strict-equality positive filters remain in counting/alerting queries
    assert "classification='positive'" not in src
    assert "classification='positive' " not in src
    assert src.count("LIKE 'positive%'") >= 3


def test_canonical_helper_exists():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "def canonical_class_sql" in src
    i = src.find("def canonical_class_sql")
    body = src[i:i + 900]
    assert "positive-llm" in body or "positive%" in body


def test_funnel_stop_covers_variant_classes():
    """negative-auto/ooo-llm etc must affect funnel logic identically to base classes."""
    src = open("app/ses.py", encoding="utf-8").read()
    assert "classification='negative'" not in src
    assert "classification='ooo'" not in src
