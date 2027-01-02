"""Section 6: deliverability monitoring — SPF/DKIM/DMARC daily checks, seed tests, A/B stats."""
import json, sqlite3, struct, socket
from datetime import datetime, timezone

def now_iso() -> str:
    from app.clock import now_iso as _clock_now_iso
    return _clock_now_iso()

def dns_txt(name: str) -> list[str]:
    """Minimal DNS TXT query, no dependencies."""
    try:
        tid = 0x1234
        flags = 0x0100
        q = struct.pack(">HHHHHH", tid, flags, 1, 0, 0, 0)
        for part in name.split("."):
            q += bytes([len(part)]) + part.encode()
        q += b"\x00" + struct.pack(">HH", 16, 1)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(5)
        s.sendto(q, ("8.8.8.8", 53))
        data, _ = s.recvfrom(4096)
        s.close()
        out, i = [], 12
        while data[i] != 0:
            i += data[i] + 1
        i += 5
        for _ in range(struct.unpack(">H", data[6:8])[0]):
            while data[i] != 0:
                ln = data[i]
                if ln >= 0xC0:
                    i += 2
                    break
                i += ln + 1
            else:
                i += 1
            rtype, rdlen = struct.unpack(">HxxxxH", data[i:i+8])[0], struct.unpack(">H", data[i+8:i+10])[0]
            rdata = data[i+10:i+10+rdlen]
            if rtype == 16:
                pos = 0
                while pos < len(rdata):
                    sl = rdata[pos]
                    out.append(rdata[pos+1:pos+1+sl].decode(errors="replace"))
                    pos += 1 + sl
            i += 10 + rdlen
        return out
    except Exception:
        return []

def ses_dkim_tokens(domain: str) -> list[str]:
    """Fetch the domain's ACTUAL DKIM selectors from the SES identity API (spec phase 8:
    never rely on generic selector assumptions). Empty list when API unavailable."""
    try:
        import boto3
        client = boto3.client("sesv2", region_name="us-east-2")
        resp = client.get_email_identity(EmailIdentity=domain)
        tokens = ((resp.get("DkimAttributes") or {}).get("Tokens")) or []
        return [t for t in tokens if t]
    except Exception:
        return []


def check_domain_auth(domain: str) -> dict:
    """SPF, DKIM (real SES selectors when the API is reachable), DMARC status for a domain."""
    res = {"domain": domain, "spf": None, "dkim": None, "dmarc": None, "checked_at": now_iso()}
    for txt in dns_txt(domain):
        if txt.startswith("v=spf1"):
            res["spf"] = "pass" if "include:amazonses.com" in txt else "weak: missing amazonses include"
    if res["spf"] is None:
        res["spf"] = "missing"
    for txt in dns_txt("_dmarc." + domain):
        if txt.startswith("v=DMARC1"):
            # independent-audit: a record merely STARTING with v=DMARC1 is not a valid policy —
            # "p=invalid" (or missing p entirely) passed as healthy. validate the policy tag.
            import re as _re
            pm = _re.search(r"(?:^|;)\s*p\s*=\s*(none|quarantine|reject)", txt, _re.I)
            res["dmarc"] = "pass" if pm else "invalid"
    if res["dmarc"] is None:
        res["dmarc"] = "missing"
    real_tokens = ses_dkim_tokens(domain)
    if real_tokens:
        # authoritative: check the exact selectors SES expects for this domain AND that each
        # CNAME actually targets the SES DKIM endpoint for that token. record PRESENCE alone
        # proves nothing — a wrong target or unrelated TXT passes no authentication (dec23 audit).
        missing, wrong = [], []
        for tok in real_tokens:
            expected = f"{tok}.dkim.amazonses.com"
            cnames = [c.rstrip(".").lower() for c in dns_cname(f"{tok}._domainkey.{domain}")]
            if expected in cnames:
                continue
            if cnames:
                wrong.append(tok)
            else:
                missing.append(tok)
        if not missing and not wrong:
            res["dkim"] = "pass"
        elif wrong:
            res["dkim"] = "fail: wrong CNAME target for selectors: " + ",".join(wrong[:2])
        else:
            res["dkim"] = "missing selectors: " + ",".join(missing[:2])
        res["dkim_source"] = "ses-api"
    else:
        # no authoritative selector evidence — a guessed selector hitting a TXT record is NOT
        # proof of SES DKIM configuration (it can be a google/workspace key or anything else).
        # honest states: unverified, never pass. (dec23 audit: record-presence passes removed)
        res["dkim"] = "unverified (SES API unavailable — no authoritative selector list)"
        res["dkim_source"] = "unavailable"
    return res


def dns_cname(name: str) -> list[str]:
    try:
        import dns.resolver
        answers = dns.resolver.resolve(name, "CNAME")
        return [str(r.target) for r in answers]
    except Exception:
        return []

def ensure_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS domain_auth_checks(
        id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT, spf TEXT, dkim TEXT, dmarc TEXT, checked_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS seed_results(
        id INTEGER PRIMARY KEY AUTOINCREMENT, seed_email TEXT, domain TEXT, sent_at TEXT,
        placement TEXT, checked_at TEXT, week TEXT)""")
    conn.commit()

def daily_auth_check(conn, fire_alert=None):
    """Check SPF/DKIM/DMARC for every sending domain; alert on failure. Returns report list."""
    ensure_tables(conn)
    # sender_accounts schema: sender_email + enabled (no domain/active/from_email columns —
    # the original queries below referenced a schema that never existed, which is why the
    # daily check silently produced zero rows since it was written).
    try:
        domains = [r[0] for r in conn.execute(
            "SELECT DISTINCT lower(substr(sender_email, instr(sender_email,'@')+1)) FROM sender_accounts WHERE enabled=1 AND sender_email LIKE '%@%'").fetchall()]
    except Exception:
        domains = []
    report = []
    for d in domains:
        if not d:
            continue
        r = check_domain_auth(d)
        conn.execute("INSERT INTO domain_auth_checks(domain,spf,dkim,dmarc,checked_at) VALUES(?,?,?,?,?)",
                     (d, r["spf"], r["dkim"], r["dmarc"], r["checked_at"]))
        # google-workspace sender domains legitimately have no amazonses include — they
        # never send through SES. only SES-identity domains are held to that bar.
        is_ses_domain = bool(ses_dkim_tokens(d))
        # independent-audit: DKIM health must be actionable — the wrong-target failure was
        # recorded in the report but never surfaced in `problems`, so the daily check alerted
        # nothing while every email failed authentication.
        keys = ("spf", "dkim", "dmarc") if is_ses_domain else ("dmarc",)
        problems = [f"{k}={r[k]}" for k in keys if r[k] != "pass" and r[k]]
        r["problems"] = problems
        if problems and fire_alert:
            try:
                from app.ses import ses_settings
                fire_alert(conn, ses_settings(conn), "domain_auth_failure", f"domain-auth-{d}",
                           f"DNS auth failure for {d}: {', '.join(problems)}")
            except Exception:
                pass
        report.append(r)
    conn.commit()
    return report

def ab_stats(conn) -> list[dict]:
    """A/B results per template + subject with sample size; no winner label under 200 sends."""
    rows = conn.execute("""
        SELECT template_id, subject, COUNT(*) sends,
          SUM(CASE WHEN opened_at IS NOT NULL THEN 1 ELSE 0 END) opens,
          SUM(CASE WHEN replied_at IS NOT NULL AND coalesce(bot_open,0)=0 THEN 1 ELSE 0 END) replies,
          SUM(CASE WHEN bounced_at IS NOT NULL THEN 1 ELSE 0 END) bounces
        FROM sent_messages GROUP BY template_id, subject ORDER BY sends DESC
    """).fetchall()
    out = []
    for tid, subject, sends, opens, replies, bounces in rows:
        out.append({
            "template_id": tid, "subject": (subject or "")[:80], "sends": sends,
            "open_rate": round(opens / sends * 100, 1) if sends else 0,
            "reply_rate": round(replies / sends * 100, 1) if sends else 0,
            "bounce_rate": round(bounces / sends * 100, 1) if sends else 0,
            "significant": sends >= 200,
        })
    for r in out:
        r["label"] = None
    sig = [r for r in out if r["significant"] and r["sends"] >= 200]
    if sig:
        best = max(sig, key=lambda r: r["reply_rate"])
        if best["reply_rate"] > 0:
            best["label"] = "leader"
    return out
