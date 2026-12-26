"""DNS evidence honesty: verified-absent is not the same as lookup-failed."""
from datetime import datetime

import dns.resolver
import pytest

from app.dnsverify import check_domain


class FakeAnswer:
    def __init__(self, txt):
        self.strings = [txt.encode()]


class FakeResolver:
    def __init__(self, records):
        self.records = records

    def resolve(self, name, rtype):
        if name in self.records:
            return [FakeAnswer(t) for t in self.records[name]]
        return []


class TimeoutResolver:
    def resolve(self, name, rtype):
        raise TimeoutError("network down")


class ErrorResolver:
    def resolve(self, name, rtype):
        raise Exception("SERVFAIL")


class NxdomainResolver:
    def resolve(self, name, rtype):
        raise dns.resolver.NXDOMAIN


class NoAnswerResolver:
    def resolve(self, name, rtype):
        raise dns.resolver.NoAnswer


@pytest.mark.parametrize("resolver", [NxdomainResolver(), NoAnswerResolver()])
def test_authoritative_absent_is_definitive_not_unknown(resolver):
    out = check_domain("x.com", resolver=resolver)
    for key in ("spf", "dkim", "dmarc"):
        assert out[key]["present"] is False
        assert out[key]["unknown"] is False
    assert out["ready"] is False


def test_lookup_failure_marks_all_evidence_unknown():
    out = check_domain("x.com", resolver=TimeoutResolver())
    assert out["spf"]["unknown"] is True
    assert out["dkim"]["unknown"] is True
    assert out["dmarc"]["unknown"] is True
    assert out["spf"]["present"] is False
    assert out["dkim"]["present"] is False
    assert out["dmarc"]["present"] is False
    assert out["ready"] is False
    parsed = datetime.fromisoformat(out["checked_at"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_generic_resolver_error_is_unknown():
    out = check_domain("x.com", resolver=ErrorResolver())
    assert out["spf"]["unknown"] is True
    assert out["dkim"]["unknown"] is True
    assert out["dmarc"]["unknown"] is True
    assert out["ready"] is False


def test_real_spf_record_is_present_and_not_unknown():
    r = FakeResolver({"x.com": ["v=spf1 include:_spf.google.com ~all"]})
    out = check_domain("x.com", resolver=r)
    assert out["spf"]["present"] is True
    assert out["spf"]["unknown"] is False
    assert out["spf"]["includes_google"] is True
    assert out["spf"]["record"] == "v=spf1 include:_spf.google.com ~all"


def test_empty_answer_is_definitive_absence_not_unknown():
    out = check_domain("x.com", resolver=FakeResolver({}))
    assert out["spf"]["present"] is False
    assert out["spf"]["unknown"] is False
    assert out["dkim"]["present"] is False
    assert out["dkim"]["unknown"] is False
    assert out["dmarc"]["present"] is False
    assert out["dmarc"]["unknown"] is False
    assert out["ready"] is False


def test_fully_configured_domain_is_ready_with_no_unknowns():
    r = FakeResolver({
        "cyber.example.com": ["v=spf1 include:_spf.google.com ~all"],
        "google._domainkey.cyber.example.com": ["v=DKIM1; k=rsa; p=MIIBIjANBg"],
        "_dmarc.cyber.example.com": ["v=DMARC1; p=quarantine"],
    })
    out = check_domain("cyber.example.com", resolver=r)
    assert out["ready"] is True
    assert out["spf"]["unknown"] is False
    assert out["dkim"]["unknown"] is False
    assert out["dmarc"]["unknown"] is False
    assert out["dkim"]["selector"] == "google"
    assert out["dmarc"]["policy"] == "quarantine"
    assert datetime.fromisoformat(out["checked_at"]).tzinfo is not None


def test_partial_lookup_failure_prevents_ready():
    class PartialResolver:
        def resolve(self, name, rtype):
            if name == "x.com":
                return [FakeAnswer("v=spf1 include:_spf.google.com ~all")]
            if name == "google._domainkey.x.com":
                return [FakeAnswer("v=DKIM1; k=rsa; p=MIIBIjANBg")]
            raise TimeoutError("dmarc lookup timed out")

    out = check_domain("x.com", resolver=PartialResolver())
    assert out["spf"]["present"] is True
    assert out["dkim"]["present"] is True
    assert out["dmarc"]["unknown"] is True
    assert out["dmarc"]["present"] is False
    assert out["ready"] is False


def test_invalid_domain_honest_error_shape_no_exception():
    out = check_domain("not a domain", resolver=FakeResolver({}))
    assert out["error"] == "invalid domain"
    assert out["spf"] is None and out["dkim"] is None and out["dmarc"] is None
    assert "checked_at" in out
    out2 = check_domain("", resolver=FakeResolver({}))
    assert out2["error"] == "invalid domain"
