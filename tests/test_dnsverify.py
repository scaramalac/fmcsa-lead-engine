"""DNS verification: correct parsing, honest failures, offline determinism."""
import pytest
from app.dnsverify import check_domain, domains_for_senders


class FakeAnswer:
    def __init__(self, txt):
        self.strings = [txt.encode()]


class FakeResolver:
    def __init__(self, records):
        self.records = records  # name -> list of txt strings

    def resolve(self, name, rtype):
        if name in self.records:
            return [FakeAnswer(t) for t in self.records[name]]
        raise Exception("NXDOMAIN")


def test_fully_configured_domain():
    r = FakeResolver({
        "cyber.example.com": ["v=spf1 include:_spf.google.com ~all"],
        "google._domainkey.cyber.example.com": ["v=DKIM1; k=rsa; p=MIIBIjANBg"],
        "_dmarc.cyber.example.com": ["v=DMARC1; p=quarantine; rua=mailto:dmarc@cyber.example.com"],
    })
    out = check_domain("cyber.example.com", resolver=r)
    assert out["ready"] is True
    assert out["spf"]["includes_google"] is True
    assert out["dkim"]["present"] is True
    assert out["dmarc"]["policy"] == "quarantine"


def test_missing_everything():
    out = check_domain("bare.example.com", resolver=FakeResolver({}))
    assert out["ready"] is False
    assert out["spf"]["present"] is False
    assert out["dkim"]["present"] is False
    assert "google workspace admin console" in out["dkim"]["note"] or "enable DKIM" in out["dkim"]["note"]


def test_partial_config_not_ready():
    r = FakeResolver({"x.com": ["v=spf1 include:_spf.google.com ~all"]})
    out = check_domain("x.com", resolver=r)
    assert out["ready"] is False
    assert out["spf"]["present"] is True


def test_invalid_domain_no_crash():
    out = check_domain("not a domain", resolver=FakeResolver({}))
    assert "error" in out
    out2 = check_domain("", resolver=FakeResolver({}))
    assert "error" in out2


def test_resolver_failure_honest_unknown():
    class BoomResolver:
        def resolve(self, name, rtype):
            raise TimeoutError("network down")
    out = check_domain("x.com", resolver=BoomResolver())
    assert out["ready"] is False  # honest: nothing verified, no exception escapes


def test_domain_extraction():
    assert domains_for_senders(["a@x.com", "b@x.com", "c@y.com", "invalid"]) == ["x.com", "y.com"]
