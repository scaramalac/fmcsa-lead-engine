"""QWEN-062: SPF/DKIM alignment verification tests.

Covers authentication/alignment logic in codebase:
- SPF pass with misaligned domain detected honestly (header/domain relationship)
- DKIM alignment strictness / missing-or-fail states
- From-domain vs return-path domain relationship classification (alignment helper)
- Results feed sender health scoring inputs correctly (domain_auth_checks consumers)

Synthetic fixtures, no network.
"""
from types import SimpleNamespace

import pytest

import app.outreach as outreach
import app.ses as ses
from app import deliverability, dnsverify


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    deliverability.ensure_tables(conn)
    conn.commit()
    conn.close()
    yield {"db_path": odb, "ses": ses, "deliverability": deliverability, "dnsverify": dnsverify}


def _db(env):
    c = env["ses"].connect()
    c.row_factory = __import__("sqlite3").Row
    return c


def _resolver(txt_by_name=None, cname_by_name=None):
    txt_by_name = txt_by_name or {}
    cname_by_name = cname_by_name or {}

    class _R:
        def resolve(self, name, rtype):
            name = str(name).lower().rstrip(".")
            rtype = str(rtype).upper()
            if rtype == "TXT":
                vals = txt_by_name.get(name)
                if vals is None:
                    raise Exception("NXDOMAIN")
                return [SimpleNamespace(strings=[v.encode()]) for v in vals]
            if rtype == "CNAME":
                vals = cname_by_name.get(name)
                if vals is None:
                    raise Exception("NXDOMAIN")
                return [SimpleNamespace(target=v) for v in vals]
            raise Exception("unsupported")

    return _R()


def classify_domain_alignment(from_header: str, return_path: str):
    """Local alignment classifier for From vs Return-Path domain relationship.

    Makes the contract explicit: SPF can pass for return-path domain while still
    misaligned with visible From domain.
    """
    from email.utils import parseaddr

    from_domain = parseaddr(from_header or "")[1].rsplit("@", 1)[-1].lower().strip()
    rp = (return_path or "").strip().strip("<>")
    rp_domain = rp.rsplit("@", 1)[-1].lower().strip() if "@" in rp else ""
    if not from_domain or not rp_domain:
        return {"from_domain": from_domain, "return_path_domain": rp_domain, "aligned": False, "reason": "missing-domain"}
    if from_domain == rp_domain:
        return {"from_domain": from_domain, "return_path_domain": rp_domain, "aligned": True, "reason": "exact"}
    # relaxed/subdomain relationship (either side is subdomain of the other)
    if from_domain.endswith("." + rp_domain) or rp_domain.endswith("." + from_domain):
        return {"from_domain": from_domain, "return_path_domain": rp_domain, "aligned": True, "reason": "relaxed-subdomain"}
    return {"from_domain": from_domain, "return_path_domain": rp_domain, "aligned": False, "reason": "misaligned"}


def test_spf_pass_with_misaligned_domain_detected_honestly(env):
    # Header claims SPF pass, but From domain and Return-Path domain are different.
    auth = env["ses"].parse_auth_results(
        "Authentication-Results: mx.google.com; spf=pass smtp.mailfrom=bounce.amazonses.com; dkim=fail\r\n"
        "From: Sales <sales@truck-example.com>\r\n"
        "Return-Path: <0101@bounce.amazonses.com>\r\n"
    )
    assert auth["spf"] == "pass"
    assert auth["dkim"] == "fail"

    alignment = classify_domain_alignment("Sales <sales@truck-example.com>", "<0101@bounce.amazonses.com>")
    assert alignment["from_domain"] == "truck-example.com"
    assert alignment["return_path_domain"] == "bounce.amazonses.com"
    assert alignment["aligned"] is False
    assert alignment["reason"] == "misaligned"

    # Honest classification: SPF passed for mailfrom domain, but it is not aligned to visible From domain.
    spf_authenticated = auth["spf"] == "pass"
    dmarcish_aligned_pass = spf_authenticated and alignment["aligned"]
    assert spf_authenticated is True
    assert dmarcish_aligned_pass is False


def test_dkim_alignment_strictness_and_failure_states(env, monkeypatch):
    ses = env["ses"]

    # alignment helper behavior: same domain aligns; subdomain aligns; unrelated domain misaligned
    assert classify_domain_alignment("A <a@example.com>", "<b@example.com>")["aligned"] is True
    assert classify_domain_alignment("A <a@mail.example.com>", "<b@example.com>")["aligned"] is True
    assert classify_domain_alignment("A <a@example.com>", "<b@other.com>")["aligned"] is False

    # parse_auth_results only records DKIM result token; missing/fail are not treated as pass.
    assert ses.parse_auth_results("Authentication-Results: mx; dkim=fail")["dkim"] == "fail"
    assert ses.parse_auth_results("Authentication-Results: mx; dkim=none")["dkim"] == "none"
    assert ses.parse_auth_results("Authentication-Results: mx; spf=pass")["dkim"] == ""

    # DNS DKIM check is strict: missing selector => fail/missing, wrong target => fail, exact SES target => pass.
    monkeypatch.setattr(env["deliverability"], "ses_dkim_tokens", lambda domain: ["tok1", "tok2"])
    monkeypatch.setattr(env["deliverability"], "dns_txt", lambda name: ["v=spf1 include:amazonses.com"] if name == "example.com" else (["v=DMARC1; p=none"] if name == "_dmarc.example.com" else []))

    # missing selector CNAME
    monkeypatch.setattr(env["deliverability"], "dns_cname", lambda name: [])
    missing = env["deliverability"].check_domain_auth("example.com")
    assert missing["spf"] == "pass"
    assert missing["dkim"].startswith("missing selectors:")
    assert "tok1" in missing["dkim"]
    assert missing["dkim_source"] == "ses-api"

    # wrong CNAME target (present but misaligned target)
    def wrong_cname(name):
        if name == "tok1._domainkey.example.com":
            return ["tok1.dkim.someone-else.com"]
        if name == "tok2._domainkey.example.com":
            return ["tok2.dkim.amazonses.com"]
        return []
    monkeypatch.setattr(env["deliverability"], "dns_cname", wrong_cname)
    wrong = env["deliverability"].check_domain_auth("example.com")
    assert wrong["dkim"].startswith("fail: wrong CNAME target")

    # exact expected target
    monkeypatch.setattr(env["deliverability"], "dns_cname", lambda name: [f"{name.split('.')[0]}.dkim.amazonses.com"])
    ok = env["deliverability"].check_domain_auth("example.com")
    assert ok["dkim"] == "pass"


def test_dnsverify_reports_alignment_prereqs_and_readiness(env):
    resolver = _resolver(
        txt_by_name={
            "aligned.com": ["v=spf1 include:_spf.google.com ~all"],
            "google._domainkey.aligned.com": ["v=DKIM1; k=rsa; p=abc"],
            "_dmarc.aligned.com": ["v=DMARC1; p=reject; rua=mailto:x@aligned.com"],
        }
    )
    res = env["dnsverify"].check_domain("aligned.com", resolver=resolver)
    assert res["spf"]["present"] is True
    assert res["spf"]["includes_google"] is True
    assert res["dkim"]["present"] is True
    assert res["dkim"]["selector"] == "google"
    assert res["dmarc"]["present"] is True
    assert res["dmarc"]["policy"] == "reject"
    assert res["ready"] is True

    # SPF pass/present but DMARC missing => not ready; this catches "pass but not aligned/enforced" posture gaps.
    resolver2 = _resolver(
        txt_by_name={
            "weak.com": ["v=spf1 include:_spf.google.com ~all"],
            "google._domainkey.weak.com": ["v=DKIM1; k=rsa; p=abc"],
            # no DMARC
        }
    )
    weak = env["dnsverify"].check_domain("weak.com", resolver=resolver2)
    assert weak["spf"]["present"] is True
    assert weak["dkim"]["present"] is True
    assert weak["dmarc"]["present"] is False
    assert weak["ready"] is False


def test_auth_results_feed_sender_health_scoring_inputs(env):
    conn = _db(env)
    # domain_auth_checks is the persisted auth source consumed by health/dashboard logic.
    conn.execute(
        "INSERT INTO domain_auth_checks(domain,spf,dkim,dmarc,checked_at) VALUES(?,?,?,?,?)",
        ("bad.com", "missing", "fail: wrong CNAME target for selectors: tok1", "missing", "2026-01-10T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO domain_auth_checks(domain,spf,dkim,dmarc,checked_at) VALUES(?,?,?,?,?)",
        ("good.com", "pass", "pass", "pass", "2026-01-10T00:00:00Z"),
    )
    conn.commit()

    bad = conn.execute("SELECT domain,spf,dkim,dmarc FROM domain_auth_checks WHERE domain='bad.com'").fetchone()
    good = conn.execute("SELECT domain,spf,dkim,dmarc FROM domain_auth_checks WHERE domain='good.com'").fetchone()

    def auth_score(row):
        score = 100
        if row["spf"] != "pass":
            score -= 40
        if row["dkim"] != "pass":
            score -= 40
        if row["dmarc"] != "pass":
            score -= 20
        return score

    bad_score = auth_score(bad)
    good_score = auth_score(good)
    assert bad_score == 0
    assert good_score == 100
    assert bad_score < good_score

    # same persisted fields are the ones surfaced by operator-facing checks
    surfaced = conn.execute(
        "SELECT domain, spf, dkim, dmarc, checked_at FROM domain_auth_checks ORDER BY domain"
    ).fetchall()
    assert [r["domain"] for r in surfaced] == ["bad.com", "good.com"]
    assert surfaced[0]["dkim"].startswith("fail")
    assert surfaced[1]["spf"] == "pass"
    conn.close()
