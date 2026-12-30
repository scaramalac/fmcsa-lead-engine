"""Deterministic finding + projection model for the public six-indicator score.

Every finding is derived from an actual measured indicator row — never fabricated.
Severity assignments are the v1.0 methodology (documented in the report itself).
Projections are deterministic because the scoring is additive and transparent:
a corrective action that publishes a missing marker earns exactly its missing points.
All projections are labeled illustrative/conditional in the rendered output.
"""
from __future__ import annotations

# category mapping for the six measured indicators → report categories
INDICATOR_CATEGORY = {
    "DMARC": "Email Security",
    "SPF": "Email Security",
    "DNSSEC": "Domain & DNS",
    "MTA-STS": "Email Security",
    "TLS reporting": "Email Security",
    "Certificate policy": "Domain & DNS",
}

# severity by indicator when the signal is absent (0 points) vs partial
SEVERITY_ABSENT = {
    "DMARC": "high",
    "SPF": "high",
    "DNSSEC": "medium",
    "MTA-STS": "medium",
    "TLS reporting": "low",
    "Certificate policy": "low",
}
SEVERITY_PARTIAL = {
    "DMARC": "medium",
    "SPF": "medium",
    "DNSSEC": "low",
    "MTA-STS": "low",
    "TLS reporting": "low",
    "Certificate policy": "low",
}

FINDING_TEXT = {
    "DMARC": {
        "title": "Email authentication policy incomplete or absent",
        "impact": ("Other mail systems have no strong instruction for handling messages that "
                   "only appear to come from your company. Fraudulent payment instructions and "
                   "impersonated dispatch email are the most common transportation-sector losses."),
        "technical": ("DMARC tells receiving mail systems what to do with messages that fail "
                      "authentication. A reject policy is the strongest published instruction."),
        "action": ("Publish a DMARC record at _dmarc.yourdomain with p=reject after confirming "
                   "legitimate sending sources are aligned. Start with monitoring if unsure, then move to enforcement."),
        "owner": "IT or email administrator",
        "effort": "2–6 hours including verification",
        "timeline": "0–7 days",
        "verification": "A DNS lookup of _dmarc.<domain> returns exactly one record with p=reject.",
    },
    "SPF": {
        "title": "Sender policy missing or unrestricted",
        "impact": ("Without a strict sender policy, any server on the internet can claim to send "
                   "email as your company, increasing impersonation and invoice-fraud risk."),
        "technical": ("SPF lists the servers allowed to send for your domain. A hard fail (-all) "
                      "instructs receivers to reject everything else."),
        "action": ("Publish one SPF record listing only your real sending services, ending in -all."),
        "owner": "IT or email administrator",
        "effort": "1–4 hours",
        "timeline": "0–7 days",
        "verification": "The domain's single TXT SPF record ends in -all with no duplicate records.",
    },
    "DNSSEC": {
        "title": "DNS responses are not authenticated",
        "impact": ("DNS answers for your domain can be forged in transit on hostile networks, "
                   "redirecting email or web traffic without visible signs."),
        "technical": ("DNSSEC signs DNS responses so validating resolvers can detect tampering."),
        "action": ("Enable DNSSEC at your DNS host/registrar and confirm the delegation signer record is published."),
        "owner": "IT or DNS hosting provider",
        "effort": "1–3 hours, mostly provider configuration",
        "timeline": "8–30 days",
        "verification": "A validating resolver returns authenticated data (AD flag) for the domain's SOA.",
    },
    "MTA-STS": {
        "title": "No transport policy published for inbound mail",
        "impact": ("Servers sending email to you cannot tell whether encryption is required, "
                   "so some delivery may fall back to unencrypted transport."),
        "technical": ("MTA-STS publishes a policy telling sending servers to require TLS when delivering mail to you."),
        "action": ("Publish an MTA-STS policy record and host the policy file, starting in testing mode."),
        "owner": "IT or email administrator",
        "effort": "2–5 hours",
        "timeline": "31–60 days",
        "verification": "_mta-sts.<domain> returns a record with a version and current policy ID.",
    },
    "TLS reporting": {
        "title": "No visibility into encrypted mail delivery failures",
        "impact": ("If encryption negotiation fails somewhere between senders and your mail system, "
                   "nobody is notified — messages silently arrive weaker or not at all."),
        "technical": ("TLS-RPT tells sending servers where to report encryption negotiation failures."),
        "action": ("Publish a TLS-RPT record pointing at a mailbox or reporting service you review."),
        "owner": "IT or email administrator",
        "effort": "1–2 hours",
        "timeline": "31–60 days",
        "verification": "_smtp._tls.<domain> returns a v=TLSRPTv1 record with a reporting destination.",
    },
    "Certificate policy": {
        "title": "Certificate issuance not restricted",
        "impact": ("Any certificate authority can issue a certificate for your domain, increasing "
                   "the risk of convincing impostor websites or intercept proxies."),
        "technical": ("CAA records list which certificate authorities may issue certificates for your domain."),
        "action": ("Publish a CAA issue rule naming your certificate authority of choice."),
        "owner": "IT or DNS administrator",
        "effort": "30–60 minutes",
        "timeline": "8–30 days",
        "verification": "A CAA query for the exact domain returns an issue rule.",
    },
}

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def validate_rows(rows: list) -> list:
    """Normalize measured indicator rows into the only shape the report may ever
    render: known indicators, one row each, numeric value clamped to [0, max].
    Unknown titles, non-dict rows, duplicates and malformed numerics are dropped —
    a malformed snapshot degrades to fewer honest rows, never to a crash or a lie."""
    out = []
    seen = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        title = row.get("title", "")
        if title not in FINDING_TEXT or title in seen:
            continue
        seen.add(title)
        try:
            maximum = float(row.get("max", 0) or 0)
            value = float(row.get("value", 0) or 0)
        except (TypeError, ValueError):
            continue
        if maximum <= 0:
            continue
        value = max(0.0, min(value, maximum))
        out.append({"title": title, "value": value, "max": maximum,
                    "status": str(row.get("status", ""))[:200]})
    return out


def score_from_rows(rows: list) -> float:
    """The authoritative score — always recomputed from the rows, never trusted."""
    return sum(r["value"] for r in rows)


def findings_from_rows(rows: list) -> list:
    """Deterministic findings from measured indicator rows. A row at full credit
    yields no finding. Partial credit yields a partial-severity finding."""
    out = []
    idx = 0
    for row in rows:
        title = row.get("title", "")
        if title not in FINDING_TEXT:
            continue
        value = row.get("value", 0)
        maximum = row.get("max", 0)
        if maximum <= 0 or value >= maximum:
            continue
        severity = SEVERITY_ABSENT[title] if value == 0 else SEVERITY_PARTIAL[title]
        idx += 1
        text = FINDING_TEXT[title]
        out.append({
            "id": "F-%02d" % idx,
            "indicator": title,
            "title": text["title"],
            "category": INDICATOR_CATEGORY[title],
            "severity": severity,
            "evidence": "Measured: %s — %d of %d points (%s)" % (
                title, value, maximum, row.get("status", "not confirmed")),
            "impact": text["impact"],
            "technical": text["technical"],
            "action": text["action"],
            "owner": text["owner"],
            "effort": text["effort"],
            "timeline": text["timeline"],
            "verification": text["verification"],
            "points_recoverable": maximum - value,
        })
    out.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), -f["points_recoverable"]))
    # renumber after sorting so IDs read in priority order
    for i, f in enumerate(out, 1):
        f["id"] = "F-%02d" % i
    return out


def projections(findings: list, current_score: float) -> list:
    """Deterministic conditional projections: each finding's corrective action would
    earn exactly its recoverable points IF fully implemented and verified. Labeled
    illustrative in the rendered output — never a guarantee."""
    out = []
    cumulative = max(0.0, min(100.0, float(current_score or 0)))
    for f in findings:
        gain = max(0.0, min(float(f["points_recoverable"] or 0), 100.0 - cumulative))
        out.append({
            "finding_id": f["id"],
            "title": f["title"],
            "gain": gain,
            "cumulative_after": min(100.0, cumulative + gain),
        })
        cumulative += gain
    return out


def grade_for(score: float) -> str:
    """Letter grade per the v1.0 methodology bands."""
    if score >= 90:
        return "A"
    if score >= 80:
        return "B+"
    if score >= 70:
        return "B"
    if score >= 60:
        return "C+"
    if score >= 50:
        return "C"
    if score >= 35:
        return "D"
    return "F"
