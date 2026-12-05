import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.deliverability import check_domain_auth, ab_stats, ensure_tables, dns_txt

def test_real_spf_lookup():
    assert check_domain_auth("truck-provider.com")["spf"] == "pass"

def test_missing_domain():
    r = check_domain_auth("nonexistent-domain-xyz-12345.com")
    assert r["spf"] in ("missing", None)

def test_ab_stats(tmp_path):
    import sqlite3
    conn = sqlite3.connect(str(tmp_path/"t.db"))
    conn.execute("CREATE TABLE sent_messages(template_id INT, subject TEXT, opened_at TEXT, replied_at TEXT, bounced_at TEXT, bot_open TEXT)")
    for i in range(150):
        conn.execute("INSERT INTO sent_messages VALUES(1,'a',NULL,NULL,NULL,NULL)")
    conn.commit()
    stats = ab_stats(conn)
    assert stats[0]["sends"] == 150 and stats[0]["significant"] is False and stats[0]["label"] is None

def test_ab_winner_needs_200(tmp_path):
    import sqlite3
    conn = sqlite3.connect(str(tmp_path/"t2.db"))
    conn.execute("CREATE TABLE sent_messages(template_id INT, subject TEXT, opened_at TEXT, replied_at TEXT, bounced_at TEXT, bot_open TEXT)")
    for i in range(250):
        conn.execute("INSERT INTO sent_messages VALUES(1,'a',NULL,'r',NULL,NULL)")
    for i in range(250):
        conn.execute("INSERT INTO sent_messages VALUES(2,'b',NULL,NULL,NULL,NULL)")
    conn.commit()
    stats = ab_stats(conn)
    leaders = [s for s in stats if s["label"] == "leader"]
    assert len(leaders) == 1 and leaders[0]["template_id"] == 1
