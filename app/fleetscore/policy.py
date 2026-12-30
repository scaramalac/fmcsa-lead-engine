"""A single, consented business domain. Read only published policy signals via a fixed resolver."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from datetime import datetime, timezone

import httpx

# See PUBLIC_SUFFIX_LICENSE.md. Only ASCII domain rules are supported by this version.
ICANN, PRIVATE = (frozenset(s.split()) for s in json.loads(
    Path(__file__).with_name("psl.json").read_text(encoding="utf-8")))
EXCLUDED = frozenset("""example.com example.net example.org gmail.com googlemail.com
hotmail.com outlook.com live.com msn.com yahoo.com aol.com icloud.com proton.me
protonmail.com localhost local test alt home onion arpa invalid internal example lan""".split())
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
RESOLVER = "https://dns.google/resolve"


class Incomplete(Exception):
    """No reliable fresh score can be assigned."""


def domain_name(raw: str) -> str:
    if not isinstance(raw, str) or not raw.isascii() or len(raw) > 251:
        raise ValueError
    name = raw.strip().lower().removeprefix("www.").removesuffix(".")
    labels = name.split(".")
    if len(name) > 242 or any(not LABEL.fullmatch(s) or s.startswith("xn--") for s in labels):
        raise ValueError
    suffix = 0
    for i in range(1, len(labels)+1):
        candidate = ".".join(labels[-i:])
        star = "*." + ".".join(labels[-i+1:]) if i > 1 else ""
        if candidate in EXCLUDED or candidate in PRIVATE or star in PRIVATE:
            raise ValueError
        if "!" + candidate in ICANN:
            suffix = i-1
            break
        if candidate in ICANN or star in ICANN:
            suffix = i
    if not suffix or len(labels) != suffix+1:
        raise ValueError
    return name


async def read_policy(client, name, kind, *, optional=False):
    # Do not contact the submitted website. No asset discovery, IP inventory or arbitrary URLs.
    async with client.stream("GET", RESOLVER, params={
        "name": name, "type": kind, "edns_client_subnet": "0.0.0.0/0"
    }) as response:
        if response.status_code != 200:
            raise Incomplete
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > 131072:
                raise Incomplete
    data = json.loads(buf)
    queries = data.get("Question")
    if not isinstance(queries, list) or len(queries) != 1:
        raise Incomplete
    q = queries[0]
    if (q.get("type") != kind or q["name"].lower().rstrip(".") != name or
            data.get("TC") or type(data.get("Status")) is not int):
        raise Incomplete
    records = data.get("Answer", [])
    if not isinstance(records, list):
        raise Incomplete
    if optional and data["Status"] == 3 and not records:
        return []
    if data["Status"] != 0:
        raise Incomplete
    if not all(r["type"] == kind and r["name"].lower().rstrip(".") == name
               and isinstance(r["data"], str) and r["data"].strip() for r in records):
        raise Incomplete  # includes aliases and incomplete answers
    if kind == 6:
        if len(records) != 1 or type(data.get("AD")) is not bool:
            raise Incomplete
        return data["AD"]   # discard all authority details
    if kind == 16:
        return [re.sub(r'"\s*"', '', r["data"]).strip('"').strip() for r in records]
    return [r["data"].strip() for r in records]


def unique(items, pattern):
    matched = [x for x in items if re.match(pattern, x)]
    if len(matched) > 1:
        return None, "Multiple markers"
    return (matched[0], "") if matched else (None, "Not observed")


def tag(record, key):
    tags = [s.partition("=") for s in record.split(";")]
    matches = [v.strip() for k, sep, v in tags if sep and k.strip().lower() == key]
    return matches[0] if len(matches) == 1 else ""


def calculate(*, signed, spf, dmarc, sts, tls, caa):
    """Version 2.0. Score publication markers, never claim full RFC validation."""
    dm, ds = unique(dmarc, r"v\s*=\s*DMARC1(?:\s*;|$)")
    dv = 0
    if dm:
        dv, ds = {"reject": (35, "Reject requested"), "quarantine": (30, "Quarantine requested"),
                  "none": (10, "Monitoring only")}.get(tag(dm, "p").lower(), (0, "Policy unclear"))
    sender, ss = unique(spf, r"(?i)v=spf1(?:\s|$)")
    sv = 0
    if sender:
        terms = sender.lower().split()[1:]
        directives = [p for p in terms if re.fullmatch("[?+~-]?all", p)]
        if len(directives) > 1 or not terms:
            ss = "Policy unclear"
        elif directives in (["all"], ["+all"]):
            ss = "Unrestricted marker"
        elif directives == ["-all"]:
            sv, ss = 25, "Hard fail published"
        elif directives == ["~all"]:
            sv, ss = 20, "Soft fail published"
        else:
            sv, ss = 10, "Other sender policy"
    st, sm = unique(sts, r"v=STSv1(?:\s*;|$)")
    ms = bool(st and re.fullmatch(r"[A-Za-z0-9]{1,32}", tag(st, "id")))
    tr, tm = unique(tls, r"v=TLSRPTv1(?:\s*;|$)")
    ts = bool(tr and re.match(r"(mailto:[^@\s,]+@[^@\s,]+|https://[^\s,]+)", tag(tr, "rua"), re.I))
    # Never return any reporting destination or raw record.
    cr = any(re.match(r'^\d{1,3}\s+"?issue"?\s+\S', v, re.I) for v in caa)
    values = [
        ("DMARC", dv, 35, ds), ("SPF", sv, 25, ss),
        ("DNSSEC", 10*int(signed), 10, "Authenticated response" if signed else "Not confirmed"),
        ("MTA-STS", 10*ms, 10, "Policy ID published" if ms else sm or "Policy ID unclear"),
        ("TLS reporting", 10*ts, 10, "Reporting marker" if ts else tm or "Destination unclear"),
        ("Certificate policy", 10*cr, 10, "Issue rule published" if cr else "No issue rule observed")
    ]
    return [{"title": k, "value": v, "max": m, "status": s} for k,v,m,s in values]


async def score(domain):
    name = domain_name(domain)
    try:
        async with asyncio.timeout(12):
            async with httpx.AsyncClient(timeout=5.5, follow_redirects=False, trust_env=False) as client:
                signed = await read_policy(client, name, 6)
                results = await asyncio.gather(
                    read_policy(client, name, 16),
                    read_policy(client, "_dmarc."+name, 16, optional=True),
                    read_policy(client, "_mta-sts."+name, 16, optional=True),
                    read_policy(client, "_smtp._tls."+name, 16, optional=True),
                    read_policy(client, name, 257), return_exceptions=True)
                if any(isinstance(x, BaseException) for x in results):
                    raise Incomplete
        rows = calculate(signed=signed, **dict(zip(["spf","dmarc","sts","tls","caa"], results, strict=True)))
        return dict(domain=name, time=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                    all=rows, score=sum(r["value"] for r in rows), method="2.0")
    except Exception:
        raise Incomplete from None
