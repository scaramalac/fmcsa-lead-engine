"""DNS verification for sender domains — SPF/DKIM/DMARC truth, not assumptions.

dnspython is an existing sanctioned dependency. resolver is injectable so tests
are deterministic and offline. failures return honest unknowns, never exceptions.
"""
import re
from datetime import datetime, timezone


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _txt_records(resolver, name: str) -> tuple[list[str], bool]:
    try:
        answers = resolver.resolve(name, "TXT")
        out = []
        for r in answers:
            try:
                out.append(b"".join(r.strings).decode("utf-8", "replace") if hasattr(r, "strings") else str(r).strip('"'))
            except Exception:
                out.append(str(r).strip('"'))
        return out, False
    except Exception as exc:
        try:
            import dns.resolver as _dr
        except Exception:
            return [], True
        if isinstance(exc, (_dr.NXDOMAIN, _dr.NoAnswer)):
            return [], False
        return [], True


def check_domain(domain: str, resolver=None, timeout: float = 5.0) -> dict:
    """One domain's email authentication posture. honest about what couldn't be verified."""
    domain = (domain or "").strip().lower()
    if not domain or not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", domain):
        return {
            "domain": domain,
            "error": "invalid domain",
            "spf": None,
            "dkim": None,
            "dmarc": None,
            "checked_at": _now_utc(),
        }
    if resolver is None:
        import dns.resolver
        resolver = dns.resolver.Resolver()
        resolver.lifetime = timeout
        resolver.timeout = timeout

    result = {"domain": domain}

    spf_txt, spf_unknown = _txt_records(resolver, domain)
    spf_records = [t for t in spf_txt if t.lower().startswith("v=spf1")]
    result["spf"] = {
        "present": bool(spf_records),
        "record": spf_records[0][:200] if spf_records else "",
        "includes_google": bool(spf_records and "_spf.google.com" in spf_records[0]),
        "unknown": spf_unknown,
    }

    # google workspace DKIM lives at google._domainkey — the selector google uses for workspace mail
    dkim_records, dkim_unknown = _txt_records(resolver, f"google._domainkey.{domain}")
    dkim_found = [t for t in dkim_records if "v=dkim1" in t.lower() or "k=rsa" in t.lower() or "p=" in t.lower()]
    result["dkim"] = {
        "present": bool(dkim_found),
        "selector": "google",
        "note": "google workspace selector" if dkim_found else "not found at google._domainkey — enable DKIM in the workspace admin console",
        "unknown": dkim_unknown,
    }

    dmarc_txt, dmarc_unknown = _txt_records(resolver, f"_dmarc.{domain}")
    dmarc_records = [t for t in dmarc_txt if t.lower().startswith("v=dmarc1")]
    policy = ""
    if dmarc_records:
        m = re.search(r"p=(\w+)", dmarc_records[0])
        policy = m.group(1) if m else ""
    result["dmarc"] = {
        "present": bool(dmarc_records),
        "policy": policy,
        "record": dmarc_records[0][:200] if dmarc_records else "",
        "unknown": dmarc_unknown,
    }

    result["ready"] = bool(
        result["spf"]["present"] and result["dkim"]["present"] and result["dmarc"]["present"]
        and not spf_unknown and not dkim_unknown and not dmarc_unknown
    )
    result["checked_at"] = _now_utc()
    return result


def domains_for_senders(sender_emails: list[str]) -> list[str]:
    out = []
    for e in sender_emails:
        if "@" in (e or ""):
            d = e.split("@", 1)[1].strip().lower()
            if d and d not in out:
                out.append(d)
    return out
