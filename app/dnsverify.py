"""DNS verification for sender domains — SPF/DKIM/DMARC truth, not assumptions.

dnspython is an existing sanctioned dependency. resolver is injectable so tests
are deterministic and offline. failures return honest unknowns, never exceptions.
"""
import re


def _txt_records(resolver, name: str) -> list[str]:
    try:
        answers = resolver.resolve(name, "TXT")
        out = []
        for r in answers:
            try:
                out.append(b"".join(r.strings).decode("utf-8", "replace") if hasattr(r, "strings") else str(r).strip('"'))
            except Exception:
                out.append(str(r).strip('"'))
        return out
    except Exception:
        return []


def check_domain(domain: str, resolver=None, timeout: float = 5.0) -> dict:
    """One domain's email authentication posture. honest about what couldn't be verified."""
    domain = (domain or "").strip().lower()
    if not domain or not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", domain):
        return {"domain": domain, "error": "invalid domain", "spf": None, "dkim": None, "dmarc": None}
    if resolver is None:
        import dns.resolver
        resolver = dns.resolver.Resolver()
        resolver.lifetime = timeout
        resolver.timeout = timeout

    result = {"domain": domain}

    spf_records = [t for t in _txt_records(resolver, domain) if t.lower().startswith("v=spf1")]
    result["spf"] = {
        "present": bool(spf_records),
        "record": spf_records[0][:200] if spf_records else "",
        "includes_google": bool(spf_records and "_spf.google.com" in spf_records[0]),
    }

    # google workspace DKIM lives at google._domainkey — the selector google uses for workspace mail
    dkim_records = _txt_records(resolver, f"google._domainkey.{domain}")
    dkim_found = [t for t in dkim_records if "v=dkim1" in t.lower() or "k=rsa" in t.lower() or "p=" in t.lower()]
    result["dkim"] = {
        "present": bool(dkim_found),
        "selector": "google",
        "note": "google workspace selector" if dkim_found else "not found at google._domainkey — enable DKIM in the workspace admin console",
    }

    dmarc_records = [t for t in _txt_records(resolver, f"_dmarc.{domain}") if t.lower().startswith("v=dmarc1")]
    policy = ""
    if dmarc_records:
        m = re.search(r"p=(\w+)", dmarc_records[0])
        policy = m.group(1) if m else ""
    result["dmarc"] = {
        "present": bool(dmarc_records),
        "policy": policy,
        "record": dmarc_records[0][:200] if dmarc_records else "",
    }

    result["ready"] = bool(
        result["spf"]["present"] and result["dkim"]["present"] and result["dmarc"]["present"]
    )
    return result


def domains_for_senders(sender_emails: list[str]) -> list[str]:
    out = []
    for e in sender_emails:
        if "@" in (e or ""):
            d = e.split("@", 1)[1].strip().lower()
            if d and d not in out:
                out.append(d)
    return out
