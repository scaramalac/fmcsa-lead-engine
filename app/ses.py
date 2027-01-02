"""AWS SES sending integration.

AWS credentials are read from the process environment only. This module stores
non-secret sender settings in the durable outreach database and keeps SES webhook
events locally for bounce/complaint suppression.
"""
from __future__ import annotations

import asyncio
import sys
import base64
import html
import imaplib
import json
import os
import random
import re
import secrets
import smtplib
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
import logging
_log = logging.getLogger("fmcsa.ses")
from email import message_from_bytes
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, Form
from fastapi.responses import HTMLResponse

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError
except Exception:  # pragma: no cover - dependency may be absent in minimal dev envs
    boto3 = None
    Config = None
    BotoCoreError = ClientError = Exception

from app.outreach import FMCSA_DB_PATH, connect, now_iso, render_text, rows, spintax


def _fmcsa_path_str() -> str:
    """env override read at call time — test isolation; production never sets it."""
    return os.environ.get("FMCSA_DB_PATH") or str(FMCSA_DB_PATH)

router = APIRouter()

SETTING_KEYS = {
    "cyber_cta_origin", "cyber_cta_enabled",
    "region",
    "sender_name",
    "sender_email",
    "reply_to",
    "postal_address",
    "primary_admin",
    "test_recipient",
    "daily_limit",
    "webhook_token",
    "configuration_set",
    "sqs_queue_url",
    "provider",
    "smtp_username",
    "public_base_url",
    "send_window_start",
    "send_window_end",
    "send_weekdays_only",
    "imap_enabled",
    "sending_paused",
    "hold_first_touches",
    "hold_followups",
    "spintax_enabled",
    "auto_queue_enabled",
    "auto_queue_daily",
    "notify_email",
    "webhook_url",
    "ooo_pause_days",
    "ooo_max_days",
    "duplicate_window_days",
    "shared_address_threshold",
    "allowed_users",
    "no_re_prefix_states",
    "send_status_active",
    "send_status_pending",
    "send_status_withdrawn",
    "send_status_inactive",
    "send_status_revoked",
    "send_status_suspended",
    "send_status_discontinued",
    "send_status_cancelled",
    "send_status_unknown",
    "send_status_none",
    "send_status_other",
    "status_hold_active",
    "status_hold_pending",
    "status_hold_inactive",
    "status_hold_withdrawn",
    "status_hold_revoked",
    "status_hold_suspended",
    "status_hold_none",
    "status_hold_other",
    "aq_redistribute",
    "status_hold_cleared_active",
    "status_hold_cleared_pending",
    "status_hold_cleared_inactive",
    "status_hold_cleared_withdrawn",
    "status_hold_cleared_revoked",
    "status_hold_cleared_suspended",
    "status_hold_cleared_none",
    "status_hold_cleared_other",
    "first_touch_share",
    "sched_we_first_touch",
    "sched_we_followup",
    "sched_wd_first_touch",
    "sched_wd_followup",
    "sched_holidays",
    "qual_min_score",
    "max_weekly_per_lead",
    "qw_relevant_op", "qw_flatbed", "qw_owner_op", "qw_authority", "qw_equipment", "qw_geo", "qw_contact",
    "sched_mon_first_touch", "sched_mon_followup",
    "sched_tue_first_touch", "sched_tue_followup",
    "sched_wed_first_touch", "sched_wed_followup",
    "sched_thu_first_touch", "sched_thu_followup",
    "sched_fri_first_touch", "sched_fri_followup",
    "sched_sat_first_touch", "sched_sat_followup",
    "sched_sun_first_touch", "sched_sun_followup",
    "aq_share_active",
    "aq_share_pending",
    "aq_share_inactive",
    "aq_share_other",
    "aq_share_withdrawn",
    "aq_share_revoked",
    "aq_share_suspended",
    "aq_share_none",
    "probe_verification_enabled",
    "probe_service_url",
    "probe_service_secret",
    "seq_for_status_active",
    "seq_for_status_pending",
    "seq_for_status_inactive",
    "seq_for_status_revoked",
    "seq_for_status_withdrawn",
    "seq_for_status_none",
    "onboarding_sequence_id",
    "consult_remind24_template_id",
    "consult_remind1h_template_id",
    "seq_for_status_other",
    "switch_funnel_on_status_change",
    "alert_sms_number",
    "alert_email_enabled",
    "alert_sms_enabled",
    "excluded_states",
    "wa_strict_subjects",
    "seed_emails",
}

DEFAULT_SETTINGS = {
    "region": "us-east-2",
    "sender_name": "Stan",
    "sender_email": "",
    "reply_to": "",
    "postal_address": "[Add your postal address]",
    "test_recipient": "",
    "daily_limit": "20",
    "webhook_token": "",
    "configuration_set": "fmcsa-lead-engine",
    "sqs_queue_url": "",
    "provider": "ses",
    "smtp_username": "",
    "public_base_url": "",
    "send_window_start": "08:00",
    "send_window_end": "18:00",
    "send_weekdays_only": "1",
    "imap_enabled": "1",
    "sending_paused": "0",
    "spintax_enabled": "1",
    "ooo_pause_days": "10",
    "ooo_max_days": "30",
    "duplicate_window_days": "30",
    "no_re_prefix_states": "WA",
    "allowed_users": "stan@truckprovider.com",
    "send_status_active": "1",
    "send_status_pending": "1",
    "send_status_withdrawn": "1",
    "send_status_inactive": "1",
    "send_status_revoked": "1",
    "send_status_none": "1",
    "send_status_other": "1",
    "aq_share_active": "70",
    "aq_share_pending": "15",
    "aq_share_inactive": "10",
    "aq_share_other": "5",
    "seq_for_status_active": "",
    "seq_for_status_pending": "",
    "seq_for_status_inactive": "",
    "seq_for_status_revoked": "",
    "seq_for_status_withdrawn": "",
    "seq_for_status_none": "",
    "seq_for_status_other": "",
    "switch_funnel_on_status_change": "0",
    "alert_sms_number": "",
    "alert_email_enabled": "1",
    "alert_sms_enabled": "1",
    "excluded_states": "",
    "wa_strict_subjects": "1",
    "seed_emails": "",
    "shared_address_threshold": "3",
}


# workspace-overridable operational keys — identity/compliance settings (postal, sender
# identity) are NOT here on purpose: postal/signature already have their own dedicated
# per-workspace columns and resolution; operational tuning is what this overlay is for.
WORKSPACE_OVERRIDABLE_KEYS = frozenset({
    "send_window_start", "send_window_end", "send_weekdays_only",
    "daily_send_limit", "first_touch_share", "duplicate_window_days",
    "sched_mon_first_touch", "sched_mon_followup", "sched_tue_first_touch", "sched_tue_followup",
    "sched_wed_first_touch", "sched_wed_followup", "sched_thu_first_touch", "sched_thu_followup",
    "sched_fri_first_touch", "sched_fri_followup", "sched_sat_first_touch", "sched_sat_followup",
    "sched_sun_first_touch", "sched_sun_followup", "sched_we_first_touch", "sched_we_followup",
    "sched_holidays",
})


def ensure_workspace_settings_schema(conn) -> None:
    """Additive-only: per-workspace operational settings overrides. A row's presence IS the
    override — even an empty value is deliberate (e.g. empty window end = window disabled).
    Missing rows fall through to the global settings layer."""
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS workspace_settings(
            workspace_id INTEGER NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY(workspace_id, key)
        )""")
        conn.commit()
    except Exception:
        pass


def workspace_settings_map(conn, workspace_id) -> dict[str, str]:
    """Raw overrides for one workspace, allowlisted keys only."""
    if not workspace_id:
        return {}
    try:
        ensure_workspace_settings_schema(conn)
        rows_out = conn.execute(
            "SELECT key, value FROM workspace_settings WHERE workspace_id=?", (int(workspace_id),)
        ).fetchall()
        return {r["key"] if hasattr(r, "keys") else r[0]: (r["value"] if hasattr(r, "keys") else r[1])
                for r in rows_out if (r["key"] if hasattr(r, "keys") else r[0]) in WORKSPACE_OVERRIDABLE_KEYS}
    except Exception:
        return {}


def ses_settings_ws(conn, workspace_id) -> dict[str, str]:
    """Effective settings for one workspace: global layer overlaid with that workspace's
    overrides. Resolution order: workspace row present (even empty) wins; otherwise global."""
    base = ses_settings(conn)
    overlay = workspace_settings_map(conn, workspace_id)
    if overlay:
        base.update(overlay)
    return base


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row:
            return row["value"]
    except Exception:
        pass
    return DEFAULT_SETTINGS.get(key, default) or default


def _fernet():
    import os
    key = os.environ.get("SENDER_SECRET_KEY") or ""
    if not key:
        return None
    try:
        from cryptography.fernet import Fernet
        return Fernet(key.encode() if isinstance(key, str) else key)
    except Exception:
        return None


def enc_password(pw: str) -> str:
    pw = pw or ""
    if not pw or pw.startswith("fernet:"):
        return pw
    f = _fernet()
    if not f:
        return pw
    return "fernet:" + f.encrypt(pw.encode()).decode()


def dec_password(pw: str) -> str:
    pw = pw or ""
    if not pw.startswith("fernet:"):
        return pw
    f = _fernet()
    if not f:
        return ""
    try:
        return f.decrypt(pw[len("fernet:"):].encode()).decode()
    except Exception:
        return ""




def _reg_clock(conn) -> None:
    try:
        from app.clock import register_clock
        register_clock(conn)
    except Exception:
        pass


def ses_settings(conn: sqlite3.Connection | None = None) -> dict[str, str]:
    own = conn is None
    conn = conn or connect()
    try:
        data = {key: get_setting(conn, key) for key in sorted(SETTING_KEYS)}
        data["aws_credentials_configured"] = bool(os.environ.get("AWS_ACCESS_KEY_ID") and os.environ.get("AWS_SECRET_ACCESS_KEY"))
        data["google_credentials_configured"] = bool(os.environ.get("GOOGLE_WORKSPACE_APP_PASSWORD"))
        return data
    finally:
        if own:
            conn.close()


def save_settings(payload: dict[str, Any]) -> dict[str, str]:
    conn = connect()
    try:
        ts = now_iso()
        for key in SETTING_KEYS:
            if key in payload:
                # P02 item 2: an explicitly configured numeric zero must persist as "0" —
                # the blanket `or ""` coercion erased the difference between missing and zero.
                _raw_v = payload.get(key)
                if isinstance(_raw_v, (int, float)) and not isinstance(_raw_v, bool) and _raw_v == 0:
                    _sval = "0"
                else:
                    _sval = str(_raw_v or "").strip()
                conn.execute(
                    "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (key, _sval, ts),
                )
                # operator clearing a reputation hold -> stamp the regime floor so the health
                # monitor measures only the post-clear sending regime, not the legacy tail
                if key.startswith("status_hold_") and not str(payload.get(key) or "").strip():
                    status_key = key[len("status_hold_"):]
                    conn.execute(
                        "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        ("status_hold_cleared_" + status_key, ts, ts),
                    )
                    # dec23 audit 1C: restore ONLY the follow-ups THIS hold verifiably deferred,
                    # each to its own original due date — never a date-range guess that would
                    # clobber independent operator/carrier reminders sitting 12-15 days out.
                    try:
                        conn.execute(
                            """CREATE TABLE IF NOT EXISTS hold_deferrals(
                               id INTEGER PRIMARY KEY AUTOINCREMENT, hold_key TEXT NOT NULL,
                               dot_number TEXT NOT NULL, queue_id INTEGER,
                               original_next_follow_up TEXT NOT NULL DEFAULT '',
                               created_at TEXT NOT NULL, restored_at TEXT)"""
                        )
                        for _hd in conn.execute(
                            "SELECT id, dot_number, original_next_follow_up FROM hold_deferrals WHERE hold_key=? AND restored_at IS NULL",
                            (status_key,),
                        ).fetchall():
                            _restore_to = (_hd["original_next_follow_up"] or "")[:10] or ts[:10]
                            if _restore_to < ts[:10]:
                                _restore_to = ts[:10]  # overdue anyway — due now, not retroactively
                            conn.execute(
                                "UPDATE outreach_leads SET next_follow_up=?,updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')",
                                (_restore_to, ts, _hd["dot_number"]),
                            )
                            conn.execute("UPDATE hold_deferrals SET restored_at=? WHERE id=?", (ts, _hd["id"]))
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            ("", "hold_released", "system", f"operator cleared {status_key} hold — recorded deferrals restored to original due dates", ts),
                        )
                        conn.commit()
                    except Exception as _unpark_exc:
                        print(f"HOLD-UNPARK ERROR {status_key}: {_unpark_exc}", flush=True)
        conn.commit()
        return ses_settings(conn)
    finally:
        conn.close()


def ses_client(settings: dict[str, str]):
    if boto3 is None:
        raise HTTPException(status_code=503, detail="boto3 is not installed")
    if not os.environ.get("AWS_ACCESS_KEY_ID") or not os.environ.get("AWS_SECRET_ACCESS_KEY"):
        raise HTTPException(status_code=400, detail="AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are not configured in the app environment")
    kwargs = {"region_name": settings.get("region") or "us-east-1"}
    if Config is not None:
        kwargs["config"] = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
    return boto3.client("sesv2", **kwargs)


def clean_aws_error(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        return f"{err.get('Code', 'AWS error')}: {err.get('Message', 'request failed')}"
    return str(exc)


def require_sender(settings: dict[str, str]) -> None:
    if not settings.get("sender_email"):
        raise HTTPException(status_code=400, detail="Sender email is not configured")
    if not settings.get("postal_address") or "[Add your postal address]" in settings.get("postal_address", ""):
        raise HTTPException(status_code=400, detail="Postal address must be configured before live sending")




def db_write_retry(fn, attempts: int = 3, base_delay: float = 0.7):
    """Run a write block with retry on sqlite lock contention — tracking endpoints
    were losing open/click events when send batches held the write lock. Backoff is
    jittered so concurrent callers don't retry in lockstep and re-collide."""
    import time as _time
    import random as _rnd
    last = None
    for i in range(attempts):
        try:
            return fn()
        except sqlite3.OperationalError as e:
            last = e
            if "locked" not in str(e).lower():
                raise
            _time.sleep(base_delay * (i + 1) * (0.5 + _rnd.random()))
    raise last


def ensure_fmcsa_attached(conn: sqlite3.Connection) -> bool:
    """ATTACH fmcsa db unless already attached on this connection — bare ATTACH throws
    'database fmcsa is already in use' and silently killed the status-health check."""
    if not os.path.exists(_fmcsa_path_str()):
        return False
    try:
        names = {r[1] for r in conn.execute("PRAGMA database_list").fetchall()}
    except Exception:
        names = set()
    if "fmcsa" in names:
        return True
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (_fmcsa_path_str(),))
        return True
    except sqlite3.OperationalError as e:
        return "already in use" in str(e).lower()


_mx_cache: dict[str, bool] = {}


def recipient_valid(email: str) -> bool:
    if not re.match(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$", email or ""):
        return False
    domain = email.rsplit("@", 1)[-1].lower()
    if domain in _mx_cache:
        return _mx_cache[domain]
    ok = True
    try:
        import subprocess
        mx = subprocess.run(["dig", "+short", "+time=3", "+tries=1", "MX", domain], capture_output=True, text=True, timeout=6).stdout.strip()
        if mx and "communications error" not in mx.lower():
            ok = True
        else:
            a_rec = subprocess.run(["dig", "+short", "+time=3", "+tries=1", "A", domain], capture_output=True, text=True, timeout=6).stdout.strip()
            ok = bool(a_rec) and "communications error" not in a_rec.lower()
    except Exception:
        ok = True
    _mx_cache[domain] = ok
    return ok


def email_provider(settings: dict[str, str]) -> str:
    return (settings.get("provider") or "ses").strip().lower()


def mail_client(settings: dict[str, str]):
    provider = email_provider(settings)
    if provider in {"gmail", "google", "google_workspace", "workspace"}:
        if not os.environ.get("GOOGLE_WORKSPACE_APP_PASSWORD"):
            raise HTTPException(status_code=400, detail="GOOGLE_WORKSPACE_APP_PASSWORD is not configured in the app environment")
        return None
    return ses_client(settings)


def rewrite_links_for_click_tracking(html_body: str, click_base: str, skip_url: str = "", skip_prefixes: tuple[str, ...] = ()) -> str:
    if not click_base:
        return html_body  # no tracking endpoint — bare links must pass through untouched,
        # never rewritten into dead '?u=' redirects (latent defect pinned by test)
    def rewrite(match: re.Match) -> str:
        url = match.group(2)
        if not url.startswith("http") or (skip_url and url.startswith(skip_url.rsplit("/api/", 1)[0]) and "/api/unsub/" in url):
            return match.group(0)
        # typed program links (score/book) are excluded from generic click tracking —
        # direct stable destinations, no wrapping, no redirection through another site
        if any(url.startswith(p) for p in skip_prefixes if p):
            return match.group(0)
        encoded = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return f'{match.group(1)}href="{click_base}?u={encoded}"'
    return re.sub(r'(<a\s[^>]*?)href="([^"]+)"', rewrite, html_body)


def apply_compliance_footer(body: str, settings: dict[str, str], unsubscribe_url: str = "", postal_override: str = "", signature_override: str = "") -> str:
    """Idempotently append signature + postal address + unsubscribe link. Applied before
    sending so the stored copy matches the wire version. postal_override/signature_override
    carry the workspace-specific identity when the sending account belongs to a configured
    workspace — the signature goes BEFORE the compliance block, as the sign-off of the
    message itself."""
    sig = (signature_override or "").strip()
    if sig and sig not in body:
        body = body.rstrip() + "\n\n" + sig
    addr = (postal_override or settings.get("postal_address") or "").strip()
    if addr and "[Add your postal address]" not in addr and addr not in body:
        body = body.rstrip() + "\n\n" + addr
    if unsubscribe_url:
        if "{{unsubscribe_url}}" in body:
            body = body.replace("{{unsubscribe_url}}", unsubscribe_url)
        elif unsubscribe_url not in body:
            body = body.rstrip() + "\n\nUnsubscribe: " + unsubscribe_url
    return body


def workspace_postal_for_account(conn: sqlite3.Connection, account_dict: dict | None) -> str:
    """CAN-SPAM postal identity must be the BUSINESS the mail is from, not a global default:
    resolve the sender account's workspace postal override; empty means use global fallback."""
    if not account_dict:
        return ""
    wid = account_dict.get("workspace_id")
    if not wid:
        return ""
    try:
        from app.workspaces import workspace_postal
        return workspace_postal(conn, int(wid))
    except Exception:
        return ""


def workspace_signature_for_account(conn, account_dict: dict | None) -> str:
    """The sign-off identity of the BUSINESS the mail is from — resolve the sender account's
    workspace signature block; empty means no signature appended (never a foreign one)."""
    if not account_dict:
        return ""
    wid = account_dict.get("workspace_id")
    if not wid:
        return ""
    try:
        from app.workspaces import workspace_signature
        return workspace_signature(conn, int(wid))
    except Exception:
        return ""


class SuppressedRecipient(Exception):
    """Raised when send_email is asked to send to a suppressed address."""


TYPO_DOMAINS = {
    "gmial.com", "gamil.com", "gmal.com", "gmail.con", "gmail.co", "gmail.cm", "gmail.om",
    "gnail.com", "gmailc.com", "gmaill.com", "gimail.com", "gmaol.com", "gmai.com",
    "hotmal.com", "hotmial.com", "hotmail.con", "hotmail.co", "hotmil.com", "hotmaill.com", "htmail.com",
    "yaho.com", "yahooo.com", "yahoo.con", "yahoo.co", "yahho.com", "yhoo.com", "yahoomail.com",
    "outlok.com", "outloook.com", "outlook.con", "outlook.co", "outllok.com",
    "iclod.com", "icloud.con", "icloud.co", "icoud.com", "icould.com",
    "aol.con", "aol.co", "aoll.com",
}


ROLE_ADDRESSES = {
    "info", "office", "admin", "administrator", "contact", "support", "sales", "dispatch",
    "mail", "email", "hello", "help", "service", "billing", "abuse", "postmaster", "webmaster",
    "noreply", "no-reply", "donotreply", "do-not-reply", "owner", "manager", "hr", "jobs",
    "safety", "compliance", "accounting", "recruiting", "operations", "team", "inbox",
    "infos", "inquiries", "customerservice", "customer-service", "customersupport", "main",
    "central", "reception", "frontdesk", "front-desk", "corporate", "general",
    "fulfillment", "fulfillmentteam", "traffic", "terminal", "warehouse", "fleet",
    "ftl", "ltl", "loads", "load", "freight", "shipping",
}


def domain_dead_no_mx(conn: sqlite3.Connection, domain: str) -> bool:
    """True only when the domain is definitively dead for email: no MX record AND no A/AAAA.
    DNS timeouts/errors return False (never suppress on infra hiccups). Results cached 7 days."""
    domain = (domain or "").strip().lower()
    if not domain:
        return False
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS mx_cache(domain TEXT PRIMARY KEY, dead INTEGER NOT NULL DEFAULT 0, checked_at TEXT NOT NULL)")
        row = conn.execute("SELECT dead, checked_at FROM mx_cache WHERE domain=?", (domain,)).fetchone()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        if row and row["checked_at"] and row["checked_at"] > cutoff:
            return bool(row["dead"])
    except Exception:
        row = None
    dead = False
    try:
        import dns.resolver
        import dns.exception
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 4.0
        resolver.timeout = 2.0
        try:
            answers = resolver.resolve(domain, "MX")
            dead = len(list(answers)) == 0
            if not dead:
                pass
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            try:
                resolver.resolve(domain, "A")
                dead = False  # no MX but A exists — some MTAs fall back to A record delivery
            except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
                dead = True
    except Exception:
        return False  # any infra error — do not suppress
    try:
        conn.execute(
            "INSERT INTO mx_cache(domain,dead,checked_at) VALUES(?,?,?) ON CONFLICT(domain) DO UPDATE SET dead=excluded.dead,checked_at=excluded.checked_at",
            (domain, 1 if dead else 0, now_iso()),
        )
        conn.commit()
    except Exception:
        pass
    return dead


def _lead_quality_sql(alias: str = "l") -> str:
    """SQL predicate mirroring the in-loop role/typo deterministic-quality pre-filter. Production
    defect dec 30: engagement-score ordering surfaced role-addresses first (they dominate reply
    history), the in-loop filter then killed ~97% of every top-LIMIT batch — thousands of eligible
    leads sat below the cutoff while intake enrolled nothing. The filter must live in the query
    itself so ordering/LIMIT only ever see genuinely eligible leads."""
    roles = ",".join("'%s'" % r.replace("'", "") for r in sorted(ROLE_ADDRESSES))
    typos = ",".join("'%s'" % t.replace("'", "") for t in sorted(TYPO_DOMAINS))
    return ("AND lower(substr(trim({a}.email_address),1,instr(trim({a}.email_address),'@')-1)) NOT IN ({roles}) "
            "AND lower(substr(trim({a}.email_address),instr(trim({a}.email_address),'@')+1)) NOT IN ({typos})").format(a=alias, roles=roles, typos=typos)


def email_syntax_invalid(email: str) -> str:
    """Cheap structural validation — catches FMCSA data-entry garbage that can only bounce:
    whitespace anywhere, missing TLD, misplaced dots, placeholder literals. Deliberately
    permissive on RFC-special characters (&,+,etc) — those are legal and some carriers use them."""
    e = (email or "").strip()
    if not e:
        return "empty address"
    if e.lower() in ("none", "n/a", "na", "noemail", "no email", "unknown", "null"):
        return "placeholder value, not an email"
    if any(ch.isspace() for ch in e):
        return "whitespace in address (data-entry error)"
    if "@" not in e or e.count("@") != 1:
        return "malformed (no single @)"
    local, dom = e.split("@", 1)
    if not local:
        return "empty local part"
    if not dom or "." not in dom:
        return "domain has no TLD"
    if len(dom.rsplit(".", 1)[-1]) < 2 or not dom.rsplit(".", 1)[-1].isalpha():
        return "invalid TLD"
    if ".." in e:
        return "consecutive dots"
    if local.startswith(".") or local.endswith("."):
        return "local part starts/ends with dot"
    if dom.startswith(".") or dom.endswith(".") or dom.startswith("-"):
        return "malformed domain"
    atext = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'*+-/=?^_`{|}~.")
    if any(ch not in atext for ch in local):
        return "illegal character in local part"
    domchars = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")
    if any(ch not in domchars for ch in dom):
        return "illegal character in domain"
    return ""


_VERIFY_DOMAIN_LAST: dict[str, float] = {}


_PORT25_CACHE: dict[str, object] = {"ok": None, "at": 0.0}


def _port25_reachable() -> bool:
    """Outbound 25 is blocked on most cloud networks (incl. AWS Lightsail). Probe cheaply,
    cache the verdict for an hour, and when blocked never waste sender time on timeouts."""
    now_t = time.time()
    if _PORT25_CACHE["ok"] is not None and now_t - float(_PORT25_CACHE["at"]) < 3600:
        return bool(_PORT25_CACHE["ok"])
    import socket
    ok = False
    for host in ("gmail-smtp-in.l.google.com", "mta7.am0.yahoodns.net"):
        try:
            with socket.create_connection((host, 25), timeout=3.0):
                ok = True
                break
        except Exception:
            continue
    _PORT25_CACHE["ok"] = ok
    _PORT25_CACHE["at"] = now_t
    return ok


def ensure_verification_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS email_verification(
            email TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', checked_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS domain_catchall(
            domain TEXT PRIMARY KEY, catchall INTEGER NOT NULL DEFAULT 0, checked_at TEXT NOT NULL
        )"""
    )


def _mx_hosts(domain: str) -> list[str]:
    try:
        import dns.resolver
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 5.0
        resolver.timeout = 3.0
        answers = resolver.resolve(domain, "MX")
        hosts = sorted([(r.preference, str(r.exchange).rstrip(".")) for r in answers])
        return [h for _, h in hosts][:2]
    except Exception:
        return []


def _smtp_rcpt(mx_host: str, email: str, timeout: float = 9.0) -> tuple[int, str]:
    """Single RCPT probe. Returns (smtp_code, reply_text). 0 = connection/transport failure."""
    import smtplib as _smtplib
    try:
        with _smtplib.SMTP(mx_host, 25, timeout=timeout) as smtp:
            smtp.ehlo("portal.truck-provider.com")
            try:
                smtp.docmd("MAIL FROM:<verify@truck-provider.com>")
            except Exception:
                pass
            code, msg = smtp.docmd("RCPT TO:<" + email + ">")
            return int(code), (msg.decode("utf-8", "ignore") if isinstance(msg, bytes) else str(msg))[:200]
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"[:200]


def verify_mailbox(conn: sqlite3.Connection, email: str) -> str:
    """Free ZeroBounce-style verification via RCPT probing.
    Returns 'valid', 'invalid', 'catchall', or 'unknown'. Results cached:
    invalid 30d, valid/catchall 90d, unknown not cached. Never suppresses on uncertainty."""
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        return "invalid"
    ensure_verification_schema(conn)
    row = conn.execute("SELECT status, checked_at FROM email_verification WHERE email=?", (email,)).fetchone()
    if row:
        try:
            age_days = (datetime.now(timezone.utc) - datetime.fromisoformat(row["checked_at"].replace("Z", "+00:00") if row["checked_at"].endswith("Z") else row["checked_at"])).days
        except Exception:
            age_days = 999
        ttl = 30 if row["status"] == "invalid" else 90
        if age_days < ttl:
            return row["status"]
    if not _port25_reachable():
        return "unknown"  # probing impossible from this network — never block the send path
    dom = email.rsplit("@", 1)[-1]
    # per-domain probe spacing: hammering one MX with rapid RCPT probes is exactly what
    # address harvesters do — never probe the same domain twice within 10 seconds.
    now_t = time.time()
    last = _VERIFY_DOMAIN_LAST.get(dom, 0)
    if now_t - last < 10.0:
        return "unknown"
    _VERIFY_DOMAIN_LAST[dom] = now_t
    mx_hosts = _mx_hosts(dom)
    if not mx_hosts:
        return "unknown"  # MX validation elsewhere handles dead domains
    # catch-all detection cached per domain: probe a random impossible local-part once
    catchall = 0
    crow = conn.execute("SELECT catchall, checked_at FROM domain_catchall WHERE domain=?", (dom,)).fetchone()
    if crow:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(crow["checked_at"].replace("Z", "+00:00") if crow["checked_at"].endswith("Z") else crow["checked_at"])).days
        except Exception:
            age = 999
        if age < 90:
            catchall = int(crow["catchall"])
        else:
            crow = None
    status = "unknown"
    detail = ""
    if not crow:
        fake = "zz" + secrets.token_hex(8) + "@" + dom
        code, msg = _smtp_rcpt(mx_hosts[0], fake)
        catchall = 1 if code == 250 else 0
        try:
            conn.execute(
                "INSERT INTO domain_catchall(domain,catchall,checked_at) VALUES(?,?,?) ON CONFLICT(domain) DO UPDATE SET catchall=excluded.catchall,checked_at=excluded.checked_at",
                (dom, catchall, now_iso()),
            )
            conn.commit()
        except Exception:
            pass
        if code == 250:
            status = "catchall"
            detail = "domain accepts any recipient — verification impossible"
    if status == "unknown":
        for mx in mx_hosts:
            code, msg = _smtp_rcpt(mx, email)
            detail = f"{code} {msg}".strip()
            if code == 250:
                status = "valid"
                break
            if code in (550, 551, 553):
                status = "invalid"
                break
            if code == 0 and mx != mx_hosts[-1]:
                continue  # try next MX on connection failure
            # tempfail/ambiguous — leave unknown, do not cache hard
            break
    if status in ("valid", "invalid"):
        try:
            conn.execute(
                "INSERT INTO email_verification(email,status,detail,checked_at) VALUES(?,?,?,?) ON CONFLICT(email) DO UPDATE SET status=excluded.status,detail=excluded.detail,checked_at=excluded.checked_at",
                (email, status, detail[:300], now_iso()),
            )
            conn.commit()
        except Exception:
            pass
    elif status == "catchall":
        try:
            conn.execute(
                "INSERT INTO email_verification(email,status,detail,checked_at) VALUES(?,?,?,?) ON CONFLICT(email) DO UPDATE SET status=excluded.status,detail=excluded.detail,checked_at=excluded.checked_at",
                (email, status, detail[:300], now_iso()),
            )
            conn.commit()
        except Exception:
            pass
    return status


def migrate_domain_suppression_scope(conn: sqlite3.Connection) -> dict:
    """Release audit 2 — historical adaptation. Domains whose ONLY restriction was the removed
    note-based inference are converted to EXPLICIT review-marked domain rows, so they stay held
    for separate operator review instead of being silently reactivated. The rows are plainly
    labeled 'historical-inference-review' so an operator can confirm genuine organization-wide
    intent or delete the hold after review. Idempotent. This is a migration-time helper —
    it never runs implicitly."""
    report = {"domains_held_for_review": 0, "domains": []}
    try:
        rows_found = conn.execute(
            """
            SELECT DISTINCT lower(substr(fl.email_address, instr(fl.email_address,'@')+1)) dom
            FROM outreach_leads ol JOIN fmcsa.leads fl ON fl.dot_number = ol.dot_number
            WHERE ol.status='do_not_contact' AND coalesce(ol.notes,'') LIKE '%unsubscrib%'
              AND fl.email_address LIKE '%@%'
            """
        ).fetchall()
        ts = now_iso()
        for r in rows_found:
            dom = (r["dom"] or "").strip()
            if not dom or dom in FREE_MAILERS:
                continue
            existing = conn.execute(
                "SELECT 1 FROM blocklist WHERE kind='domain' AND lower(value)=? LIMIT 1", (dom,)
            ).fetchone()
            if existing:
                continue  # already explicitly held — nothing to do
            conn.execute(
                "INSERT INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
                (dom, "domain",
                 "historical-inference-review: domain-wide restriction was previously INFERRED from "
                 "another contact's free-text notes. held pending operator review — confirm explicit "
                 "organization-wide intent or remove this row.",
                 ts),
            )
            report["domains_held_for_review"] += 1
            report["domains"].append(dom)
        conn.commit()
    except Exception as e:
        report["error"] = str(e)[:200]
    return report


def recipient_is_suppressed(conn: sqlite3.Connection, email: str) -> str:
    """Central suppression check for EVERY send path. Fail-closed: any error means suppressed.
    Returns the suppression reason, or '' if clear."""
    email_l = (email or "").strip().lower()
    if not email_l or "@" not in email_l:
        return "invalid recipient"
    syn = email_syntax_invalid(email_l)
    if syn:
        return "invalid syntax: " + syn
    dom = email_l.rsplit("@", 1)[-1]
    try:
        variants = {email_l}
        if "+" in email_l.split("@")[0]:
            variants.add(email_l.split("@")[0].split("+")[0] + "@" + dom)
        marks = ",".join("?" * len(variants))
        r = conn.execute(
            f"SELECT reason FROM blocklist WHERE (kind='email' AND lower(value) IN ({marks})) OR (kind='domain' AND lower(value)=?) LIMIT 1",
            (*variants, dom),
        ).fetchone()
        if r:
            return "blocklist: " + (r["reason"] or "listed")
    except Exception as exc:
        print(f"CENTRAL SUPPRESSION ERROR blocklist (fail-closed): {exc}", file=sys.stderr)
        return "suppression check error"
    local = email_l.split("@")[0]
    if local in ROLE_ADDRESSES:
        return "role address (poor engagement, elevated complaint risk)"
    if dom in TYPO_DOMAINS:
        return "typo domain (invalid contact data — e.g. gmial.com for gmail.com)"
    try:
        if domain_dead_no_mx(conn, dom):
            return "dead domain (no MX or A record)"
    except Exception:
        pass
    try:
        vstatus = verify_mailbox(conn, email_l)
        if vstatus == "invalid":
            return "mailbox does not exist (SMTP verification)"
    except Exception:
        pass  # verification failure must never block a send
    try:
        r = conn.execute(
            "SELECT 1 FROM sent_messages WHERE lower(recipient)=? AND complained_at IS NOT NULL LIMIT 1",
            (email_l,),
        ).fetchone()
        if r:
            return "prior complaint"
    except Exception as exc:
        print(f"CENTRAL SUPPRESSION ERROR complaints (fail-closed): {exc}", file=sys.stderr)
        return "suppression check error"
    try:
        try:
            conn.execute("SELECT 1 FROM fmcsa.leads LIMIT 1")
        except Exception:
            ensure_fmcsa_attached(conn)
        leads = rows(conn, "SELECT dot_number, upper(coalesce(phy_state,'')) st FROM fmcsa.leads WHERE lower(email_address)=?", (email_l,))
        if leads:
            dots = [l["dot_number"] for l in leads]
            marks = ",".join("?" * len(dots))
            st = conn.execute(
                f"SELECT status FROM outreach_leads WHERE dot_number IN ({marks}) AND status IN ('do_not_contact','not_interested','unsubscribed') LIMIT 1",
                dots,
            ).fetchone()
            if st:
                return "lead status: " + st["status"]
            excl = {s.strip().upper() for s in get_setting(conn, "excluded_states", "").split(",") if s.strip()}
            if excl and any((l["st"] or "") in excl for l in leads):
                return "excluded state"
        # release audit 2: NO implicit domain inference — the old note-based rule
        # (another lead at this domain in do_not_contact with free-text notes mentioning
        # 'unsubscrib' ⇒ whole domain suppressed) is removed. organization-wide restriction
        # now requires an explicit kind='domain' blocklist row (checked above). historical
        # cases previously held only by the inference stay held through explicit review-marked
        # rows written by migrate_domain_suppression_scope() at migration time — never silently
        # reactivated, never newly inferred.
    except Exception as exc:
        print(f"CENTRAL SUPPRESSION ERROR leads (fail-closed): {exc}", file=sys.stderr)
        return "suppression check error"
    return ""


def store_wire_copy(conn: sqlite3.Connection, provider_message_id: str, recipient: str, subject: str, body: str, headers: dict[str, str]) -> None:
    import time as _time
    args = (provider_message_id or "", recipient, subject, body, json.dumps(headers or {}), now_iso())
    for attempt in range(3):
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS wire_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, provider_message_id TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', headers_json TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO wire_messages(provider_message_id,recipient,subject,body,headers_json,created_at) VALUES(?,?,?,?,?,?)",
                args,
            )
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc) and attempt < 2:
                _time.sleep(0.4 * (attempt + 1))
                continue
            print(f"WIRE COPY STORAGE ERROR: {exc}", file=sys.stderr)
            return
        except Exception as exc:
            print(f"WIRE COPY STORAGE ERROR: {exc}", file=sys.stderr)
            return



def complaint_rate_exceeded(conn: sqlite3.Connection) -> bool:
    """Gmail/Microsoft hard ceiling: complaint rate must stay under 0.3% (target <0.1%).
    Checked at send time; 0.3% or worse over the trailing 7 days halts sending automatically."""
    try:
        cutoff = (datetime.utcnow() - timedelta(days=7)).isoformat()
        row = conn.execute(
            "SELECT count(*) total, sum(case when complained_at IS NOT NULL then 1 else 0 end) comp FROM sent_messages WHERE created_at >= ? AND status='sent'",
            (cutoff,),
        ).fetchone()
        total = int((row["total"] if hasattr(row, "keys") else row[0]) or 0)
        comp = int((row["comp"] if hasattr(row, "keys") else row[1]) or 0)
        if total >= 100 and comp / max(total, 1) >= 0.003:
            return True
    except Exception as exc:
        print(f"complaint-rate check error (not blocking): {exc}", file=sys.stderr)
    return False


def send_email(client, settings: dict[str, str], recipient: str, subject: str, body: str, tracking_pixel_url: str = "", unsubscribe_url: str = "", account: dict[str, Any] | None = None, click_base: str = "", first_send: bool = False, extra_headers: dict[str, str] | None = None, enforce_suppression: bool = True) -> str:
    require_sender(settings)
    if enforce_suppression:
        conn_sup = connect()
        try:
            if complaint_rate_exceeded(conn_sup):
                conn_sup.close()
                raise SuppressedRecipient("complaint rate at/above 0.3% ceiling — sending auto-paused (provider bulk-sender rules)")
            reason = recipient_is_suppressed(conn_sup, recipient)
        finally:
            conn_sup.close()
        if reason:
            raise SuppressedRecipient(reason)
    sender_name = settings.get("sender_name") or "Stan"
    sender_email = settings["sender_email"]
    reply_to = settings.get("reply_to") or ""
    username = (settings.get("smtp_username") or settings["sender_email"]).strip()
    password = os.environ.get("GOOGLE_WORKSPACE_APP_PASSWORD", "").replace(" ", "")
    if account:
        sender_email = account["sender_email"]
        sender_name = account["sender_name"] or sender_name
        username = (account["smtp_username"] or account["sender_email"]).strip()
        password = dec_password(account["app_password"] or "").replace(" ", "")
        reply_to = account["reply_to"] or reply_to
    _postal_ovr = ""
    _sig_ovr = ""
    if account and account.get("workspace_id"):
        try:
            _c = connect()
            try:
                _postal_ovr = workspace_postal_for_account(_c, account)
                _sig_ovr = workspace_signature_for_account(_c, account)
            finally:
                _c.close()
        except Exception:
            _postal_ovr = ""
            _sig_ovr = ""
    body = apply_compliance_footer(body, settings, unsubscribe_url, _postal_ovr, _sig_ovr)
    # typed CTA link block (cyber program): plaintext carries the reply-instruction
    # fallback — never a raw sales URL. if the marker is present but the approved
    # first-party origin is unconfigured/invalid the HTML resolution below raises
    # CtaHold BEFORE anything transmits — a hold, never a degraded send.
    from app.cyber_cta import plaintext_with_cta, resolve_cta_in_html, approved_origin as _cta_origin
    body_with_markers = body
    body = plaintext_with_cta(body)
    # HTML part shows a clean linked "Unsubscribe" instead of the raw URL line;
    # the plain-text part keeps the bare URL (plaintext can't hyperlink).
    body_for_html = body_with_markers
    if unsubscribe_url:
        body_for_html = body_for_html.replace("\n\nUnsubscribe: " + unsubscribe_url, "").replace("Unsubscribe: " + unsubscribe_url, "")
    html_body = "<html><body>" + html.escape(body_for_html).replace("\n", "<br>") + "</body></html>"
    html_body = resolve_cta_in_html(html_body, "A", settings)
    if unsubscribe_url:
        # any unsubscribe URL embedded in the template body ("unsubscribe here: <url>")
        # must render as a linked word, never a raw URL. this replacement MUST run
        # before the footer link is appended below — otherwise it rewrites the url
        # inside the footer's own href attribute and produces nested broken html
        # (recipients saw raw markup like: unsubscribe">Unsubscribe — dec 11 fix).
        esc_u = html.escape(unsubscribe_url)
        link_html = f'<a href="{html.escape(unsubscribe_url, quote=True)}">unsubscribe</a>'
        # single-pass substitution only: a second pass would rewrite the url inside
        # the href of links the first pass just inserted → nested broken anchors.
        html_body = re.sub(re.escape(esc_u), lambda _m: link_html, html_body)
        link = html.escape(unsubscribe_url, quote=True)
        html_body = html_body.replace("</body></html>", f'<br><br><span style="font-size:11px;color:#666;"><a href="{link}">Unsubscribe</a></span></body></html>')
    if tracking_pixel_url:
        pixel = html.escape(tracking_pixel_url, quote=True)
        html_body = html_body.replace("</body></html>", f'<img src="{pixel}" width="1" height="1" alt="" style="display:none;border:0;" /></body></html>')
    if click_base:
        _cta_o = _cta_origin(settings) or ""
        _cta_skips = (_cta_o + "/score", _cta_o + "/book") if _cta_o else ()
        html_body = rewrite_links_for_click_tracking(html_body, click_base, unsubscribe_url, skip_prefixes=_cta_skips)
    provider = email_provider(settings)
    acct_provider = ((account or {}).get("provider") or "").strip().lower()
    use_ses = acct_provider == "ses" or (not account and provider not in {"gmail", "google", "google_workspace", "workspace"})

    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, sender_email))
    msg["To"] = recipient
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    hdrs = dict(extra_headers or {})
    if "Message-ID" not in hdrs:
        dom = sender_email.split("@")[-1] if "@" in sender_email else "localhost"
        hdrs["Message-ID"] = f"<{secrets.token_urlsafe(16)}@{dom}>"
    if "Feedback-ID" not in hdrs:
        camp = str(hdrs.pop("_campaign_tag", "") or "outreach")[:32]
        hdrs["Feedback-ID"] = f"{camp}:truckprovider:amazon-ses"
    for hk, hv in hdrs.items():
        if hv:
            msg[hk] = hv
    msg.set_content(body)
    msg.add_alternative(html_body, subtype="html")

    if use_ses:
        ses = client if client is not None else ses_client(settings)
        args = {
            "FromEmailAddress": formataddr((sender_name, sender_email)),
            "Destination": {"ToAddresses": [recipient]},
            "Content": {"Raw": {"Data": msg.as_bytes()}},
        }
        if settings.get("configuration_set"):
            args["ConfigurationSetName"] = settings["configuration_set"]
        response = ses.send_email(**args)
        mid = response.get("MessageId", "")
        try:
            conn_w = connect()
            try:
                store_wire_copy(conn_w, mid, recipient, subject, body, dict(msg.items()))
            finally:
                conn_w.close()
        except Exception as exc:
            print(f"WIRE COPY CONNECT ERROR: {exc}", file=sys.stderr)
        return mid

    if not password:
        raise HTTPException(status_code=400, detail="No app password configured for this sender account")
    smtp_host = ((account or {}).get("smtp_host") or "").strip() or "smtp.gmail.com"
    smtp_port = int((account or {}).get("smtp_port") or 0) or 465
    if smtp_port == 587:
        smtp_ctx = smtplib.SMTP(smtp_host, smtp_port, timeout=20)
        smtp_ctx.starttls()
    else:
        smtp_ctx = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20)
    with smtp_ctx as smtp:
        smtp.login(username, password)
        refused = smtp.send_message(msg)
    if refused:
        raise RuntimeError(f"SMTP recipients refused: {', '.join(refused)}")
    mid = f"smtp-{int(time.time() * 1000)}"
    try:
        conn_w = connect()
        try:
            store_wire_copy(conn_w, mid, recipient, subject, body, dict(msg.items()))
        finally:
            conn_w.close()
    except Exception as exc:
        print(f"WIRE COPY CONNECT ERROR: {exc}", file=sys.stderr)
    return mid


@router.get("/api/ses/email-counts-status")
def email_counts_status():
    conn = connect()
    try:
        _ensure_schema(conn)
        row = conn.execute("SELECT count(*) c, max(rebuilt_at) rb FROM email_carrier_counts").fetchone()
        return {"count": int(row["c"] or 0), "rebuilt_at": (row["rb"] or "") if row else ""}
    finally:
        conn.close()




def require_primary_admin(request: Request) -> str:
    """Raise 403 unless caller is the primary admin. Returns caller email."""
    from app import authx
    from app.google_auth import current_email
    conn0 = connect()
    try:
        allowed = sorted(authx.allowed_emails(conn0))
    finally:
        conn0.close()
    primary = (ses_settings().get("primary_admin") or "").strip().lower()
    if not primary:
        primary = allowed[0] if allowed else ""
    caller = current_email(request)
    if caller != primary:
        _audit_denied(request, f"403 non-admin {caller} attempted admin endpoint {request.url.path}")
        raise HTTPException(status_code=403, detail=f"only the primary admin ({primary}) can do this")
    return caller or ""


@router.get("/api/me")
def api_me(request: Request):
    """Identity + role for the signed-in user. The UI uses is_admin to render
    settings view-only for non-admins; enforcement is server-side regardless."""
    from app.google_auth import current_email
    email = current_email(request)
    conn0 = connect()
    try:
        from app import authx
        allowed = sorted(authx.allowed_emails(conn0))
    finally:
        conn0.close()
    primary = (ses_settings().get("primary_admin") or "").strip().lower() or (allowed[0] if allowed else "")
    return {"email": email, "is_admin": bool(email) and email == primary, "primary_admin": primary}


@router.get("/api/ses/settings")
def read_ses_settings():
    data = ses_settings()
    # never expose secret-bearing keys over the API, even to the operator UI — the UI never uses them
    if data.get("webhook_token"):
        data["webhook_token"] = ""
        data["webhook_token_configured"] = "1"
    return data


# Default-deny: every settings key is admin-only unless explicitly user-editable.
USER_EDITABLE_KEYS = {"spintax_enabled", "ooo_pause_days", "ooo_max_days", "duplicate_window_days", "test_recipient"}
ADMIN_ONLY_KEYS = SETTING_KEYS - USER_EDITABLE_KEYS


def _audit_denied(request, detail: str) -> None:
    try:
        from app import authx
        from app.google_auth import current_email
        conn = connect()
        try:
            authx.audit(conn, current_email(request) or "unknown", "settings_change_denied", detail[:500], request.client.host if request.client else "")
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


@router.get("/api/ses/workspace-settings/{workspace_id}")
def read_workspace_settings(workspace_id: int, request: Request):
    """Effective settings for one workspace: global base + this workspace's overrides,
    with the override keys explicitly marked so the UI can show which layer wins."""
    conn = connect()
    try:
        from app.google_auth import current_email
        from app.workspaces import require_workspace_role
        email = current_email(request)
        if not email:
            raise HTTPException(status_code=401, detail="authentication required")
        try:
            require_workspace_role(conn, int(workspace_id), email, "viewer")
        except PermissionError:
            raise HTTPException(status_code=403, detail="workspace membership required")
        base = ses_settings(conn)
        overlay = workspace_settings_map(conn, int(workspace_id))
        effective = dict(base)
        effective.update(overlay)
        return {
            "workspace_id": int(workspace_id),
            "effective": {k: effective.get(k, "") for k in sorted(WORKSPACE_OVERRIDABLE_KEYS)},
            "overrides": overlay,
            "overridable_keys": sorted(WORKSPACE_OVERRIDABLE_KEYS),
        }
    finally:
        conn.close()


@router.post("/api/ses/workspace-settings/{workspace_id}")
def write_workspace_settings(workspace_id: int, request: Request, payload: dict[str, Any]):
    """Write per-workspace operational overrides. Primary-admin only (same gate as global
    sensitive settings): these change WHEN mail flows for a business — not a casual action.
    Non-allowlisted keys are rejected, never silently dropped. Deleting an override is
    setting it to the sentinel value null in the payload."""
    conn = connect()
    try:
        from app.google_auth import current_email
        email = (current_email(request) or "").strip().lower()
        primary = (ses_settings(conn).get("primary_admin") or "").strip().lower()
        if not primary:
            try:
                from app import authx
                allowed = sorted(authx.allowed_emails(conn))
                primary = allowed[0] if allowed else ""
            except Exception:
                primary = ""
        if not email or email != primary:
            _audit_denied(request, f"403 non-admin {email} attempted workspace settings write ws{workspace_id}")
            raise HTTPException(status_code=403, detail=f"only the primary admin ({primary}) can change workspace settings")
        bad = [k for k in payload if k not in WORKSPACE_OVERRIDABLE_KEYS]
        if bad:
            raise HTTPException(status_code=400, detail=f"keys not workspace-overridable: {', '.join(sorted(bad))}")
        ensure_workspace_settings_schema(conn)
        ts = now_iso()
        written = []
        for key, value in payload.items():
            if value is None:
                conn.execute("DELETE FROM workspace_settings WHERE workspace_id=? AND key=?", (int(workspace_id), key))
                written.append(key + " (cleared)")
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO workspace_settings(workspace_id, key, value, updated_at) VALUES(?,?,?,?)",
                    (int(workspace_id), key, str(value), ts),
                )
                written.append(key)
        conn.commit()
        try:
            from app import authx
            authx.audit(conn, email, "workspace_settings_write", f"ws{workspace_id}: " + ", ".join(written), request.client.host if request.client else "")
        except Exception:
            pass
        return {"ok": True, "written": written, "effective": ses_settings_ws(conn, int(workspace_id))}
    finally:
        conn.close()


@router.post("/api/ses/settings")
def write_ses_settings(request: Request, payload: dict[str, Any]):
    sensitive = (set(payload) & SETTING_KEYS) - USER_EDITABLE_KEYS
    if sensitive:
        try:
            from app import authx
            from app.google_auth import current_email
            conn0 = connect()
            try:
                allowed = sorted(authx.allowed_emails(conn0))
            finally:
                conn0.close()
            primary = (ses_settings().get("primary_admin") or "").strip().lower()
            if not primary:
                primary = allowed[0] if allowed else ""
            caller = current_email(request)
            if caller != primary:
                _audit_denied(request, f"403 non-admin {caller} attempted: {', '.join(sorted(sensitive))}")
                raise HTTPException(status_code=403, detail=f"only the primary admin ({primary}) can change: {', '.join(sorted(sensitive))}")
            if "allowed_users" in sensitive:
                newlist = (payload.get("allowed_users") or "")
                if primary and primary not in [e.strip().lower() for e in newlist.split(",")]:
                    raise HTTPException(status_code=400, detail="the primary admin cannot be removed from allowed_users — transfer primary first")
        except HTTPException:
            raise
        except Exception as gate_err:
            # fail closed: a broken gate must never silently allow privileged writes
            raise HTTPException(status_code=500, detail=f"admin gate error: {type(gate_err).__name__}")
    out = save_settings(payload)
    try:
        from app import authx
        from app.google_auth import current_email
        conn = connect()
        try:
            authx.audit(conn, current_email(request), "settings_change", ",".join(sorted(k for k in payload if k in SETTING_KEYS))[:500], request.client.host if request.client else "")
        finally:
            conn.close()
    except Exception:
        pass
    return out


@router.post("/api/ses/webhook-token")
def generate_webhook_token(request: Request):
    require_primary_admin(request)
    return save_settings({"webhook_token": secrets.token_urlsafe(24)})


@router.get("/api/ses/status")
def ses_status(check: int = 0):
    settings = ses_settings()
    provider = email_provider(settings)
    provider_ready = settings.get("google_credentials_configured") if provider in {"gmail", "google", "google_workspace", "workspace"} else settings.get("aws_credentials_configured")
    result = {
        "settings": settings,
        "provider": provider,
        "ready": bool(provider_ready and settings.get("sender_email") and "[Add your postal address]" not in settings.get("postal_address", "")),
        "checked": False,
    }
    if not check:
        return result
    if provider in {"gmail", "google", "google_workspace", "workspace"}:
        result.update({"checked": True, "sender_identity_status": "SMTP account", "production_access": True, "note": "Google Workspace SMTP does not use SES identity or production access checks"})
        return result
    try:
        client = ses_client(settings)
        account = client.get_account()
        identities = client.list_email_identities(PageSize=100).get("EmailIdentities", [])
        verified_names = {i.get("IdentityName") for i in identities if i.get("VerificationStatus") in {"Success", "SUCCESS"} or i.get("VerifiedForSendingStatus")}
        conn = connect()
        try:
            acct_domains = sorted({(r[0].split("@")[-1] or "").lower() for r in conn.execute("SELECT DISTINCT sender_email FROM sender_accounts WHERE provider='ses'").fetchall() if "@" in (r[0] or "")})
        finally:
            conn.close()
        if not acct_domains:
            sender_status = "no SES sender accounts"
        else:
            verified_count = sum(1 for d in acct_domains if d in verified_names)
            sender_status = f"{verified_count}/{len(acct_domains)} sending domains verified" + (" — all live" if verified_count == len(acct_domains) else ": " + ", ".join(d for d in acct_domains if d not in verified_names) + " pending")
        result.update(
            {
                "checked": True,
                "production_access": bool(account.get("ProductionAccessEnabled")),
                "send_quota": account.get("SendQuota", {}),
                "sender_identity_status": sender_status,
                "identity_count": len(identities),
            }
        )
    except Exception as exc:
        result["aws_error"] = clean_aws_error(exc)
    return result


@router.post("/api/ses/test")
def send_test_email(payload: dict[str, Any], request: Request):
    from app.google_auth import current_email
    email = current_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        settings = ses_settings(conn)
        from app.workspaces import require_any_workspace_role
        try:
            require_any_workspace_role(conn, email, "recruiter")
        except PermissionError:
            raise HTTPException(status_code=403, detail="recruiter role required in at least one workspace")
    finally:
        conn.close()
    recipient = (payload.get("recipient") or settings.get("test_recipient") or "").strip()
    if not recipient:
        raise HTTPException(status_code=400, detail="Test recipient is required")
    conn_v = connect()
    try:
        conn_v.execute("ATTACH DATABASE ? AS fmcsa", (_fmcsa_path_str(),))
        try:
            from app import authx
            allowed = {e.lower() for e in authx.allowed_emails(conn_v)}
        except Exception:
            allowed = set()
        extra = {e.strip().lower() for e in (get_setting(conn_v, "allowed_test_recipients") or "").split(",") if e.strip()}
        if recipient.lower() not in allowed and recipient.lower() not in extra:
            raise HTTPException(status_code=400, detail="test sends are limited to portal user addresses")
        try:
            if is_blocked(conn_v, recipient):
                raise HTTPException(status_code=400, detail="recipient is on the suppression list")
        except HTTPException:
            raise
        except Exception:
            pass
        today = date.today().isoformat()
        sent_tests = int(conn_v.execute("SELECT count(*) FROM audit_log WHERE action='test_send' AND substr(created_at,1,10)=?", (today,)).fetchone()[0])
        if sent_tests >= 10:
            raise HTTPException(status_code=429, detail="test send limit reached (10/day)")
    finally:
        conn_v.close()
    client = mail_client(settings)
    subject = "FMCSA Lead Engine test"
    body = (
        "This is a test email from the FMCSA Lead Engine.\n\n"
        f"Sender: {settings.get('sender_name')}\n"
        f"Postal address: {settings.get('postal_address')}\n\n"
        "If you did not expect this test, ignore it."
    )
    conn2 = connect()
    try:
        account = pick_sender_account(conn2, settings, slack=2)
        account_dict = dict(account) if account else None
    finally:
        conn2.close()
    try:
        message_id = send_email(client, settings, recipient, subject, body, account=account_dict)
    except SuppressedRecipient as supp:
        raise HTTPException(status_code=400, detail=f"recipient is suppressed: {supp}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=clean_aws_error(exc))
    try:
        conn_t = connect()
        try:
            conn_t.execute(
                "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,status,error,created_at,sender_account_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("test-send", None, None, 98, recipient, subject, body, message_id, "sent", "", now_iso(), (account_dict or {}).get("id")),
            )
            conn_t.commit()
        finally:
            conn_t.close()
    except Exception as exc:
        print(f"TEST SEND RECORD ERROR: {exc}", file=sys.stderr)
    try:
        conn_a = connect()
        try:
            from app import authx
            authx.audit(conn_a, "", "test_send", f"to {recipient}", "")
            conn_a.commit()
        finally:
            conn_a.close()
    except Exception:
        pass
    return {"ok": True, "message_id": message_id, "recipient": recipient, "sender": (account_dict or {}).get("sender_email") or settings.get("sender_email")}



def business_tzinfo():
    """P02 item 3: IANA timezone-aware business timezone. America/Chicago is the existing
    business timezone unless an explicitly configured one applies (FMCSA_BUSINESS_TZ env).
    Host timezone and fixed offsets are never authoritative."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo((os.environ.get("FMCSA_BUSINESS_TZ") or "America/Chicago").strip() or "America/Chicago")
    except Exception:
        from zoneinfo import ZoneInfo as ZI
        return ZI("America/Chicago")


def business_day_bounds_utc(ref=None):
    """Inclusive-start / exclusive-end UTC ISO bounds of the America/Chicago local business
    day containing ref (default: now). Both boundaries are computed independently in local
    time and converted to UTC — correct across daylight-saving transitions in either direction
    and independent of the host timezone. P02 item 3."""
    import app.clock as _clock
    utc_now = ref or _clock.now_utc()
    if utc_now.tzinfo is None:
        utc_now = utc_now.replace(tzinfo=timezone.utc)
    local = utc_now.astimezone(business_tzinfo())
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    def _fmt(d):
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return _fmt(start_local), _fmt(end_local)


def parse_daily_limit(value, default: int = 20, ceiling: int = 20000) -> int:
    """P02 item 2: explicit zero means ZERO authorized sends — never silently promoted to a
    minimum or the default. Missing/empty/unreadable values keep the default. Semantics are
    identical for global settings, per-account limits, diagnostics, scheduling and reporting."""
    if value is None:
        return default
    sval = str(value).strip()
    if sval == "":
        return default
    try:
        return max(0, min(int(sval), ceiling))
    except Exception:
        return default

def sent_today(conn: sqlite3.Connection) -> int:
    start, end = business_day_bounds_utc()
    return int(conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at>=? AND created_at<?", (start, end)).fetchone()[0])


def next_step(conn: sqlite3.Connection, sequence_id: int, step_order: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM sequence_steps WHERE sequence_id=? AND step_order>? ORDER BY step_order LIMIT 1",
        (sequence_id, step_order),
    ).fetchone()


def record_event(conn: sqlite3.Connection, dot: str, event_type: str, channel: str = "email", template_id: int | None = None, sequence_id: int | None = None, notes: str = "") -> None:
    conn.execute(
        "INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?,?)",
        (dot, event_type, channel, template_id, sequence_id, notes, now_iso()),
    )


def tracking_pixel_url_from_base(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/api/track/open/{token}.gif"


def request_base_url(request: Request) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    if host.endswith(".trycloudflare.com") or host.endswith(".devinapps.com"):
        scheme = "https"
    return f"{scheme}://{host}"


def tracking_pixel_url(request: Request, token: str, base_override: str = "") -> str:
    if base_override:
        return tracking_pixel_url_from_base(base_override, token)
    return f"{request_base_url(request)}/api/track/open/{token}.gif"


def iso_z(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat() + "Z"


@router.post("/api/ses/send-now")
def send_now(payload: dict[str, Any], request: Request):
    if not os.path.exists(_fmcsa_path_str()):
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    _seen_dots: set[str] = set()
    dots = []
    for x in (payload.get("dot_numbers") or []):
        d = str(x).strip()
        if d and d not in _seen_dots:
            _seen_dots.add(d)
            dots.append(d)
    template_id = payload.get("template_id")
    dry_run = bool(payload.get("dry_run", False))
    stagger = bool(payload.get("stagger", False)) and not dry_run
    if not dots:
        raise HTTPException(status_code=400, detail="dot_numbers is required")
    if len(dots) > 500:
        raise HTTPException(status_code=400, detail="Direct sends are limited to 500 leads")
    if not template_id:
        raise HTTPException(status_code=400, detail="template_id is required")
    from app.google_auth import current_email
    email = current_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    result: dict[str, Any] = {"dry_run": dry_run, "sent": 0, "failed": 0, "skipped": 0, "queued": 0, "items": []}
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        from app.workspaces import require_any_workspace_role
        try:
            require_any_workspace_role(conn, email, "recruiter")
        except PermissionError:
            raise HTTPException(status_code=403, detail="recruiter role required in at least one workspace")
        template = conn.execute("SELECT * FROM templates WHERE id=? AND active=1", (template_id,)).fetchone()
        if not template or template["channel"] != "email":
            raise HTTPException(status_code=404, detail="Active email template not found")
        client = None
        if not dry_run:
            # spec 01: global emergency stop covers every marketing path including manual ones.
            # dry-run previews stay side-effect-free and unaffected.
            if (settings.get("sending_paused") or "0") in ("1", "true", "yes", "on"):
                result["deferred"] = "sending paused globally — no marketing submissions from any path"
                result["items"] = [{"dot_number": d, "status": "deferred", "reason": "global_pause"} for d in dots]
                return result
            require_sender(settings)
            client = mail_client(settings)
        daily_limit = parse_daily_limit(settings.get("daily_limit"))
        already_sent = sent_today(conn)
        remaining = max(0, daily_limit - already_sent)
        result["daily_limit"] = daily_limit
        result["already_sent_today"] = already_sent
        placeholders = ",".join("?" for _ in dots)
        leads = {
            row["dot_number"]: row
            for row in rows(
                conn,
                f"""
                SELECT l.dot_number,l.legal_name,l.company_officer,l.email_address,l.phy_state,l.power_units,l.docket_number,
                       ol.status outreach_status,ol.sequence_id
                FROM fmcsa.leads l LEFT JOIN outreach_leads ol ON ol.dot_number=l.dot_number
                WHERE l.dot_number IN ({placeholders})
                """,
                tuple(dots),
            )
        }
        queue_candidates: list[dict[str, Any]] = []
        seen_batch: set[str] = set()
        for dot in dots:
            lead = leads.get(dot)
            if not lead:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "lead not found"})
                continue
            if lead.get("outreach_status") in {"do_not_contact", "not_interested"} or is_blocked(conn, (lead.get("email_address") or lead.get("email") or "")):
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": lead["outreach_status"]})
                continue
            email = (lead.get("email_address") or "").strip()
            if not email or "@" not in email:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "missing email"})
                continue
            em_low = (email or "").lower()
            if em_low in seen_batch:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "duplicate: repeated in this batch"})
                continue
            seen_batch.add(em_low)
            pending_dupe = conn.execute(
                "SELECT id FROM send_queue WHERE lower(recipient)=lower(?) AND status IN ('pending','processing') LIMIT 1",
                (email,),
            ).fetchone()
            if pending_dupe:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "duplicate: already in send queue"})
                continue
            dup_window = int(get_setting(conn, "duplicate_window_days") or 30)
            cutoff = iso_z(datetime.utcnow() - timedelta(days=dup_window))
            sent_dupe = conn.execute(
                "SELECT id FROM sent_messages WHERE lower(recipient)=lower(?) AND coalesce(template_id,-1)=coalesce(?, -1) AND status='sent' AND created_at>=? LIMIT 1",
                (email, template_id, cutoff),
            ).fetchone()
            if sent_dupe:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": f"duplicate: same template sent within {dup_window} days"})
                continue
            extra = {"sender_name": settings.get("sender_name"), "sender_postal_address": settings.get("postal_address")}
            try:
                _fl = conn.execute("SELECT ai_first_line FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                if _fl and _fl["ai_first_line"]:
                    extra["ai_first_line"] = _fl["ai_first_line"] + chr(10) + chr(10)
                else:
                    _comp = (lead.get("legal_name") or "your company") if isinstance(lead, dict) else (lead["legal_name"] or "your company")
                    _st = (lead.get("phy_state") or "") if isinstance(lead, dict) else (lead["phy_state"] or "")
                    _comp = _sentence_case_company(_comp)
                    _ast = ""
                    try:
                        _arow = conn.execute("SELECT coalesce(authority_status,'') ast FROM fmcsa.leads WHERE dot_number=?", ((lead.get("dot_number") if isinstance(lead, dict) else lead["dot_number"]),)).fetchone()
                        _ast = (_arow["ast"] if _arow else "") or ""
                    except Exception:
                        _ast = ""
                    extra["ai_first_line"] = status_aware_first_line(_comp, _st, _ast)
            except Exception:
                pass
            subject = render_text(template["subject"], lead, extra)
            body = render_text(template["body"], lead, extra)
            item = {"dot_number": dot, "recipient": email, "subject": subject}
            if dry_run:
                item["status"] = "would_send"
                result["items"].append(item)
                continue
            if stagger:
                item["status"] = "queued"
                result["queued"] += 1
                queue_candidates.append({"dot": dot, "lead": lead, "email": email, "subject": subject, "body": body})
                result["items"].append(item)
                continue
            if result["sent"] >= remaining:
                item["status"] = "skipped"
                item["reason"] = "daily limit reached"
                result["skipped"] += 1
                result["items"].append(item)
                continue
            try:
                account = pick_sender_account(conn, settings)
                account_dict = dict(account) if account else None
                tracking_token = secrets.token_urlsafe(18)
                base = request_base_url(request)
                body = apply_compliance_footer(body, settings, unsubscribe_url(base, tracking_token), workspace_postal_for_account(conn, account_dict), workspace_signature_for_account(conn, account_dict))
                # audit P0: manual immediate sends go through THE shared authorization +
                # attempt-ledger primitive — first-touch holds, permission, suppression and
                # duplicate evidence are evaluated immediately before handoff, identically
                # to the worker path. DispatchRefused is a skip, never an error.
                try:
                    message_id = execute_authorized_submission(
                        conn, settings, client, recipient=email, subject=subject, body=body,
                        dot_number=dot, is_first_touch=True, queue_id=0, account_dict=account_dict,
                        tracking_token=tracking_token, pixel_url=tracking_pixel_url(request, tracking_token),
                        unsub_url=unsubscribe_url(base, tracking_token),
                        logical_id=logical_step_id(dot, lead.get("sequence_id") or 0, 0))
                except DispatchRefused as refused:
                    result["skipped"] += 1
                    item["status"] = "skipped"
                    item["reason"] = str(refused)
                    result["items"].append(item)
                    continue
                ts = now_iso()
                existing = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                if existing:
                    conn.execute("UPDATE outreach_leads SET status='contacted',last_contacted_at=?,updated_at=? WHERE dot_number=?", (ts, ts, dot))
                else:
                    conn.execute(
                        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,last_contacted_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (dot, "contacted", "direct-send", "", ts, ts, ts),
                    )
                conn.execute(
                    "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,sender_account_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, template_id, lead.get("sequence_id"), 0, email, subject, body, message_id, tracking_token, "sent", "", ts, account_dict["id"] if account_dict else None),
                )
                record_event(conn, dot, "direct_email_sent", "email", template_id, lead.get("sequence_id"), f"SES message {message_id}")
                result["sent"] += 1
                item["status"] = "sent"
                item["message_id"] = message_id
            except Exception as exc:
                error = clean_aws_error(exc)
                conn.execute(
                    "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, template_id, lead.get("sequence_id"), 0, email, subject, body, "", "failed", error, now_iso()),
                )
                record_event(conn, dot, "direct_email_failed", "email", template_id, lead.get("sequence_id"), error)
                result["failed"] += 1
                item["status"] = "failed"
                item["error"] = error
            result["items"].append(item)
        if queue_candidates:
            scheduled_dt = datetime.utcnow().replace(microsecond=0) + timedelta(seconds=random.randint(10, 45))
            result["first_send_at"] = iso_z(scheduled_dt)
            for candidate in queue_candidates:
                ts = now_iso()
                dot = candidate["dot"]
                lead = candidate["lead"]
                _ensure_logical_id_columns(conn)
                _lid_ds = logical_step_id(dot, lead.get("sequence_id") or 0, 0)
                conn.execute(
                    """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,campaign_id)
                       SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
                       WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
                         AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
                    (dot, template_id, lead.get("sequence_id"), 0, candidate["email"], candidate["subject"], candidate["body"], "pending", iso_z(scheduled_dt), 0, "", ts, ts, _lid_ds,
                     campaign_id_for_sequence(conn, lead.get("sequence_id")),
                     _lid_ds, _lid_ds),
                )
                existing = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                if not existing:
                    conn.execute(
                        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                        (dot, "queued", "direct-send", "", ts, ts),
                    )
                record_event(conn, dot, "direct_email_queued", "email", template_id, lead.get("sequence_id"), f"scheduled {iso_z(scheduled_dt)}")
                result["last_scheduled_at"] = iso_z(scheduled_dt)
                scheduled_dt += timedelta(seconds=random.randint(12, 35))
        conn.commit()
        return result
    finally:
        conn.close()


@router.post("/api/ses/run")
def run_due_sending(payload: dict[str, Any], request: Request):
    if not os.path.exists(_fmcsa_path_str()):
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    dry_run = bool(payload.get("dry_run", True))
    conn = connect()
    result: dict[str, Any] = {"dry_run": dry_run, "sent": 0, "failed": 0, "skipped": 0, "items": []}
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        if not dry_run and (settings.get("sending_paused") or "0") in ("1", "true", "yes", "on"):
            # spec 01: global emergency stop covers the manual due path identically
            result["deferred"] = "sending paused globally — no marketing submissions from any path"
            return result
        # cyber2027: the program's acceptance-coupled scheduler rides the same
        # operational cadence. Dry-run invocations skip it (no side effects in preview).
        if not dry_run:
            try:
                from app.cyber2027_api import run_reconcile as cyber2027_reconcile
                result["cyber2027"] = {"series_processed": len(cyber2027_reconcile(conn))}
            except Exception as _c27e:
                result["cyber2027"] = {"error": str(_c27e)[:200]}
        if not dry_run and settings.get("sqs_queue_url"):
            try:
                result["event_poll"] = poll_sqs_messages(settings, conn, 1)
            except Exception as exc:
                result["event_poll_error"] = clean_aws_error(exc)
        daily_limit = parse_daily_limit(settings.get("daily_limit"))
        requested = max(1, min(int(payload.get("limit") or daily_limit), daily_limit))
        limit = min(requested, daily_limit)
        already_sent = sent_today(conn)
        remaining = max(0, daily_limit - already_sent)
        if not dry_run and remaining <= 0:
            return {**result, "message": "Daily SES limit reached"}
        limit = min(limit, remaining if not dry_run else limit)
        leads = rows(
            conn,
            """
            SELECT ol.dot_number,ol.status,ol.sequence_id,ol.current_step,ol.next_follow_up,ol.campaign_id,
                   l.legal_name,l.company_officer,l.email_address,l.phy_state,l.power_units,l.docket_number
            FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            WHERE ol.sequence_id IS NOT NULL
              AND ol.status IN ('queued','follow_up','positive')
              AND coalesce(ol.next_follow_up, substr(clockts(),1,10)) <= substr(clockts(),1,10)
            ORDER BY coalesce(ol.next_follow_up, substr(clockts(),1,10)) ASC, ol.updated_at ASC
            LIMIT ?
            """,
            (limit * 4,),
        )
        client = None if dry_run else mail_client(settings)
        today = date.today()
        for lead in leads:
            if result["sent"] >= limit:
                break
            dot = lead["dot_number"]
            email = (lead.get("email_address") or "").strip()
            current_order = int(lead.get("current_step") or 0)
            step = next_step(conn, int(lead["sequence_id"]), current_order)
            if not step:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "sequence finished"})
                continue
            if step["channel"] != "email":
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "manual_task", "reason": f"{step['channel']} step is manual"})
                continue
            if not email or "@" not in email:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "missing email"})
                continue
            template = conn.execute("SELECT * FROM templates WHERE id=?", (step["template_id"],)).fetchone()
            if not template or not template["active"]:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "missing template"})
                continue
            extra = {"sender_name": settings.get("sender_name"), "sender_postal_address": settings.get("postal_address")}
            try:
                _fl = conn.execute("SELECT ai_first_line FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                if _fl and _fl["ai_first_line"]:
                    extra["ai_first_line"] = _fl["ai_first_line"] + chr(10) + chr(10)
                else:
                    _comp = (lead.get("legal_name") or "your company") if isinstance(lead, dict) else (lead["legal_name"] or "your company")
                    _st = (lead.get("phy_state") or "") if isinstance(lead, dict) else (lead["phy_state"] or "")
                    _comp = _sentence_case_company(_comp)
                    _ast = ""
                    try:
                        _arow = conn.execute("SELECT coalesce(authority_status,'') ast FROM fmcsa.leads WHERE dot_number=?", ((lead.get("dot_number") if isinstance(lead, dict) else lead["dot_number"]),)).fetchone()
                        _ast = (_arow["ast"] if _arow else "") or ""
                    except Exception:
                        _ast = ""
                    extra["ai_first_line"] = status_aware_first_line(_comp, _st, _ast)
            except Exception:
                pass
            subject = render_text(template["subject"], lead, extra)
            body = render_text(template["body"], lead, extra)
            seq_row = conn.execute("SELECT name FROM sequences WHERE id=?", (int(lead["sequence_id"]),)).fetchone()
            total_steps = conn.execute("SELECT count(*) FROM sequence_steps WHERE sequence_id=?", (int(lead["sequence_id"]),)).fetchone()[0]
            item = {"dot_number": dot, "recipient": email, "step_order": step["step_order"], "subject": subject,
                    "company": lead.get("legal_name") or "", "template_name": template["name"] if template["name"] else "",
                    "sequence_name": (seq_row["name"] if seq_row else "") or "", "total_steps": total_steps,
                    "due_date": lead.get("next_follow_up") or str(date.today())}
            if dry_run:
                item["status"] = "would_send"
                result["items"].append(item)
                continue
            try:
                require_sender(settings)
                account = pick_sender_account(conn, settings)
                account_dict = dict(account) if account else None
                tracking_token = secrets.token_urlsafe(18)
                base = request_base_url(request)
                acct_email2 = (account_dict or {}).get("sender_email") or settings.get("sender_email") or ""
                hdrs2, rfc_id2 = thread_headers_for(conn, dot, lead["sequence_id"], int(step["step_order"] or 1), acct_email2)
                body = apply_compliance_footer(body, settings, unsubscribe_url(base, tracking_token), workspace_postal_for_account(conn, account_dict), workspace_signature_for_account(conn, account_dict))
                # audit P0: manual due path through the same shared primitive — holds,
                # permission, suppression, ledger. DispatchRefused skips this lead only.
                _lid_due = logical_step_id(dot, lead["sequence_id"], int(step["step_order"] or 1))
                try:
                    message_id = execute_authorized_submission(
                        conn, settings, client, recipient=email, subject=subject, body=body,
                        dot_number=dot, is_first_touch=int(step["step_order"] or 1) <= 1, queue_id=0,
                        account_dict=account_dict, tracking_token=tracking_token,
                        pixel_url=tracking_pixel_url(request, tracking_token),
                        unsub_url=unsubscribe_url(base, tracking_token), extra_headers=hdrs2,
                        logical_id=_lid_due)
                except DuplicateSubmissionRefused as dupe:
                    # release audit 1: the logical identity says this step was already submitted —
                    # skip quietly; never a second handoff. retire any still-pending matching row.
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='deduplicated — logical step already submitted',updated_at=? WHERE logical_id=? AND status IN ('pending','processing')",
                        (now_iso(), _lid_due),
                    )
                    conn.commit()
                    result["skipped"] += 1
                    item["status"] = "skipped"
                    item["reason"] = "already submitted (logical identity): " + str(dupe)[:120]
                    result["items"].append(item)
                    continue
                except DispatchRefused as refused:
                    result["skipped"] += 1
                    item["status"] = "skipped"
                    item["reason"] = str(refused)
                    result["items"].append(item)
                    continue
                ts = now_iso()
                following = next_step(conn, int(lead["sequence_id"]), int(step["step_order"]))
                if following:
                    delay_delta = max(0, int(following["delay_days"] or 0) - int(step["delay_days"] or 0))
                    follow_up = weekday_only(today + timedelta(days=delay_delta)).isoformat()
                    new_status = "follow_up"
                else:
                    follow_up = None
                    # positive-branch completion: a carrier who replied positively must stay visible
                    # in the Positive pipeline column until a human works them — never buried in nurture.
                    try:
                        _is_pos_seq = conn.execute("SELECT 1 FROM sequences WHERE positive_sequence_id=? LIMIT 1", (int(lead["sequence_id"]),)).fetchone()
                    except Exception:
                        _is_pos_seq = None
                    new_status = "positive" if _is_pos_seq else "nurture"
                record_accepted_send(
                    conn, dot_number=dot, template_id=step["template_id"], sequence_id=lead["sequence_id"],
                    step_order=step["step_order"], recipient=email, subject=subject, body=body,
                    provider_message_id=message_id, tracking_token=tracking_token,
                    sender_account_id=account_dict["id"] if account_dict else None,
                    rfc_message_id=rfc_id2, created_at=ts,
                    campaign_id=int(lead["campaign_id"]) if lead.get("campaign_id") else None,
                )
                conn.execute(
                    "UPDATE outreach_leads SET status=?,current_step=?,next_follow_up=?,last_contacted_at=?,updated_at=? WHERE dot_number=?",
                    (new_status, int(step["step_order"]), follow_up, ts, ts, dot),
                )
                record_event(conn, dot, "email_sent", "email", step["template_id"], lead["sequence_id"], f"SES message {message_id}")
                # release audit 1: retire the matching queued work — the manual path just performed
                # this logical step, so any pending scheduler row for it must never hand off again.
                conn.execute(
                    "UPDATE send_queue SET status='cancelled',error='performed via manual-due path — retired',updated_at=? WHERE logical_id=? AND status IN ('pending','processing')",
                    (ts, _lid_due),
                )
                result["sent"] += 1
                item["status"] = "sent"
                item["message_id"] = message_id
            except Exception as exc:
                error = clean_aws_error(exc)
                conn.execute(
                    "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, step["template_id"], lead["sequence_id"], step["step_order"], email, subject, body, "", "failed", error, now_iso()),
                )
                record_event(conn, dot, "email_send_failed", "email", step["template_id"], lead["sequence_id"], error)
                result["failed"] += 1
                item["status"] = "failed"
                item["error"] = error
            result["items"].append(item)
        conn.commit()
        result["already_sent_today"] = already_sent
        result["daily_limit"] = daily_limit
        return result
    finally:
        conn.close()


def public_base_url(settings: dict[str, str]) -> str:
    return (settings.get("public_base_url") or os.environ.get("PUBLIC_BASE_URL") or "").rstrip("/")


def unsubscribe_url(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/api/unsub/{token}"


def ensure_sender_accounts(conn: sqlite3.Connection, settings: dict[str, str]) -> None:
    """P02 item 1: the implicit auto-provisioning of a 'Primary' sender from GLOBAL settings
    credentials is removed — it was the settings-level fallback in disguise. Sender accounts
    are now created exclusively through the explicit operator account-management endpoints.
    This function remains as a no-op so legacy call sites need no surgery."""
    return


def account_sent_today(conn: sqlite3.Connection, account_id: int) -> int:
    """Display + capacity semantics unified: delegates to the reconciliation-aware capacity
    usage count so scheduling, reservation and reporting never disagree."""
    return sender_capacity_used_today(conn, account_id)


def sender_capacity_used_today(conn: sqlite3.Connection, account_id: int) -> int:
    """P02 item 5 reconciliation: today's usage of one sender = accepted/open attempt
    reservations PLUS legacy sent_messages rows that have no matching accepted attempt
    (rows predating the reservation migration). A post-migration send evidences in BOTH
    stores with the same provider_message_id and must count exactly once. Rows with NULL
    sender attribution remain attributable to account 1, as before."""
    start, end = business_day_bounds_utc()
    try:
        att = int(conn.execute(
            "SELECT count(*) FROM send_attempts WHERE sender_account_id=? AND started_at>=? AND started_at<? AND (outcome='accepted' OR finished_at IS NULL)",
            (account_id, start, end),
        ).fetchone()[0] or 0)
    except Exception:
        att = 0
    legacy_attr = "OR (sm.sender_account_id IS NULL AND ?=?" + ")" if account_id == 1 else ""
    try:
        if account_id == 1:
            leg = int(conn.execute(
                """SELECT count(*) FROM sent_messages sm WHERE (sm.sender_account_id=? OR (sm.sender_account_id IS NULL AND ?=1))
                   AND sm.status='sent' AND sm.created_at>=? AND sm.created_at<?
                   AND (sm.provider_message_id IS NULL OR sm.provider_message_id='' OR NOT EXISTS
                        (SELECT 1 FROM send_attempts sa WHERE sa.outcome='accepted' AND sa.provider_message_id=sm.provider_message_id))""",
                (account_id, account_id, start, end),
            ).fetchone()[0] or 0)
        else:
            leg = int(conn.execute(
                """SELECT count(*) FROM sent_messages sm WHERE sm.sender_account_id=?
                   AND sm.status='sent' AND sm.created_at>=? AND sm.created_at<?
                   AND (sm.provider_message_id IS NULL OR sm.provider_message_id='' OR NOT EXISTS
                        (SELECT 1 FROM send_attempts sa WHERE sa.outcome='accepted' AND sa.provider_message_id=sm.provider_message_id))""",
                (account_id, start, end),
            ).fetchone()[0] or 0)
    except Exception:
        leg = 0
    return att + leg


def global_capacity_used_today(conn: sqlite3.Connection) -> int:
    """P02 item 5: today's global usage across ALL senders with the same reconciliation —
    attempt reservations plus unmatched legacy rows, never double counted."""
    start, end = business_day_bounds_utc()
    try:
        att = int(conn.execute(
            "SELECT count(*) FROM send_attempts WHERE started_at>=? AND started_at<? AND (outcome='accepted' OR finished_at IS NULL)",
            (start, end),
        ).fetchone()[0] or 0)
    except Exception:
        att = 0
    try:
        leg = int(conn.execute(
            """SELECT count(*) FROM sent_messages sm WHERE sm.status='sent' AND sm.created_at>=? AND sm.created_at<?
               AND (sm.provider_message_id IS NULL OR sm.provider_message_id='' OR NOT EXISTS
                    (SELECT 1 FROM send_attempts sa WHERE sa.outcome='accepted' AND sa.provider_message_id=sm.provider_message_id))""",
            (start, end),
        ).fetchone()[0] or 0)
    except Exception:
        leg = 0
    return att + leg


def daily_send_budget(conn: sqlite3.Connection, settings: dict[str, str]) -> int:
    """The same daily-budget arithmetic execution applies: enabled senders' warmup-effective
    capacity summed, bounded by the global daily_limit setting. The volume diagnostic and any
    preview must report THIS number — never the raw sum of per-account limits (release audit 4:
    the diagnostic displayed 2,000 raw while the worker enforced 50 effective)."""
    # dec23 audit 1C: ONE definition (the duplicate downstream copy is removed) and zero
    # enabled usable accounts means ZERO effective capacity — no silent fallback to the
    # global limit, because sending with no usable account is impossible by definition.
    try:
        accounts = rows(conn, "SELECT * FROM sender_accounts WHERE enabled=1")
    except Exception:
        accounts = []
    if not accounts:
        return 0
    try:
        cap = sum(effective_daily_cap(dict(a)) for a in accounts)
    except Exception:
        cap = 0
    limit = parse_daily_limit(settings.get("daily_limit"))
    if limit <= 0:
        return 0  # explicit zero global limit — zero authorized sends, reported honestly
    return min(cap, limit) if cap > 0 else 0


def effective_daily_cap(account: dict[str, Any]) -> int:
    # P02 item 2: distinguish missing (NULL/empty -> 40 default) from an explicitly
    # configured zero (zero capacity — the operator disabled this sender's volume).
    try:
        raw_limit = account["daily_limit"]
    except Exception:
        raw_limit = None
    limit = 40 if raw_limit is None or raw_limit == "" else int(raw_limit)
    if not int(account["warmup_enabled"] or 0):
        return limit
    start = (account["ramp_start"] or account["created_at"] or "")[:10]
    try:
        from app.clock import now_utc
        # independent-audit: the ramp day-count must follow the America/Chicago BUSINESS day —
        # a naive-UTC date diff ramped senders 5-7 hours early (and a full day early in the
        # last UTC evening hours), exceeding warmup ceilings before the business day turned.
        from zoneinfo import ZoneInfo
        today_ct = now_utc().replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Chicago")).date()
        days = (today_ct - date.fromisoformat(start)).days
    except Exception:
        days = 0
    return min(limit, 8 + max(0, days) * 4)


def dynamic_intake_target(conn: sqlite3.Connection, settings: dict[str, str], total_cap: int, steps_depth: int) -> dict[str, int]:
    """Capacity-fill intake controller (operator directive dec 30): the sending system
    must run at FULL daily capacity every day. Follow-ups have absolute priority;
    first-touch intake dynamically fills whatever capacity they leave over.

    Control law — today's intake target is the minimum of three ceilings:
      1. spare capacity today: effective daily capacity minus sends already gone out,
         minus work already staged in the queue, minus follow-ups that come due by end
         of today and are not yet staged (their priority reservation).
      2. rolling weekly sustainability: trailing-7-day intake plus today must stay inside
         the weekly budget 5*cap/(depth-1) — otherwise intake floods now and the
         follow-up wave it generates starves behind capacity next week.
      3. the operator's explicit auto_queue_daily setting.

    Replaces the static weekday/weekend formula: when follow-up demand is low, intake
    automatically rises toward capacity; when a big follow-up wave lands, intake
    automatically steps aside — no operator intervention either direction."""
    zero = {"target": 0, "capacity": 0, "spare": 0, "weekly_remaining": 0, "staged": 0, "due_unstaged": 0}
    try:
        limit = parse_daily_limit(settings.get("daily_limit"))
        capacity = min(total_cap, limit) if total_cap > 0 and limit > 0 else 0
    except Exception:
        capacity = 0
    if capacity <= 0:
        return zero
    today = date.today().isoformat()
    try:
        sent_today = int(conn.execute(
            "SELECT count(*) FROM sent_messages WHERE status='sent' AND substr(created_at,1,10)=?",
            (today,),
        ).fetchone()[0] or 0)
    except Exception:
        sent_today = 0
    try:
        staged = int(conn.execute(
            "SELECT count(*) FROM send_queue WHERE status IN ('pending','processing') AND coalesce(scheduled_at,'') <= ?",
            (today + "T23:59:59Z",),
        ).fetchone()[0] or 0)
    except Exception:
        staged = 0
    # follow-up priority reservation: leads/enrollments coming due by end of today
    # that have no staged queue row yet — capacity must be held for them.
    due_unstaged = 0
    try:
        r = conn.execute(
            """
            SELECT count(*) FROM outreach_leads ol
            WHERE ol.sequence_id IS NOT NULL
              AND ol.status IN ('queued','follow_up','positive')
              AND coalesce(ol.next_follow_up, ?) <= ?
              AND NOT EXISTS (
                  SELECT 1 FROM send_queue q WHERE q.dot_number=ol.dot_number
                    AND q.status IN ('pending','processing'))
            """,
            (today, today),
        ).fetchone()
        due_unstaged += int(r[0] or 0) if r else 0
    except Exception:
        pass
    try:
        r = conn.execute(
            """
            SELECT count(*) FROM enrollments e
            WHERE e.status='active'
              AND e.sequence_id IS NOT NULL
              AND coalesce(e.contact_email,'') != ''
              AND coalesce(e.next_follow_up, ?) <= ?
              AND NOT EXISTS (
                  SELECT 1 FROM outreach_leads ol WHERE ol.dot_number=e.dot_number)
              AND NOT EXISTS (
                  SELECT 1 FROM send_queue q WHERE q.enrollment_id=e.id
                    AND q.status IN ('pending','processing'))
            """,
            (today, today),
        ).fetchone()
        due_unstaged += int(r[0] or 0) if r else 0
    except Exception:
        pass
    spare = max(0, capacity - sent_today - staged - due_unstaged)
    # rolling weekly sustainability: intake over trailing 7 days + today stays in budget
    weekly_budget = int(5 * capacity / max(1, steps_depth - 1)) if capacity else 0
    try:
        trailing = int(conn.execute(
            "SELECT count(*) FROM outreach_events WHERE event_type='auto_queued' AND created_at >= clockts('-7 days')"
        ).fetchone()[0] or 0)
    except Exception:
        trailing = 0
    weekly_remaining = max(0, weekly_budget - trailing)
    # operator ceiling doctrine: the cap binds ONLY when explicitly configured. the historical
    # implicit default (2000) was an artifact — with the empty-queue override active it silently
    # zeroed intake on exactly the exhausted-budget days the override exists to rescue. an
    # explicitly set value remains a hard consumption-aware daily ceiling (independent-audit).
    try:
        _raw_op = settings.get("auto_queue_daily")
        operator_cap = int(_raw_op) if (_raw_op or "").strip() != "" else 10**9
    except Exception:
        operator_cap = 10**9
    # consumption-aware operator ceiling (independent-audit): each refill must count the
    # intake already admitted today — otherwise limit=1 admits one lead per refill forever.
    # NB: distinct from the capacity control law, where subtracting `already` was the
    # dec31 double-count defect; the operator ceiling is a plain daily admissions counter.
    try:
        today_str = date.today().isoformat()
        intake_today = int(conn.execute(
            "SELECT count(*) FROM outreach_events WHERE event_type='auto_queued' AND substr(created_at,1,10)=?",
            (today_str,),
        ).fetchone()[0] or 0)
    except Exception:
        intake_today = 0
    operator_cap = max(0, operator_cap - intake_today)
    # empty-queue override (operator directive dec 31, reaffirmed: "the full daily
    # available capacity should be used"): when the dispatch queue is fully drained,
    # capacity is idling NOW — a certain loss — while the weekly budget only protects
    # against a THEORETICAL future squeeze. lift the weekly ceiling up to spare in that
    # state only; the follow-up wave this intake generates naturally suppresses future
    # intake through the spare-capacity ceiling, so the system self-balances at full
    # utilization instead of idling. when any work is staged the budget stays hard —
    # the starvation spiral protection is unchanged for every non-empty state.
    override = staged == 0 and spare > 0 and weekly_remaining < spare
    effective_weekly = max(weekly_remaining, spare) if override else weekly_remaining
    # when the queue is completely empty the operator's fill-always directive outranks every
    # budget including the daily intake cap — idle capacity is the failure mode, not over-intake.
    # in normal operation (queue non-empty) the explicit cap binds consumption-aware per the audit.
    effective_operator = max(operator_cap, spare) if override else operator_cap
    target = min(spare, effective_weekly, effective_operator)
    return {
        "target": max(0, int(target)),
        "capacity": int(capacity),
        "spare": int(spare),
        "weekly_remaining": int(weekly_remaining),
        "weekly_budget": int(weekly_budget),
        "staged": int(staged),
        "due_unstaged": int(due_unstaged),
        "sent_today": int(sent_today),
        "empty_queue_override": bool(override),
    }



THROTTLE_ERROR_RE = re.compile(r"421|450|452|454|4\.7\.0|rate.?limit|too many (messages|mails|recipients|requests)|throttl|try again later|daily (sending )?quota|unusual (activity|traffic)|user-rate-limit|5\.4\.5|5\.7\.1.*(detector|unusual)|temporarily blocked", re.IGNORECASE)


def record_throttle(conn: sqlite3.Connection, account_id: int, error: str) -> None:
    """Escalating backoff for a throttled sender account: 1h, 2h, 4h … capped at 24h.
    Protects gmail accounts from suspension by backing off instead of hammering."""
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS account_throttle(account_id INTEGER PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0, until TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '')")
        row = conn.execute("SELECT failures FROM account_throttle WHERE account_id=?", (account_id,)).fetchone()
        failures = int((row["failures"] if row else 0) or 0) + 1
        hours = min(24, 2 ** (failures - 1))
        until = iso_z(datetime.utcnow().replace(microsecond=0) + timedelta(hours=hours))
        conn.execute(
            "INSERT INTO account_throttle(account_id,failures,until,last_error) VALUES(?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET failures=excluded.failures,until=excluded.until,last_error=excluded.last_error",
            (account_id, failures, until, (error or "")[:400]),
        )
        conn.commit()
        try:
            settings = ses_settings(conn)
            acct = conn.execute("SELECT sender_email FROM sender_accounts WHERE id=?", (account_id,)).fetchone()
            em = acct["sender_email"] if acct else str(account_id)
            if failures <= 2:
                send_notification(conn, settings, f"Sender throttled: {em}", f"Provider is rate-limiting {em} (failure #{failures}). Backing off {hours}h automatically to protect the account from suspension. Error: {(error or '')[:300]}")
        except Exception:
            pass
        print(f"THROTTLE BACKOFF: account {account_id} paused {hours}h (failure #{failures})", flush=True)
    except Exception as exc:
        print(f"THROTTLE RECORD ERROR: {exc}", flush=True)


def account_throttled(conn: sqlite3.Connection, account_id: int) -> bool:
    try:
        row = conn.execute("SELECT until FROM account_throttle WHERE account_id=?", (account_id,)).fetchone()
        if row and (row["until"] or "") > now_iso():
            return True
    except Exception:
        pass
    return False


def intraday_pace_state(conn: sqlite3.Connection, settings: dict[str, str]) -> dict:
    """Operator directive (jan 1): the full daily capacity must go out even when hours are
    missed — missed volume redistributes into the remaining window. Returns the even-pace
    deficit and a batch scale factor: 1.0 on-pace, up to 4x when heavily behind. Never below
    1 — idle capacity is the enemy, not early sends."""
    try:
        accounts = rows(conn, "SELECT * FROM sender_accounts WHERE enabled=1")
    except Exception:
        accounts = []
    if not accounts:
        return {"deficit": 0.0, "scale": 1.0}
    ws = (settings.get("send_window_start") or "").strip()
    we = (settings.get("send_window_end") or "").strip()
    if not ws or not we:
        return {"deficit": 0.0, "scale": 1.0}
    try:
        sh, sm = (int(x) for x in ws.split(":"))
        eh, em = (int(x) for x in we.split(":"))
    except Exception:
        return {"deficit": 0.0, "scale": 1.0}
    end_min = eh * 60 + em
    start_min = sh * 60 + sm
    if end_min <= start_min:
        return {"deficit": 0.0, "scale": 1.0}
    from app.clock import now_utc
    try:
        from zoneinfo import ZoneInfo
        now = now_utc().replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Chicago"))
    except Exception:
        return {"deficit": 0.0, "scale": 1.0}
    cur_min = now.hour * 60 + now.minute + now.second / 60.0
    if cur_min <= start_min or cur_min >= end_min:
        return {"deficit": 0.0, "scale": 1.0}
    cap = sum(effective_daily_cap(dict(a)) for a in accounts)
    try:
        # zero global operator budget = zero authorized capacity (independent-audit: a zero
        # global limit still produced a 4x catch-up scale and a phantom deficit) — pacing
        # exists to distribute real capacity, never to invent it.
        _glimit = parse_daily_limit(settings.get("daily_limit"))
        if cap > 0 and _glimit > 0:
            cap = min(cap, _glimit)
        elif _glimit <= 0 and (settings.get("daily_limit") or "").strip() != "":
            cap = 0
    except Exception:
        pass
    if cap <= 0:
        return {"deficit": 0.0, "scale": 1.0}
    try:
        sent = sum(account_sent_today(conn, int(a["id"])) for a in accounts)
    except Exception:
        return {"deficit": 0.0, "scale": 1.0}
    frac = (cur_min - start_min) / (end_min - start_min)
    expected = cap * frac
    deficit = max(0.0, expected - sent)
    remaining_frac = max(0.02, 1.0 - frac)
    # rate the rest of the window must run at, relative to even pace, for the FULL daily
    # capacity to be used by window close. bounded at 4x: beyond that, the per-hour burst
    # itself becomes a spam signal and the residual rolls to tomorrow's intake instead.
    required_ratio = ((cap - sent) / remaining_frac) / cap if cap else 1.0
    scale = min(4.0, max(1.0, required_ratio))
    return {"deficit": deficit, "scale": scale, "cap": cap, "sent": sent, "frac": frac}


def pick_sender_account(conn: sqlite3.Connection, settings: dict[str, str], slack: int = 0) -> sqlite3.Row | None:
    ensure_sender_accounts(conn, settings)
    accounts = rows(conn, "SELECT * FROM sender_accounts WHERE enabled=1 ORDER BY id")
    best = None
    best_sent = None
    for account in accounts:
        acct_provider = (account["provider"] or "smtp").strip().lower()
        if acct_provider != "ses" and not (account["app_password"] or "").strip():
            continue
        if account_throttled(conn, int(account["id"])):
            continue
        sent = account_sent_today(conn, int(account["id"]))
        if sent >= effective_daily_cap(account) + slack:
            continue
        if best is None or sent < best_sent:
            best = account
            best_sent = sent
    return best



def status_aware_first_line(company: str, state: str, authority_status: str) -> str:
    """Spintax first line that never claims the carrier is brand-new unless they are."""
    comp = _sentence_case_company(company) or "your company"
    where = (" in " + state) if state else ""
    st = (authority_status or "").strip().lower()
    if st in ("active", "pending", ""):
        return "{I came across " + comp + " in the FMCSA registry" + where + ".|Saw " + comp + " in the newest FMCSA filings" + where + ".|Noticed " + comp + " in the carrier registry" + where + ".}" + chr(10) + chr(10)
    if st in ("revoked", "suspended", "withdrawn"):
        return "{I came across " + comp + " in the FMCSA registry" + where + " — looks like there may be a path back to active authority.|Saw " + comp + " in the carrier registry" + where + ".|Noticed " + comp + " in the FMCSA filings" + where + ".}" + chr(10) + chr(10)
    # inactive / discontinued / cancelled / other
    return "{I came across " + comp + " in the FMCSA registry" + where + ".|Saw " + comp + " in the carrier registry" + where + " — curious whether you're still in trucking.|Noticed " + comp + " in the FMCSA filings" + where + ".}" + chr(10) + chr(10)


def _sentence_case_company(s):
    s = (s or "").strip()
    if s.isupper() or s.islower():
        return " ".join(w.upper() if w.lower() in ("llc", "inc", "usa") else w.capitalize() for w in s.split())
    return s


def enroll_in_sequence(conn: sqlite3.Connection, dot: str, sequence_id: int, keep_status: str = "follow_up") -> None:
    _ensure_schema(conn)
    try:
        em_row = conn.execute("SELECT email_address FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
        if em_row and is_filing_agent(conn, em_row["email_address"] or ""):
            n = shared_carrier_count(conn, em_row["email_address"] or "")
            record_event(conn, dot, "filing_agent_skip", "email", None, sequence_id, f"shared address ({n} carriers) — never auto-enrolled")
            return
    except Exception:
        pass
    step = conn.execute("SELECT delay_days FROM sequence_steps WHERE sequence_id=? ORDER BY step_order LIMIT 1", (sequence_id,)).fetchone()
    follow = (date.today() + timedelta(days=int(step["delay_days"] if step else 0))).isoformat()
    ts = now_iso()
    existing = conn.execute("SELECT dot_number, status FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    if existing:
        # compliance-first (n5-05 unsub pins): enrollment NEVER overwrites terminal
        # suppression statuses — no sequence, no follow-up scheduling, no status flip.
        if (existing["status"] or "") in ("unsubscribed", "do_not_contact", "suppressed"):
            record_event(conn, dot, "enroll_suppressed_skip", "email", None, sequence_id,
                         f"enrollment refused — lead is {existing['status']}")
            return
        conn.execute(
            "UPDATE outreach_leads SET sequence_id=?,current_step=0,next_follow_up=?,status=?,updated_at=? WHERE dot_number=?",
            (sequence_id, follow, keep_status, ts, dot),
        )
    else:
        conn.execute(
            "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,sequence_id,current_step,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (dot, keep_status, "reply-branch", "", follow, sequence_id, 0, ts, ts),
        )


OPTOUT_REPLY_RE = re.compile(r"\b(unsubscribe|remove me|stop emailing|do not contact|don't contact|opt.?out|leave me alone|take me off|don't email|stop contacting)\b", re.IGNORECASE)
CLASSIFY_PROMPT = """You classify replies to cold recruiting emails sent to trucking company owners.
The email offered: owner-operators run under the sender's 15-year MC authority, keep 88% of gross, dispatch and back-office included.

Classify the reply below into exactly one label:
- positive — interested, wants details/rates/application, asks questions about the offer, wants a call, says yes/maybe/tell me more
- not_interested — declines, says no thanks, already has a setup, not looking
- negative — hostile, angry, demands removal, threatens, says stop/unsubscribe/remove
- out_of_office — automatic reply, vacation, away
- question — asks something neutral that is neither interest nor rejection (e.g. who are you, how did you get my email)
- other — none of the above

Reply with ONLY the label, nothing else.

Subject: {subject}
Reply text:
{text}"""


GEMINI_MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.1-flash-lite"

def llm_generate(conn, prompt: str, temperature: float = 0.3, num_predict: int = 200) -> str:
    """Shared LLM call: prefers Gemini when a key is configured, falls back to local Ollama."""
    import urllib.request as ulr
    gemini_key = os.environ.get("GEMINI_API_KEY", "") or ""
    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
            payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": temperature, "maxOutputTokens": num_predict}}).encode()
            req = ulr.Request(url, data=payload, headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key})
            with ulr.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode())
            out = (data["candidates"][0]["content"]["parts"][0]["text"] or "").strip()
            if out:
                return out
        except Exception:
            pass
    try:
        payload = json.dumps({
            "model": get_setting(conn, "llm_ollama_model") or "qwen2.5:1.5b",
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": num_predict},
        }).encode()
        req = ulr.Request("http://localhost:11434/api/generate", data=payload, headers={"Content-Type": "application/json"})
        with ulr.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode())
        return (data.get("response") or "").strip()
    except Exception:
        return ""

def llm_classify_reply(conn, subject: str, text: str) -> str:
    valid = ["positive", "negative", "not_interested", "ooo", "wrong_person"]
    snippet = re.sub(r"\s+", " ", (text or "")[:1500]).strip()
    if len(snippet) < 3:
        return ""
    prompt = (
        "Classify this email reply into exactly one category: positive, negative, not_interested, ooo, wrong_person.\n"
        "positive = interested, wants details/terms, asks questions about the offer, describes their equipment or situation as relevant, agrees to next steps.\n"
        "not_interested = declines politely, says no thanks, OR explains they are not a fit (different equipment type, different freight, not an owner-operator, retired, sold the truck).\n"
        "negative = hostile, angry, demands removal, threatens complaints or legal action.\n"
        "ooo = ONLY automated absence messages (out of office, on vacation, automatic reply). A human writing about their business is NEVER ooo.\n"
        "wrong_person = says you reached the wrong person or the company is not theirs.\n"
        "Reply with ONLY the category word.\n\nEmail:\n" + snippet
    )
    out = llm_generate(conn, prompt, temperature=0, num_predict=16).strip().lower().strip(". ")
    m = re.match(r"^(positive|negative|not_interested|ooo|wrong_person)\b", out)
    return m.group(1) if m else ""



def decode_mime_header(raw: str) -> str:
    """Decode RFC2047 encoded-word headers (=?UTF-8?Q?...?=) into readable text."""
    try:
        from email.header import decode_header, make_header
        return str(make_header(decode_header(raw or "")))
    except Exception:
        return raw or ""


_QUOTE_CUT_RE = re.compile(
    r"^(On .{0,120}wrote:?\s*$|_{5,}\s*$|-{5,}\s*$|----\s*original message\s*-{0,}|"
    r"get outlook for|sent from my|from:\s+\S.*|sent:\s+\S.*|to:\s+\S.*|subject:\s+\S.*|"
    r"\[cid:|caUTION|be careful with this message|this message was sent from|newly registered domain)",
    re.IGNORECASE,
)


def strip_quoted_reply(text: str) -> str:
    """Keep only what the human actually typed: cut at the first quote marker
    (>, 'On ... wrote:', Outlook separator lines, Original Message banners, mail-client footers,
    security-gateway banners). Critical: if our own quoted 'Unsubscribe:' footer survives,
    negative classification can fire on anyone who merely replies."""
    out: list[str] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith(">"):
            break
        if _QUOTE_CUT_RE.match(s):
            break
        if re.match(r"^unsubscribe\s*:\s*https?://", s, re.IGNORECASE):
            continue  # our own footer echoed inline — never human intent
        out.append(line)
    return "\n".join(out).strip()


def _build_invisible_translate_tables():
    """One-time enumeration of invisible/non-printing characters into str.translate
    tables — the per-message normalization then runs at C speed instead of a python
    char-by-char loop, which cost ~1.6s per 10MB of body and stalled production
    ingest/dispatch on oversized mail (2026-12-30 incident)."""
    import unicodedata
    strip: dict[int, None] = {}
    zw_space: dict[int, str] = {}
    for cp in range(0x110000):
        cat = unicodedata.category(chr(cp))
        if cat == "Cf":
            strip[cp] = None
            zw_space[cp] = " "
        elif cat == "Cc" and chr(cp) not in "\t\n\r\x0b\x0c":
            strip[cp] = None
            zw_space[cp] = None
    return strip, zw_space


_INVISIBLE_STRIP_TABLE, _INVISIBLE_ZW_TABLE = _build_invisible_translate_tables()


def _norm_for_intent_match(text: str) -> str:
    """Normalize reply text BEFORE intent-regex matching so evasion tricks can't
    slip opt-outs past suppression (n5-01 OC-2 compliance-critical pins):
    - zero-width / invisible format chars removed ("unsub\u200bscribe")
    - all whitespace runs collapsed to single spaces ("stop  emailing", tabs)
    - common Cyrillic/Greek homoglyphs folded to ASCII lookalikes
    Matching only — the stored reply text is never modified."""
    import unicodedata
    import html as _htmlmod
    if not text:
        return ""
    t = _htmlmod.unescape(text)  # unsub&#115;cribe -> unsubscribe (n5-06 OC-19 B5)
    t = unicodedata.normalize("NFKC", t)
    # strip invisible format chars (Cf) AND non-whitespace control chars (Cc) —
    # NUL/embedded controls split opt-out words past the matcher (n5-06 OC-19 B4)
    t = t.translate(_INVISIBLE_STRIP_TABLE)
    t = re.sub(r"\s+", " ", t)
    homo = str.maketrans({
        "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c",
        "\u0445": "x", "\u0456": "i", "\u0458": "j", "\u04cf": "l", "\u044d": "e",
        "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0397": "H", "\u0399": "I",
        "\u039a": "K", "\u039c": "M", "\u039d": "N", "\u039f": "O", "\u03a1": "P",
        "\u03a4": "T", "\u03a7": "X", "\u03b1": "a", "\u03b5": "e", "\u03b9": "i",
        "\u03ba": "k", "\u03bf": "o", "\u03c1": "p", "\u03c4": "t", "\u03c7": "x",
        "\u00e0": "a", "\u00e8": "e", "\u00ec": "i", "\u00f2": "o", "\u00f9": "u",
    })
    return t.translate(homo)




def _decode_part_text(part) -> str:
    """Decode one MIME part to text with transport-parity rules (n5-06 OC-19):
    - base64 CTE strictly validated: a LYING base64 declaration over plaintext
      falls back to scanning the raw payload instead of decoding to garbage (B3)
    - charset honored with utf-8 fallback"""
    import base64
    import binascii
    payload = part.get_payload(decode=False)
    if payload is None:
        return ""
    if isinstance(payload, list):
        return ""
    cte = (part.get("Content-Transfer-Encoding") or "").lower().strip()
    raw = b""
    if cte == "base64":
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", payload), validate=True)
        except (binascii.Error, ValueError):
            raw = payload.encode("utf-8", "ignore")  # lying CTE — scan as plain text
    else:
        try:
            raw = part.get_payload(decode=True)
            if raw is None:
                raw = payload.encode("utf-8", "ignore")
        except Exception:
            raw = payload.encode("utf-8", "ignore")
    if isinstance(raw, str):
        return raw
    charset = part.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset, "ignore")
    except (LookupError, TypeError):
        return raw.decode("utf-8", "ignore")


def _extract_reply_text(msg) -> str:
    """Classifier-visible text of an inbound message, shared by IMAP and S3 paths.
    text/plain parts concatenated; when NO plain part exists, text/html parts are
    tag-stripped as fallback — an opt-out the sender wrote must be scannable
    regardless of their mail client's structure (n5-06 OC-19 B2)."""
    import html as _htmlmod
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                plain_parts.append(_decode_part_text(part))
            elif ctype == "text/html":
                html_parts.append(_decode_part_text(part))
    else:
        if msg.get_content_type() == "text/html":
            html_parts.append(_decode_part_text(msg))
        else:
            plain_parts.append(_decode_part_text(msg))
    text = "\n".join(pp for pp in plain_parts if pp)
    if not text.strip() and html_parts:
        stripped = re.sub(r"<[^>]*>", " ", "\n".join(html_parts))
        text = _htmlmod.unescape(stripped)
    return text

# broadened n5-01 (OC-1 pins): covers "opt me out", "do not email", "remove us",
# "no more emails", "please stop", hyphenated un-subscribe — missing a real opt-out
# is a CAN-SPAM violation; a rare false positive costs one warm lead. compliance-first.
# Total ingest body bound shared by IMAP and S3 paths (n5-06 OC-18): without a TOTAL cap,
# transport decided classification — IMAP capped per-part (bypassable via multipart),
# S3 not at all — and a tail-injected opt-out past the cap flipped suppression either way.
MAX_INGEST_BODY_CHARS = 20000


NEGATIVE_REPLY_RE = re.compile(r"\b(un-?subscribe|remove (me|us)|not interested|stop emailing|do not contact|don't contact|do not email|no thanks|opt.?out|opt (me|us) out|wrong person|leave (me|us) alone|stop contacting|take (me|us) off|don't email|no more emails?|please stop)\b|^\s*stop\s*[.!]*\s*$", re.IGNORECASE)
OOO_REPLY_RE = re.compile(r"out of office|automatic reply|auto-?reply|on vacation|away from (the )?office|will return|maternity leave|paternity leave|limited access to (my )?email|currently out of the office|en vacances|fuera de la oficina", re.I)
POSITIVE_REPLY_RE = re.compile(r"\b(interested|send (me |us )?(over |the )?(details|info|information|terms)|tell me more|sounds good|let'?s talk|call me|sign me up|how do (i|we) (start|sign up|get started)|when can (i|we) start|yes[,!.\s]|i'?m in|count me in|more details|what are the terms|how does it work|how much|what('s| is| are) the (rate|rates|cost|price|pricing|fee|percentage|split)|what do (i|you) need|send (me )?(the )?(application|paperwork|contract)|where do i sign|pricing\??|still have (spots|trucks|openings))\b", re.IGNORECASE)


def _match_variants(text: str):
    """Yield normalized variants for matching: zero-width chars removed entirely
    (unsub\\u200bscribe -> unsubscribe) AND treated as word boundaries
    (remove\\u200bme -> remove me). Either variant matching counts — a sender
    can't evade by placement (n5-01 OC-3 zero-width pin)."""
    import unicodedata
    base = _norm_for_intent_match(text or "")
    yield base
    zw = unicodedata.normalize("NFKC", text or "").translate(_INVISIBLE_ZW_TABLE)
    zw = re.sub(r"\s+", " ", zw)
    yield zw


def _squash_pattern(pat: str) -> str:
    """Remove literal spaces and word-boundary anchors so the pattern can match
    text whose whitespace was entirely removed — catches word-internal splits a
    wrapped/plaintext reply produces naturally: 'unsubscri\nbe', 'unsubscri be'
    (n5-06 OC-19 B5). Additional pass only; never replaces the anchored match."""
    return pat.replace(" ", "").replace("\\b", "")


NEGATIVE_REPLY_RE_SQ = re.compile(_squash_pattern(NEGATIVE_REPLY_RE.pattern), re.IGNORECASE)
POSITIVE_REPLY_RE_SQ = re.compile(_squash_pattern(POSITIVE_REPLY_RE.pattern), re.IGNORECASE)


def _squashed(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _neg_search(text: str) -> bool:
    variants = list(_match_variants(text))
    if any(NEGATIVE_REPLY_RE.search(v) for v in variants):
        return True
    sq = _squashed(variants[0] if variants else "")
    return bool(sq) and bool(NEGATIVE_REPLY_RE_SQ.search(sq))


def _neg_search_combined(fresh_text: str, subject: str) -> bool:
    """Per-field OR combined match — catches split attacks ('remove' in subject,
    'me' in body) that evade per-field matching (n5-01 OC-1 pin)."""
    if _neg_search(fresh_text) or _neg_search(subject):
        return True
    return _neg_search((subject or "") + " " + (fresh_text or ""))


def _pos_search(text: str) -> bool:
    # NO squashed pass here — asymmetry is deliberate (self-analysis n5 batch3):
    # a missed negative is a compliance violation, so negative matching gets the
    # aggressive squashed pass. A missed positive costs little (reply stays neutral
    # for operator triage), while a squashed FALSE positive flips status/branching/
    # notifications — e.g. "Keyes, Inc" squashed contains "yes," — so positive
    # matching stays boundary-anchored only.
    return any(POSITIVE_REPLY_RE.search(v) for v in _match_variants(text))

def _ambiguous_quoted_chain(fresh_text: str) -> bool:
    """True when positive intent is in the FIRST blank-line-separated block but
    negative/opt-out phrases appear ONLY in later blocks — the quoted-chain
    leakage pattern OC-15 documented (unmarked quoted text survives stripping).
    Such replies must be neither auto-suppressed (warm-lead loss) nor
    auto-positive (compliance risk) — they route to LLM/operator review."""
    blocks = re.split(r"\n\s*\n", (fresh_text or "").strip())
    if len(blocks) < 2:
        return False
    first, rest = blocks[0], "\n".join(blocks[1:])
    return (_pos_search(first)
            and not _neg_search(first)
            and _neg_search(rest))



def send_window_open(settings: dict[str, str]) -> bool:
    start = (settings.get("send_window_start") or "").strip()
    end = (settings.get("send_window_end") or "").strip()
    if not start or not end:
        return True
    from app.clock import now_utc
    # business-timezone doctrine: the window is a BUSINESS-hours concept — evaluate it in
    # America/Chicago, not UTC. before this fix the 08:00-18:00 window actually ran 2am-noon
    # Chicago time, and unknown-state recipients (who fall back to this check in the send
    # path) were gated by the shifted window.
    try:
        from zoneinfo import ZoneInfo
        now = now_utc().replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Chicago"))
    except Exception:
        now = now_utc()
    if (settings.get("send_weekdays_only") or "0") == "1" and now.weekday() >= 5:
        return False
    try:
        sh, sm = (int(x) for x in start.split(":"))
        eh, em = (int(x) for x in end.split(":"))
    except Exception:
        return True
    current = now.hour * 60 + now.minute
    return sh * 60 + sm <= current <= eh * 60 + em


STATE_TZ = {
    "CT": "America/New_York", "ME": "America/New_York", "VT": "America/New_York", "NH": "America/New_York",
    "MA": "America/New_York", "RI": "America/New_York", "NY": "America/New_York", "NJ": "America/New_York",
    "PA": "America/New_York", "DE": "America/New_York", "MD": "America/New_York", "DC": "America/New_York",
    "WV": "America/New_York", "VA": "America/New_York", "NC": "America/New_York", "SC": "America/New_York",
    "GA": "America/New_York", "FL": "America/New_York", "OH": "America/New_York", "MI": "America/New_York",
    "IN": "America/New_York", "KY": "America/New_York",
    "WI": "America/Chicago", "IL": "America/Chicago", "MN": "America/Chicago", "IA": "America/Chicago",
    "MO": "America/Chicago", "AR": "America/Chicago", "LA": "America/Chicago", "MS": "America/Chicago",
    "AL": "America/Chicago", "OK": "America/Chicago", "KS": "America/Chicago", "NE": "America/Chicago",
    "SD": "America/Chicago", "ND": "America/Chicago", "TX": "America/Chicago", "TN": "America/Chicago",
    "MT": "America/Denver", "WY": "America/Denver", "UT": "America/Denver", "CO": "America/Denver",
    "NM": "America/Denver", "ID": "America/Denver", "AZ": "America/Phoenix",
    "WA": "America/Los_Angeles", "OR": "America/Los_Angeles", "CA": "America/Los_Angeles", "NV": "America/Los_Angeles",
    "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}


def recipient_tz(state: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(STATE_TZ.get((state or "").strip().upper(), "America/Chicago"))
    except Exception:
        return None


def recipient_window(settings: dict[str, str], state: str):
    start = (settings.get("send_window_start") or "").strip()
    end = (settings.get("send_window_end") or "").strip()
    if not start or not end:
        return True, None
    tz = recipient_tz(state)
    if tz is None:
        return send_window_open(settings), None
    try:
        sh, sm = (int(x) for x in start.split(":"))
        eh, em = (int(x) for x in end.split(":"))
    except Exception:
        return True, None
    weekdays_only = (settings.get("send_weekdays_only") or "0") == "1"
    from app.clock import now_utc
    now_local = now_utc().replace(tzinfo=timezone.utc).astimezone(tz)
    for day_offset in range(0, 9):
        day = now_local.date() + timedelta(days=day_offset)
        if weekdays_only and day.weekday() >= 5:
            continue
        open_dt = datetime(day.year, day.month, day.day, sh, sm, tzinfo=tz)
        close_dt = datetime(day.year, day.month, day.day, eh, em, tzinfo=tz)
        if open_dt <= now_local <= close_dt and day_offset == 0:
            return True, None
        if open_dt > now_local:
            return False, open_dt
    return False, None


def extract_emails(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text or "")



def next_business_day(d: date) -> date:
    out = d + timedelta(days=1)
    while out.weekday() >= 5:
        out += timedelta(days=1)
    return out


def sending_policy(conn, when=None) -> dict:
    """Configurable weekend/weekday sending policy (spec phase 6) — hidden hardcoded rules
    become visible settings. Keys: sched_we_first_touch / sched_we_followup for Sat+Sun,
    sched_wd_first_touch / sched_wd_followup for Mon-Fri. Defaults preserve the operator's
    Dec 11 directive: first-touches flow on weekends, follow-ups Mon-Fri only."""
    if when is None:
        try:
            from zoneinfo import ZoneInfo
            wd = datetime.now(ZoneInfo("America/Los_Angeles")).weekday()
        except Exception:
            wd = datetime.utcnow().weekday()
    else:
        # business policy is evaluated in America/Los_Angeles — an explicit timestamp in
        # any other timezone must be normalized BEFORE weekday/holiday evaluation, or
        # friday-afternoon-LA becomes saturday-UTC and the wrong policy applies (OC-2's
        # characterization proof, approval batch item 2). naive input means business-local
        # wall clock — the semantic the test corpus was written against.
        try:
            from zoneinfo import ZoneInfo
            _la = ZoneInfo("America/Los_Angeles")
            _when = when if when.tzinfo is not None else when.replace(tzinfo=_la)
            when = _when.astimezone(_la)
        except Exception:
            pass
        wd = when.weekday()
    weekend = wd >= 5
    prefix = "sched_we_" if weekend else "sched_wd_"
    ft_default = "1"
    fup_default = "0" if weekend else "1"
    ft = (get_setting(conn, prefix + "first_touch", ft_default) or ft_default) in ("1", "true", "yes", "on")
    fup = (get_setting(conn, prefix + "followup", fup_default) or fup_default) in ("1", "true", "yes", "on")
    # per-day-of-week overrides (spec phase 6): sched_mon_first_touch / sched_fri_followup etc
    # take precedence over the weekday/weekend group setting when explicitly configured
    day_name = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][wd]
    day_ft = get_setting(conn, "sched_" + day_name + "_first_touch", "")
    day_fup = get_setting(conn, "sched_" + day_name + "_followup", "")
    if day_ft != "":
        ft = day_ft in ("1", "true", "yes", "on")
    if day_fup != "":
        fup = day_fup in ("1", "true", "yes", "on")
    # holiday calendar: YYYY-MM-DD comma list in sched_holidays — treated as weekend policy
    # unless a per-day override exists. trucking reality: nobody answers email christmas morning.
    try:
        hol_raw = get_setting(conn, "sched_holidays", "") or ""
        holidays = {h.strip() for h in hol_raw.split(",") if h.strip()}
        if when is not None:
            today_str = when.strftime("%Y-%m-%d")
        else:
            try:
                from zoneinfo import ZoneInfo
                today_str = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
            except Exception:
                today_str = datetime.utcnow().strftime("%Y-%m-%d")
        is_holiday = today_str in holidays
    except Exception:
        is_holiday = False
    if is_holiday and day_ft == "" and day_fup == "":
        ft = (get_setting(conn, "sched_we_first_touch", ft_default) or ft_default) in ("1", "true", "yes", "on")
        fup = (get_setting(conn, "sched_we_followup", "0") or "0") in ("1", "true", "yes", "on")
    return {
        "weekend": weekend,
        "day": day_name,
        "holiday": is_holiday,
        "first_touch": ft,
        "followup": fup,
    }

def us_weekend_now() -> bool:
    """Weekend test in US Pacific time — recipients are US carriers, so PT better
    approximates their actual saturday/sunday than server UTC does."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles")).weekday() >= 5
    except Exception:
        return datetime.utcnow().weekday() >= 5


def weekday_only(d: date) -> date:
    """Push weekend dates forward to Monday — follow-up sequence steps only
    land Mon-Fri (owner-operators read email on weekends, so weekends are
    reserved for first touches per operator directive)."""
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
MONTHS.update({m[:3]: v for m, v in list(MONTHS.items())})
WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}


def parse_ooo_return_date(text: str, now: datetime | None = None) -> date | None:
    """Extract a return date from out-of-office text. Returns a date or None."""
    now = now or datetime.utcnow()
    t = (text or "").lower()
    # month-name dates: "january 5", "jan 5th", "5 january", with optional year
    m = re.search(r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?", t)
    if not m:
        m2 = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)", t)
        if m2:
            mon = MONTHS.get(m2.group(2).rstrip("."), 0)
            if mon:
                year, day = now.year, int(m2.group(1))
                try:
                    cand = date(year, mon, day)
                    if cand < now.date():
                        cand = date(year + 1, mon, day)
                    return cand
                except ValueError:
                    pass
    else:
        mon = MONTHS.get(m.group(1).rstrip("."), 0)
        if mon:
            day = int(m.group(2))
            year = int(m.group(3)) if m.group(3) else now.year
            try:
                cand = date(year, mon, day)
                if cand < now.date() and not m.group(3):
                    cand = date(year + 1, mon, day)
                return cand
            except ValueError:
                pass
    # numeric: 12/15 or 12/15/2026
    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t)
    if m:
        mon, day = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else now.year
        if year < 100:
            year += 2000
        try:
            cand = date(year, mon, day)
            if cand < now.date() and not m.group(3):
                cand = date(year + 1, mon, day)
            if 1 <= mon <= 12:
                return cand
        except ValueError:
            pass
    # bare ordinal day: "back on the 5th", "returning the 12th"
    m = re.search(r"(?:^|\s)(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)(?:\s|$)", t)
    if m:
        day = int(m.group(1))
        try:
            cand = date(now.year, now.month, day)
            if cand <= now.date():
                if now.month == 12:
                    cand = date(now.year + 1, 1, day)
                else:
                    cand = date(now.year, now.month + 1, day)
            return cand
        except ValueError:
            pass
    # weekday: "back monday", "returning on friday"
    m = re.search(r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)", t)
    if m:
        target = WEEKDAYS[m.group(1)]
        cand = now.date() + timedelta(days=1)
        while cand.weekday() != target:
            cand += timedelta(days=1)
        return cand
    return None


def ooo_resume_dt(conn: sqlite3.Connection, text: str) -> datetime:
    """Resume datetime: parsed return date + 1 business day, else pause-days fallback, capped."""
    pause_days = int(get_setting(conn, "ooo_pause_days") or 10)
    max_days = int(get_setting(conn, "ooo_max_days") or 30)
    now = datetime.utcnow()
    parsed = parse_ooo_return_date(text, now)
    if parsed and parsed > now.date():
        resume = datetime.combine(next_business_day(parsed), datetime.min.time()) + timedelta(hours=9)
    else:
        resume = now + timedelta(days=pause_days)
    cap = now + timedelta(days=max_days)
    return min(resume, cap)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    for stmt in (
        "ALTER TABLE outreach_leads ADD COLUMN paused_until TEXT",
        "ALTER TABLE sent_messages ADD COLUMN bounce_detail TEXT NOT NULL DEFAULT ''",
        "CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, objective TEXT, statuses_include TEXT, statuses_exclude TEXT, min_fit TEXT, sequence_id INTEGER, enrollment_limit INTEGER, send_schedule TEXT, owner TEXT, active INTEGER DEFAULT 1, version INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT)",
        "ALTER TABLE outreach_leads ADD COLUMN campaign_id INTEGER",
        "ALTER TABLE replies ADD COLUMN responded_at TEXT",
        "ALTER TABLE replies ADD COLUMN drafted_reply TEXT",
        "ALTER TABLE replies ADD COLUMN resolved_at TEXT",
        "ALTER TABLE replies ADD COLUMN resolved_by TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE replies ADD COLUMN resolution_type TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE replies ADD COLUMN resolution_note TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_replies_resolved_at ON replies(resolved_at)",
                "ALTER TABLE replies ADD COLUMN worked_at TEXT",
        "ALTER TABLE outreach_leads ADD COLUMN duplicate_of TEXT",
        "ALTER TABLE sent_messages ADD COLUMN ooo_at TEXT",
        "ALTER TABLE sent_messages ADD COLUMN campaign_id INTEGER",
        "CREATE TABLE IF NOT EXISTS email_carrier_counts (email TEXT PRIMARY KEY, carriers INTEGER NOT NULL DEFAULT 0, rebuilt_at TEXT)",
        """CREATE TABLE IF NOT EXISTS hold_deferrals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, hold_key TEXT NOT NULL,
            dot_number TEXT NOT NULL, queue_id INTEGER,
            original_next_follow_up TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, restored_at TEXT)""",
        """CREATE TABLE IF NOT EXISTS unsubscribe_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_message_id INTEGER,
            recipient TEXT NOT NULL DEFAULT '',
            dot_number TEXT NOT NULL DEFAULT '',
            sender_account_id INTEGER,
            sender_email TEXT NOT NULL DEFAULT '',
            sender_domain TEXT NOT NULL DEFAULT '',
            campaign_id INTEGER,
            kind TEXT NOT NULL DEFAULT 'confirmed',
            source TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(sent_message_id)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_unsub_events_sender ON unsubscribe_events(sender_account_id)",
        "CREATE INDEX IF NOT EXISTS idx_unsub_events_domain ON unsubscribe_events(sender_domain)",
        """CREATE TABLE IF NOT EXISTS send_attempts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER NOT NULL,
            correlation_id TEXT NOT NULL,
            attempt_n INTEGER NOT NULL DEFAULT 1,
            recipient TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            finished_at TEXT,
            outcome TEXT NOT NULL DEFAULT '',
            provider_message_id TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT ''
        )""",
        "CREATE INDEX IF NOT EXISTS idx_send_attempts_queue ON send_attempts(queue_id)",
        """CREATE TABLE IF NOT EXISTS carrier_state(
            dot_number TEXT PRIMARY KEY,
            authority_status TEXT NOT NULL DEFAULT '',
            power_units TEXT NOT NULL DEFAULT '',
            freight_tags TEXT NOT NULL DEFAULT '',
            first_seen TEXT NOT NULL DEFAULT '',
            last_seen TEXT NOT NULL DEFAULT ''
        )""",
        """CREATE TABLE IF NOT EXISTS opportunity_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT NOT NULL,
            event_kind TEXT NOT NULL,
            prior_value TEXT NOT NULL DEFAULT '',
            current_value TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'registry_diff',
            event_date TEXT NOT NULL DEFAULT '',
            observed_at TEXT NOT NULL DEFAULT '',
            confidence TEXT NOT NULL DEFAULT 'medium',
            dedupe_key TEXT NOT NULL DEFAULT '',
            owner TEXT NOT NULL DEFAULT '',
            worked_at TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            UNIQUE(dedupe_key)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_opportunity_kind ON opportunity_events(event_kind)",
        """CREATE TABLE IF NOT EXISTS recruiting_facts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT NOT NULL,
            event_kind TEXT NOT NULL,
            event_date TEXT NOT NULL,
            amount REAL,
            source TEXT NOT NULL DEFAULT 'csv_import',
            campaign_id INTEGER,
            sequence_id INTEGER,
            authority_at_enrollment TEXT NOT NULL DEFAULT '',
            phy_state TEXT NOT NULL DEFAULT '',
            equipment TEXT NOT NULL DEFAULT '',
            recruiter TEXT NOT NULL DEFAULT '',
            import_batch TEXT NOT NULL DEFAULT '',
            dedupe_key TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            UNIQUE(dedupe_key)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_recruiting_facts_dot ON recruiting_facts(dot_number)",
        "CREATE INDEX IF NOT EXISTS idx_recruiting_facts_kind ON recruiting_facts(event_kind)",
        """CREATE TABLE IF NOT EXISTS import_batches(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL DEFAULT '',
            imported_at TEXT NOT NULL DEFAULT '',
            rows_total INTEGER NOT NULL DEFAULT 0,
            rows_imported INTEGER NOT NULL DEFAULT 0,
            rows_unmatched INTEGER NOT NULL DEFAULT 0,
            rows_duplicate INTEGER NOT NULL DEFAULT 0,
            provenance TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'preview'
        )""",
        """CREATE TABLE IF NOT EXISTS recipient_permissions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT 'email',
            purpose TEXT NOT NULL DEFAULT 'recruiting',
            status TEXT NOT NULL DEFAULT 'unknown',
            source TEXT NOT NULL DEFAULT '',
            proof_ref TEXT NOT NULL DEFAULT '',
            effective_ts TEXT NOT NULL DEFAULT '',
            expiry_ts TEXT NOT NULL DEFAULT '',
            withdrawn_ts TEXT NOT NULL DEFAULT '',
            withdrawal_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )""",
        """CREATE TABLE IF NOT EXISTS enrollment_runs(
            id INTEGER PRIMARY KEY AUTOINCREMENT, trigger TEXT, state TEXT,
            requested INTEGER, budget INTEGER, enrolled INTEGER, skipped INTEGER,
            category_dist TEXT, exclusion_reasons TEXT, error TEXT,
            started_at TEXT, finished_at TEXT, duration_sec REAL)""",
    ):
        try:
            conn.execute(stmt)
        except Exception:
            pass

    # append-only migration (spec 01.4 compliance evidence): pre-migration tables carry
    # UNIQUE(contact,channel,purpose) with upsert semantics, so every re-withdrawal or
    # re-import silently overwrote the prior evidence row. rebuild without the constraint;
    # history rows are preserved verbatim into the append-only shape.
    try:
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='recipient_permissions'").fetchone()
        if ddl and "UNIQUE" in (ddl[0] or "").upper():
            conn.execute("""CREATE TABLE recipient_permissions_appendonly(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contact TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'email',
                purpose TEXT NOT NULL DEFAULT 'recruiting',
                status TEXT NOT NULL DEFAULT 'unknown',
                source TEXT NOT NULL DEFAULT '',
                proof_ref TEXT NOT NULL DEFAULT '',
                effective_ts TEXT NOT NULL DEFAULT '',
                expiry_ts TEXT NOT NULL DEFAULT '',
                withdrawn_ts TEXT NOT NULL DEFAULT '',
                withdrawal_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            )""")
            conn.execute("INSERT INTO recipient_permissions_appendonly SELECT * FROM recipient_permissions")
            conn.execute("DROP TABLE recipient_permissions")
            conn.execute("ALTER TABLE recipient_permissions_appendonly RENAME TO recipient_permissions")
            conn.commit()
    except Exception as _mig_exc:
        print(f"PERMISSION LEDGER MIGRATION ERROR: {_mig_exc}", flush=True)


def rebuild_email_counts(conn: sqlite3.Connection) -> int:
    """One-pass rebuild of normalized email -> carrier count from the fmcsa registry.
    Called after ingest/refresh and lazily when the table is empty."""
    _reg_clock(conn)
    _ensure_schema(conn)
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    try:
        conn.execute("DELETE FROM email_carrier_counts")
        conn.execute(
            "INSERT INTO email_carrier_counts(email,carriers,rebuilt_at) "
            "SELECT lower(trim(email_address)), count(*), clockts() FROM fmcsa.leads "
            "WHERE email_address IS NOT NULL AND trim(email_address) != '' GROUP BY lower(trim(email_address))"
        )
        conn.commit()
        row = conn.execute("SELECT count(*) c FROM email_carrier_counts").fetchone()
        return int(row["c"] or 0) if row else 0
    except Exception as exc:
        print(f"email counts rebuild error: {exc}", flush=True)
        return 0


def _email_counts_ready(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT count(*) c FROM email_carrier_counts").fetchone()
        return bool(row and int(row["c"] or 0) > 1000)
    except Exception:
        return False


def shared_carrier_count(conn: sqlite3.Connection, email: str) -> int:
    """How many fmcsa lead records share this email (filing-agent detection)."""
    em = (email or "").strip().lower()
    if not em or "@" not in em:
        return 0
    _ensure_schema(conn)
    try:
        row = conn.execute("SELECT carriers c FROM email_carrier_counts WHERE email=?", (em,)).fetchone()
        if row is not None:
            return int(row["c"] or 0)
        if _email_counts_ready(conn):
            return 0
    except Exception:
        pass
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    try:
        row = conn.execute("SELECT count(*) c FROM fmcsa.leads WHERE lower(trim(email_address))=?", (em,)).fetchone()
        return int(row["c"] or 0) if row else 0
    except Exception:
        return 0


def is_filing_agent(conn: sqlite3.Connection, email: str) -> bool:
    """Detect filing agents (services that file FMCSA paperwork for many unrelated carriers)
    WITHOUT false-flagging family operators who legitimately run 2-6 of their own carriers
    under one personal email. Discriminator: filing agents file for UNRELATED carriers —
    different phones, officers, addresses. Family clusters share phone/officer/zip."""
    em = (email or "").strip().lower()
    if not em or "@" not in em:
        return False
    threshold = int(get_setting(conn, "shared_address_threshold") or 3)
    count = shared_carrier_count(conn, em)
    if count < max(2, threshold):
        return False
    if count >= 8:
        return True  # nobody legitimately operates 8+ separate FMCSA carriers
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        return count >= max(2, threshold)
    try:
        rows = conn.execute(
            "SELECT phone, cell_phone, company_officer, phy_zip FROM fmcsa.leads WHERE lower(trim(email_address))=? LIMIT 30",
            (em,),
        ).fetchall()
    except Exception:
        return count >= max(2, threshold)
    if len(rows) < 2:
        return count >= max(2, threshold)  # registry data unavailable — trust the count
    total = len(rows)

    def majority(values):
        vals = [v for v in values if v]
        if not vals:
            return False
        top = max(vals.count(x) for x in set(vals))
        return top / total >= 0.5

    def norm_phone(p):
        digits = re.sub(r"\D", "", p or "")
        return digits[-10:] if len(digits) >= 10 else ""

    phones = [norm_phone(r["phone"]) or norm_phone(r["cell_phone"]) for r in rows]
    officers = [re.sub(r"\s+", " ", (r["company_officer"] or "").strip().lower()) for r in rows]
    zips = [(r["phy_zip"] or "").strip()[:5] for r in rows]
    # zip is deliberately NOT standalone family evidence: unrelated carriers hiring a local
    # filing agent cluster in the same metro zips. only shared phone/officer prove family.
    if majority(phones) or majority(officers):
        return False  # same-owner family cluster — these are prime targets, not agents
    return True


def _parse_dt(value: str) -> datetime | None:
    v = (value or "").strip().replace("Z", "").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v[:len(fmt) + 2], fmt) if fmt != "%Y-%m-%d" else datetime.strptime(v[:10], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None


def pause_steps_for_ooo(conn: sqlite3.Connection, dot: str, resume: datetime) -> int:
    """Shift every pending step by the SAME offset so original spacing is preserved."""
    now = datetime.utcnow()
    offset = resume - now
    if offset.total_seconds() < 0:
        offset = timedelta(0)
    rows_pending = conn.execute("SELECT id, scheduled_at FROM send_queue WHERE dot_number=? AND status='pending' ORDER BY step_order", (dot,)).fetchall()
    ts = now_iso()
    resume_str = resume.date().isoformat()
    for r in rows_pending:
        orig = _parse_dt(r["scheduled_at"] or "") or now
        new_dt = orig + offset
        conn.execute(
            "UPDATE send_queue SET scheduled_at=?,error=?,updated_at=? WHERE id=?",
            (iso_z(new_dt), f"ooo: paused until {resume_str}", ts, r["id"]),
        )
    return len(rows_pending)


def match_thread_dot(conn: sqlite3.Connection, msg) -> str:
    """Match an inbound reply to the original lead via In-Reply-To/References headers
    against stored RFC Message-IDs. Alias-proof: works even when the prospect replies
    from a different address than the one we sent to."""
    refs = ((msg.get("In-Reply-To") or "") + " " + (msg.get("References") or ""))[:4000]
    for rid in re.findall(r"<[^<>\s]+>", refs)[:6]:
        try:
            row = conn.execute("SELECT dot_number FROM sent_messages WHERE rfc_message_id=? AND status='sent' LIMIT 1", (rid,)).fetchone()
        except Exception:
            row = None
        if row:
            return row["dot_number"]
    return ""


def normalize_plus_address(email: str) -> str:
    """user+tag@example.com -> user@example.com for reply matching only."""
    e = (email or "").strip().lower()
    if "@" not in e:
        return e
    local, dom = e.rsplit("@", 1)
    if "+" in local:
        local = local.split("+", 1)[0]
    return local + "@" + dom


def mark_reply_by_dot(conn: sqlite3.Connection, dot: str, sender: str, ooo: bool, text: str = "") -> str:
    _ensure_schema(conn)
    """Header-verified reply: same effects as mark_reply/mark_reply_ooo but keyed on the
    thread-matched dot instead of the sender address."""
    match = conn.execute(
        "SELECT * FROM sent_messages WHERE dot_number=? AND status='sent' ORDER BY id DESC LIMIT 1",
        (dot,),
    ).fetchone()
    if not match:
        return ""
    ts = now_iso()
    if ooo:
        conn.execute("UPDATE sent_messages SET ooo_at=? WHERE id=? AND ooo_at IS NULL", (ts, match["id"]))
        resume = ooo_resume_dt(conn, text)
        n = pause_steps_for_ooo(conn, dot, resume)
        record_event(conn, dot, "ooo_auto", "email", match["template_id"], match["sequence_id"], f"Out-of-office from {sender} (thread-matched) — paused, {n} steps shifted")
        return dot
    conn.execute("UPDATE sent_messages SET replied_at=? WHERE id=? AND replied_at IS NULL", (ts, match["id"]))
    existing = conn.execute("SELECT dot_number, status FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    if existing:
        # compliance-first (n5-05 unsub pins): a reply NEVER resurrects compliance-terminal
        # statuses — unsubscribed/do_not_contact survive any inbound mail; only an operator
        # can reverse them.
        if (existing["status"] or "") not in ("unsubscribed", "do_not_contact", "suppressed"):
            conn.execute("UPDATE outreach_leads SET status='replied',updated_at=? WHERE dot_number=?", (ts, dot))
        else:
            conn.execute("UPDATE outreach_leads SET updated_at=? WHERE dot_number=?", (ts, dot))
    else:
        conn.execute(
            "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (dot, "replied", "inbox-monitor", "", ts, ts),
        )
    conn.execute("UPDATE send_queue SET status='cancelled',error='recipient replied',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
    record_event(conn, dot, "reply_detected", "email", match["template_id"], match["sequence_id"], f"Reply from {sender} (thread-matched alias)")
    return dot


def mark_reply(conn: sqlite3.Connection, sender: str) -> str:
    _ensure_schema(conn)
    match = conn.execute(
        "SELECT * FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' ORDER BY id DESC LIMIT 1",
        (sender,),
    ).fetchone()
    if not match:
        return ""
    ts = now_iso()
    dot = match["dot_number"]
    conn.execute("UPDATE sent_messages SET replied_at=? WHERE id=? AND replied_at IS NULL", (ts, match["id"]))
    existing = conn.execute("SELECT dot_number, status FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    if existing:
        # compliance-first (n5-05 unsub pins): a reply NEVER resurrects compliance-terminal
        # statuses — unsubscribed/do_not_contact survive any inbound mail; only an operator
        # can reverse them.
        if (existing["status"] or "") not in ("unsubscribed", "do_not_contact", "suppressed"):
            conn.execute("UPDATE outreach_leads SET status='replied',updated_at=? WHERE dot_number=?", (ts, dot))
        else:
            conn.execute("UPDATE outreach_leads SET updated_at=? WHERE dot_number=?", (ts, dot))
    else:
        conn.execute(
            "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (dot, "replied", "inbox-monitor", "", ts, ts),
        )
    conn.execute("UPDATE send_queue SET status='cancelled',error='recipient replied',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
    record_event(conn, dot, "reply_detected", "email", match["template_id"], match["sequence_id"], f"Reply from {sender}")
    return dot


def mark_reply_ooo(conn: sqlite3.Connection, sender: str, text: str = "") -> str:
    _ensure_schema(conn)
    """OOO variant: do NOT count as a reply, do NOT cancel the sequence.
    Instead: pause — shift all pending steps by a uniform offset (spacing preserved),
    set paused_until on the lead, and auto-resume."""
    _ensure_schema(conn)
    match = conn.execute(
        "SELECT * FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' ORDER BY id DESC LIMIT 1",
        (sender,),
    ).fetchone()
    if not match:
        return ""
    ts = now_iso()
    dot = match["dot_number"]
    conn.execute("UPDATE sent_messages SET ooo_at=? WHERE id=? AND ooo_at IS NULL", (ts, match["id"]))
    resume = ooo_resume_dt(conn, text)
    resume_str = resume.date().isoformat()
    n = pause_steps_for_ooo(conn, dot, resume)
    existing = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
    if existing:
        conn.execute("UPDATE outreach_leads SET paused_until=?,next_follow_up=?,updated_at=? WHERE dot_number=?", (iso_z(resume), resume_str, ts, dot))
    else:
        conn.execute(
            "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,paused_until,next_follow_up,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (dot, "follow_up", "inbox-monitor", "", iso_z(resume), resume_str, ts, ts),
        )
    record_event(conn, dot, "ooo_auto", "email", match["template_id"], match["sequence_id"], f"Out-of-office from {sender} — paused until {resume_str}, {n} steps shifted, not cancelled")
    return dot


BOUNCE_PERMANENT_RE = re.compile(r"\b5\d\d\s+5\.|user unknown|no such user|does not exist|mailbox not found|invalid recipient|recipient rejected|address rejected|unknown user|user doesn|no mailbox|undeliverable permanent", re.IGNORECASE)
BOUNCE_TRANSIENT_RE = re.compile(r"\b4\d\d\s+4\.|mailbox full|over quota|temporarily (deferred|failed|rejected)|try again later|server busy|rate limited|greylist", re.IGNORECASE)


def mark_bounce(conn: sqlite3.Connection, recipient: str, payload_text: str = "") -> bool:
    match = conn.execute(
        "SELECT * FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' ORDER BY id DESC LIMIT 1",
        (recipient,),
    ).fetchone()
    if not match:
        return False
    ts = now_iso()
    conn.execute("UPDATE sent_messages SET bounced_at=? WHERE id=? AND bounced_at IS NULL", (ts, match["id"]))
    permanent = True
    if payload_text:
        hard = bool(BOUNCE_PERMANENT_RE.search(payload_text))
        soft = bool(BOUNCE_TRANSIENT_RE.search(payload_text))
        if soft and not hard:
            permanent = False
    if permanent:
        conn.execute("UPDATE send_queue SET status='cancelled',error='recipient bounced',updated_at=? WHERE lower(recipient)=lower(?) AND status='pending'", (ts, recipient))
        suppress_email(conn, recipient, "bounced")
    else:
        print(f"SOFT BOUNCE: {recipient} — marked but NOT suppressed (transient failure)", flush=True)
    return True


def imap_poll_once() -> dict[str, Any]:
    conn = connect()
    result: dict[str, Any] = {"accounts": 0, "replies": 0, "bounces": 0, "errors": []}
    try:
        ensure_fmcsa_attached(conn)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS imap_processed(message_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)"
        )
        settings = ses_settings(conn)
        ensure_sender_accounts(conn, settings)
        if (settings.get("imap_enabled") or "0") != "1":
            return result
        conn.commit()
        for account in rows(conn, "SELECT * FROM sender_accounts ORDER BY id"):
            if (account["provider"] or "smtp").strip().lower() == "ses":
                continue
            password = dec_password(account["app_password"] or "").replace(" ", "")
            username = (account["smtp_username"] or account["sender_email"]).strip()
            if not password:
                continue
            result["accounts"] += 1
            try:
                imap_host = (account["imap_host"] or "").strip() or "imap.gmail.com"
                imap_port = int(account["imap_port"] or 0) or 993
                mailbox = imaplib.IMAP4_SSL(imap_host, imap_port, timeout=45)
                mailbox.login(username, password)
                mailbox.select("INBOX")
                # scan recent messages regardless of \Seen state: relying on UNSEEN meant
                # any reply the operator read on their phone first was skipped FOREVER
                # (bigbogietrucking replies lost dec 2026). dedupe is by message-id in
                # imap_processed, so re-scanning is safe. two-phase fetch: cheap headers
                # first, full body only for unprocessed messages.
                since_days = int(get_setting(conn, "imap_scan_days") or 7)
                since_str = (date.today() - timedelta(days=since_days)).strftime("%d-%b-%Y")
                _, data = mailbox.search(None, f'(SINCE "{since_str}")')
                ids = data[0].split()[-300:]
                for num in ids:
                    try:
                        _, hdr_data = mailbox.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                        hdr_msg = message_from_bytes(hdr_data[0][1])
                        message_id = (hdr_msg.get("Message-ID") or hdr_msg.get("Message-Id") or f"uid-{num.decode()}").strip()
                        already = conn.execute("SELECT message_id FROM imap_processed WHERE message_id=?", (message_id,)).fetchone()
                        if already:
                            continue
                        _, msg_data = mailbox.fetch(num, "(BODY.PEEK[])")
                        raw = msg_data[0][1]
                        msg = message_from_bytes(raw)
                        conn.execute("INSERT OR IGNORE INTO imap_processed(message_id,processed_at) VALUES(?,?)", (message_id, now_iso()))
                        sender = parseaddr(msg.get("From") or "")[1].lower()
                        subject = decode_mime_header(msg.get("Subject") or "").lower()
                        try:
                            payload_text = _extract_reply_text(msg)
                        except Exception:
                            payload_text = ""
                        is_bounce_source = "mailer-daemon" in sender or "postmaster" in sender or "delivery status notification" in subject or "undeliverable" in subject or "failure notice" in subject
                        if is_bounce_source:
                            candidates = extract_emails((msg.get("X-Failed-Recipients") or "") + " " + payload_text)
                            own = {account["sender_email"].lower(), username.lower(), "mailer-daemon@googlemail.com"}
                            hit = False
                            for candidate in candidates:
                                if candidate.lower() in own:
                                    continue
                                if mark_bounce(conn, candidate.lower(), payload_text):
                                    result["bounces"] += 1
                                    hit = True
                                    break
                        elif sender and sender != username.lower() and "auto-reply" not in subject and "automatic reply" not in subject and "out of office" not in subject:
                            fresh_text_early = strip_quoted_reply(payload_text)
                            ooo_early = bool(OOO_REPLY_RE.search(fresh_text_early or "") or OOO_REPLY_RE.search(subject or ""))
                            thread_dot = match_thread_dot(conn, msg)
                            reply_dot = ""
                            if thread_dot:
                                reply_dot = mark_reply_by_dot(conn, thread_dot, sender, ooo_early, fresh_text_early)
                            if not reply_dot:
                                sender_norm = normalize_plus_address(sender)
                                if sender_norm != sender:
                                    reply_dot = mark_reply_ooo(conn, sender_norm, fresh_text_early) if ooo_early else mark_reply(conn, sender_norm)
                            if not reply_dot:
                                reply_dot = mark_reply_ooo(conn, sender, fresh_text_early) if ooo_early else mark_reply(conn, sender)
                            if reply_dot:
                                result["replies"] += 1
                                snippet = re.sub(r"\s+", " ", payload_text).strip()[:400]
                                fresh_text = strip_quoted_reply(payload_text)
                                ooo = bool(OOO_REPLY_RE.search(fresh_text or "") or OOO_REPLY_RE.search(subject or ""))
                                ambiguous_chain = _ambiguous_quoted_chain(fresh_text)
                                # compliance-first (round n4 OC-5): explicit opt-out language ANYWHERE in the
                                # fresh text always suppresses — ambiguity never shields it. Ambiguity only
                                # changes routing: suppress + flag for operator review (warm-lead recovery)
                                # instead of silent terminal auto-negative.
                                negative_present = _neg_search_combined(fresh_text, subject)
                                auto_negative = negative_present and not ambiguous_chain
                                review_negative = negative_present and ambiguous_chain
                                auto_positive = (not negative_present) and not ambiguous_chain and _pos_search(fresh_text)
                                # anti-spoofing parity with S3 (n5-06 OC-18): both SPF/DKIM failing demotes
                                # the opt-out to review BEFORE classification — a forged negative reply
                                # must never auto-suppress a real carrier.
                                auth_suspect = False
                                _imap_auth = parse_auth_results((msg.get("Authentication-Results") or "")[:2000])
                                if auto_negative and _imap_auth["spf"] not in ("pass",) and _imap_auth["dkim"] not in ("pass",) and (_imap_auth["spf"] or _imap_auth["dkim"]):
                                    auto_negative = False
                                    review_negative = True
                                    auth_suspect = True  # untrusted negative — no suppression, no queue impact
                                cls = "out_of_office" if ooo else ("negative-auto" if auto_negative else ("negative-review" if review_negative else ("positive-auto" if auto_positive else "")))
                                llm_cls = ""
                                if not cls and len((fresh_text or "").split()) >= 8:
                                    try:
                                        llm_cls = llm_classify_reply(conn, decode_mime_header(msg.get("Subject") or ""), fresh_text or "")
                                        if llm_cls and llm_cls != "other":
                                            cls = llm_cls + "-llm"
                                    except Exception:
                                        pass
                                if cls in ("positive-llm", "positive"):
                                    auto_positive = True
                                if cls in ("negative-llm",) :
                                    auto_negative = True
                                conn.execute(
                                    "INSERT INTO replies(dot_number,sender,subject,snippet,account_email,classification,body,inbound_msg_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                                    (reply_dot, sender, decode_mime_header(msg.get("Subject") or "")[:200], snippet, account["sender_email"], cls, (payload_text or "")[:20000], ((msg.get("Message-ID") or "").strip())[:200], now_iso()),
                                )
                                # B3 additive wiring: workspace/campaign attribution of the inbound event using
                                # verified signals only. legacy single-campaign effects above are untouched —
                                # this records attribution and applies enrollment-scoped effects for
                                # multi-campaign enrollments; ambiguous events quarantine, never guessed.
                                try:
                                    from app.workspaces import route_inbound_event, WORKSPACE_SCHEMA
                                    for _ws_stmt in WORKSPACE_SCHEMA:
                                        try:
                                            conn.execute(_ws_stmt)
                                        except Exception:
                                            pass
                                    _routing = route_inbound_event(
                                        conn, from_email=sender, to_mailbox=account["sender_email"],
                                        in_reply_to=(msg.get("In-Reply-To") or "")[:500],
                                        references=(msg.get("References") or "")[:1000],
                                    )
                                    if _routing.get("routed") and _routing.get("enrollment_id"):
                                        if cls and cls.startswith("positive"):
                                            # a positive reply stops ONLY its own campaign's automated follow-ups
                                            conn.execute(
                                                "UPDATE enrollments SET status='positive',updated_at=? WHERE id=? AND status='active'",
                                                (now_iso(), int(_routing["enrollment_id"])),
                                            )
                                            # the contract is "steps stop forever the moment the lead replies" —
                                            # cancel staged rows at STATE-CHANGE time, not just at dispatch
                                            # (OC-5's #129 review followup; dispatch-time guard remains as
                                            # defense in depth). enrollment-scoped: never another enrollment's rows.
                                            cur = conn.execute(
                                                "UPDATE send_queue SET status='cancelled',error='positive reply received — sequence stopped',updated_at=? WHERE enrollment_id=? AND status IN ('pending','processing')",
                                                (now_iso(), int(_routing["enrollment_id"])),
                                            )
                                            if cur.rowcount:
                                                print(f"positive reply: cancelled {cur.rowcount} staged rows for enrollment {_routing['enrollment_id']}", flush=True)
                                        conn.execute(
                                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                                            (reply_dot, "workspace_reply_attributed", "email",
                                             f"workspace {_routing.get('workspace_id')} campaign {_routing.get('campaign_id')} enrollment {_routing.get('enrollment_id')}", now_iso()),
                                        )
                                    elif _routing.get("quarantined"):
                                        conn.execute(
                                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                                            (reply_dot, "workspace_reply_quarantined", "email",
                                             ("ambiguous: " + str(_routing.get("reason") or ""))[:200], now_iso()),
                                        )
                                except Exception as _wr:
                                    print(f"WORKSPACE ROUTING ERROR (non-fatal, legacy effects intact): {_wr}", flush=True)
                                fire_webhook(settings, "reply_received", {"dot_number": reply_dot, "sender": sender, "classification": cls, "snippet": snippet[:200]})
                                if cls and cls.startswith("positive"):
                                    try:
                                        comp_row0 = conn.execute("SELECT legal_name, phone, cell_phone FROM fmcsa.leads WHERE dot_number=?", (reply_dot,)).fetchone()
                                        cname0 = (comp_row0["legal_name"] or reply_dot) if comp_row0 else reply_dot
                                        cphone0 = ((comp_row0["cell_phone"] or comp_row0["phone"]) if comp_row0 else "") or ""
                                        send_notification(
                                            conn, settings,
                                            f"HOT REPLY: {cname0}",
                                            f"Positive reply just arrived — respond fast while hot.\n\nCompany: {cname0}\nPhone: {cphone0}\nFrom: {sender}\n\nThey wrote:\n{snippet[:600]}\n\nOpen the inbox to reply.",
                                        )
                                    except Exception as _ne:
                                        print(f"HOT REPLY NOTIFY ERROR: {_ne}", flush=True)
                                    try:
                                        from app.alerts import send_sms
                                        send_sms(conn, settings, f"HOT REPLY: {cname0} {cphone0} — positive reply just in, call now."[:300])
                                    except Exception as _se:
                                        print(f"HOT REPLY SMS ERROR: {_se}", flush=True)
                                if auto_positive:
                                    try:
                                        lead_row = conn.execute("SELECT sequence_id FROM outreach_leads WHERE dot_number=?", (reply_dot,)).fetchone()
                                        pos_branch = None
                                        if lead_row and lead_row["sequence_id"]:
                                            seq_row = conn.execute("SELECT positive_sequence_id FROM sequences WHERE id=?", (lead_row["sequence_id"],)).fetchone()
                                            pos_branch = seq_row["positive_sequence_id"] if seq_row else None
                                        ts_pos = now_iso()
                                        if pos_branch:
                                            conn.execute("UPDATE outreach_leads SET status='positive',sequence_id=?,current_step=0,next_follow_up=substr(clockts(),1,10),updated_at=? WHERE dot_number=?", (pos_branch, ts_pos, reply_dot))
                                        else:
                                            conn.execute("UPDATE outreach_leads SET status='positive',updated_at=? WHERE dot_number=?", (ts_pos, reply_dot))
                                        record_event(conn, reply_dot, "positive_reply_auto", "email", None, None, f"Positive keywords in reply from {sender}")
                                        try:
                                            comp_row = conn.execute("SELECT legal_name, phone FROM fmcsa.leads WHERE dot_number=?", (reply_dot,)).fetchone()
                                            cname = (comp_row["legal_name"] or reply_dot) if comp_row else reply_dot
                                            cphone = (comp_row["phone"] or "") if comp_row else ""
                                            conn.execute("INSERT INTO tasks(dot_number,due_date,note,done,created_at) VALUES(?,?,?,0,?)", (reply_dot, date.today().isoformat(), f"CALL hot lead: {cname} {cphone} — replied positively, strike while hot", now_iso()))
                                        except Exception:
                                            pass
                                    except Exception:
                                        pass
                                try:
                                    company = ""
                                    phone_line = ""
                                    crow = conn.execute("SELECT legal_name, phone, cell_phone, power_units, phy_state FROM fmcsa.leads WHERE dot_number=?", (reply_dot,)).fetchone() if True else None
                                    if crow:
                                        company = crow["legal_name"] or ""
                                        ph = (crow["cell_phone"] or crow["phone"] or "").strip()
                                        if ph:
                                            phone_line = f"\nPhone: {ph}"
                                        if crow["power_units"] or crow["phy_state"]:
                                            phone_line += f"\nFleet: {crow['power_units'] or '?'} trucks · {crow['phy_state'] or ''}"
                                    auto_note = ""
                                    if auto_positive:
                                        auto_note = "\n\n[AUTO-DETECTED POSITIVE — breakdown email queued automatically]"
                                    elif auto_negative:
                                        auto_note = "\n\n[auto-detected negative — all sends stopped]"
                                    nbody = f"New reply in your outreach inbox.\n\nFrom: {sender}\nCompany: {company} (DOT {reply_dot}){phone_line}\nSubject: {decode_mime_header(msg.get('Subject') or '')[:120]}\n\n{snippet[:600]}{auto_note}\n\nClassify it in the portal: https://portal.truck-provider.com"
                                    if not ooo:
                                        send_notification(conn, settings, f"Reply from {company or sender}", nbody)
                                except Exception:
                                    pass
                                if auto_negative:
                                    ts_neg = now_iso()
                                    conn.execute("UPDATE outreach_leads SET status='do_not_contact',updated_at=? WHERE dot_number=?", (ts_neg, reply_dot))
                                    conn.execute("UPDATE send_queue SET status='cancelled',error='negative reply auto-detected',updated_at=? WHERE dot_number=? AND status='pending'", (ts_neg, reply_dot))
                                    record_event(conn, reply_dot, "negative_reply_auto", "email", None, None, f"Negative keywords in reply from {sender}")
                                    if "@" in sender:
                                        suppress_email(conn, sender, "negative reply auto-suppressed")
                                        record_event(conn, reply_dot, "negative_reply_suppressed", "email", None, None, f"Auto-suppressed {sender} — negative reply")
                                elif review_negative:
                                    ts_neg = now_iso()
                                    if auth_suspect:
                                        # auth-failed negative: possibly forged — no suppression, no queue
                                        # cancellation; review only (n5-06 OC-18 anti-spoofing pin)
                                        record_event(conn, reply_dot, "negative_reply_review", "email", None, None, f"Negative-looking reply from {sender} held for review — SPF/DKIM both failed; NOT suppressed")
                                    else:
                                        # compliance-first (n4 OC-5): suppress immediately, but hold lead status —
                                        # operator review decides whether this was a real opt-out or quoted junk
                                        conn.execute("UPDATE send_queue SET status='cancelled',error='negative reply under review',updated_at=? WHERE dot_number=? AND status='pending'", (ts_neg, reply_dot))
                                        if "@" in sender:
                                            suppress_email(conn, sender, "ambiguous opt-out language — suppressed compliance-first, held for operator review")
                                        record_event(conn, reply_dot, "negative_reply_review", "email", None, None, f"Ambiguous negative reply from {sender} — suppressed compliance-first; un-suppress if quoted junk")
                        conn.commit()
                    except Exception as exc:
                        result["errors"].append(f"message: {str(exc)[:120]}")
                mailbox.logout()
            except Exception as exc:
                result["errors"].append(f"{username}: {str(exc)[:120]}")
        conn.commit()
        return result
    finally:
        conn.close()


_last_imap_poll = 0.0
_last_auto_fill = 0.0




def is_blocked(conn: sqlite3.Connection, email: str) -> bool:
    email_l = (email or "").strip().lower()
    if not email_l or "@" not in email_l:
        return False
    dom = email_l.rsplit("@", 1)[-1]
    try:
        row = conn.execute(
            "SELECT 1 FROM blocklist WHERE (kind='email' AND lower(value)=?) OR (kind='domain' AND lower(value)=?) LIMIT 1",
            (email_l, dom),
        ).fetchone()
        if row:
            return True
    except Exception as exc:
        print(f"BLOCKLIST CHECK ERROR (fail-closed): {exc}", file=sys.stderr)
        return True
    try:
        row = conn.execute(
            "SELECT 1 FROM sent_messages WHERE lower(recipient)=? AND complained_at IS NOT NULL LIMIT 1",
            (email_l,),
        ).fetchone()
        return bool(row)
    except Exception as exc:
        print(f"SUPPRESSION CHECK ERROR (fail-closed): {exc}", file=sys.stderr)
        return True


@router.post("/api/blocklist")
def add_blocklist(request: Request, payload: dict[str, Any]):
    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="paste emails or domains, one per line")
    conn = connect()
    added = 0
    try:
        if os.path.exists(_fmcsa_path_str()):
            ensure_fmcsa_attached(conn)
        ts = now_iso()
        conn.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
        conn.execute("""CREATE TABLE IF NOT EXISTS hold_deferrals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, hold_key TEXT NOT NULL,
            dot_number TEXT NOT NULL, queue_id INTEGER,
            original_next_follow_up TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, restored_at TEXT)""")
        for line in re.split(r"[\n,;]+", text):
            item = line.strip().lower()
            if not item or len(item) > 200:
                continue
            kind = "email" if "@" in item else "domain"
            try:
                conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)", (item, kind, (payload.get("reason") or "manual block")[:200], ts))
                added += 1
                if kind == "email":
                    suppress_email(conn, item, "manual blocklist")
                else:
                    suppress_domain(conn, item, "manual blocklist")
            except sqlite3.IntegrityError:
                pass
        conn.commit()
        try:
            from app import authx
            from app.google_auth import current_email
            authx.audit(conn, current_email(request), "blocklist_add", f"added {added} entries", request.client.host if request.client else "")
        except Exception:
            pass
    finally:
        conn.close()
    return {"ok": True, "added": added}


@router.get("/api/blocklist")
def list_blocklist():
    conn = connect()
    try:
        data = rows(conn, "SELECT * FROM blocklist ORDER BY id DESC LIMIT 500")
        return {"rows": data, "total": len(data)}
    finally:
        conn.close()


def thread_headers_for(conn: sqlite3.Connection, dot_number: str, sequence_id: Any, step_order: int, sender_email: str) -> tuple[dict[str, str], str]:
    dom = sender_email.split("@")[-1] if "@" in sender_email else "localhost"
    rfc_id = f"<{secrets.token_urlsafe(18)}@{dom}>"
    headers: dict[str, str] = {"Message-ID": rfc_id}
    if int(step_order or 0) > 1:
        # independent-audit: thread only within the SAME sequence — a message from an unrelated
        # sequence (or campaign) must never anchor In-Reply-To/References; cross-sequence
        # threading corrupts reply attribution in the recipient's mail client and ours.
        if sequence_id:
            # same-sequence priors PLUS legacy rows with NULL sequence_id: the pre-multi-campaign
            # era never stamped sequence ids, and those sends are legitimately this lead's thread.
            # rows stamped with a DIFFERENT sequence (the cross-contamination case) stay excluded.
            priors = conn.execute(
                "SELECT rfc_message_id FROM sent_messages WHERE dot_number=? AND (sequence_id=? OR sequence_id IS NULL) AND step_order<? AND status='sent' AND coalesce(rfc_message_id,'')!='' ORDER BY id",
                (dot_number, sequence_id, int(step_order)),
            ).fetchall()
        else:
            priors = conn.execute(
                "SELECT rfc_message_id FROM sent_messages WHERE dot_number=? AND step_order<? AND status='sent' AND coalesce(rfc_message_id,'')!='' ORDER BY id",
                (dot_number, int(step_order)),
            ).fetchall()
        ids = [r["rfc_message_id"] for r in priors]
        if ids:
            headers["In-Reply-To"] = ids[0]
            headers["References"] = " ".join(ids)
    return headers, rfc_id


def prior_step1_subject(conn: sqlite3.Connection, dot_number: str, sequence_id: Any) -> str:
    if sequence_id:
        row = conn.execute(
            "SELECT subject FROM sent_messages WHERE dot_number=? AND sequence_id=? AND coalesce(step_order,1)<=1 AND status='sent' ORDER BY step_order ASC, id ASC LIMIT 1",
            (dot_number, sequence_id),
        ).fetchone()
        if row and row["subject"]:
            return row["subject"]
    row = conn.execute(
        "SELECT subject FROM sent_messages WHERE dot_number=? AND status='sent' AND coalesce(step_order,1) <= 1 ORDER BY id ASC LIMIT 1",
        (dot_number,),
    ).fetchone()
    return (row["subject"] if row else "") or ""




def fire_webhook(settings: dict[str, str], event: str, data: dict[str, Any]) -> None:
    url = (settings.get("webhook_url") or "").strip()
    if not url:
        return
    try:
        import urllib.request
        payload = json.dumps({"event": event, "timestamp": now_iso(), **data}).encode()
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=4).read()
    except Exception:
        pass


def validate_domain_for_sending(conn, domain: str) -> tuple[bool, str]:
    import subprocess
    conn.execute("CREATE TABLE IF NOT EXISTS email_validation_cache(domain TEXT PRIMARY KEY,valid INTEGER NOT NULL,reason TEXT,checked_at TEXT NOT NULL)")
    domain = (domain or "").lower().strip()
    if not domain or "." not in domain:
        return False, "malformed domain"
    cached = conn.execute(
        "SELECT valid,reason,checked_at FROM email_validation_cache WHERE domain=?", (domain,)
    ).fetchone()
    if cached:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(str(cached["checked_at"]).replace("Z", "+00:00"))).days
        except Exception:
            age = 999
        if age < 30:
            return bool(cached["valid"]), cached["reason"] or ""
    valid, reason = True, ""
    try:
        mx = subprocess.run(["dig", "+short", "+time=3", "+tries=1", "MX", domain], capture_output=True, text=True, timeout=6).stdout.strip()
        if mx and "communications error" not in mx.lower() and not mx.startswith(";"):
            valid = True
        else:
            a = subprocess.run(["dig", "+short", "+time=3", "+tries=1", "A", domain], capture_output=True, text=True, timeout=6).stdout.strip()
            if a and "communications error" not in a.lower() and not a.startswith(";"):
                valid = True
            else:
                valid, reason = False, "no MX/A record"
    except Exception:
        valid = True
    conn.execute(
        "INSERT INTO email_validation_cache(domain,valid,reason,checked_at) VALUES(?,?,?,?) ON CONFLICT(domain) DO UPDATE SET valid=excluded.valid,reason=excluded.reason,checked_at=excluded.checked_at",
        (domain, 1 if valid else 0, reason, now_iso()),
    )
    conn.commit()
    return valid, reason


HOUR_WEIGHTS = {
    # cold-email engagement curve (B2B): peak 9-11am and 1-3pm local, light tail
    8: 0.8, 9: 1.25, 10: 1.25, 11: 1.0, 12: 0.7, 13: 1.15, 14: 1.1, 15: 0.9, 16: 0.7, 17: 0.5,
}


def hourly_send_budget(settings: dict[str, str], total_budget: int, sent_today_count: int, now: datetime | None = None) -> int:
    """Pacing budget for the current hour: engagement-weighted share of the day,
    with automatic catch-up so late-day hours don't starve remaining volume."""
    if now is None:
        from app.clock import now_utc
        now = now_utc()
    start = (settings.get("send_window_start") or "08:00").strip()
    end = (settings.get("send_window_end") or "18:00").strip()
    try:
        sh = int(start.split(":")[0])
        eh = int(end.split(":")[0])
    except Exception:
        sh, eh = 8, 18
    window_hours = [h for h in range(sh, eh + 1)]
    weights = {h: HOUR_WEIGHTS.get(h, 0.6) for h in window_hours}
    total_weight = sum(weights.values()) or 1.0
    base = total_budget * weights.get(now.hour, 0.6) / total_weight
    remaining = max(0, total_budget - sent_today_count)
    hours_left = max(1, len([h for h in window_hours if h >= now.hour]))
    catchup = remaining / hours_left
    return max(1, int(max(base, min(catchup, base * 3))))


def hour_pace_allowance(hour_budget: int, now=None) -> int:
    """Pro-rated share of the hourly budget available this far into the hour,
    so sends spread evenly across 60 minutes instead of bursting at minute 0."""
    if now is None:
        from app.clock import now_utc
        now = now_utc()
    elapsed_min = now.minute + now.second / 60.0
    return max(1, int(hour_budget * elapsed_min / 60.0))


def sends_this_hour(conn: sqlite3.Connection) -> int:
    from app.clock import now_utc
    hour_start = now_utc().replace(minute=0, second=0, microsecond=0)
    r = conn.execute(
        "SELECT count(*) c FROM sent_messages WHERE status='sent' AND created_at>=?",
        (hour_start.isoformat(timespec="seconds") + "Z",),
    ).fetchone()
    return int(r["c"] or 0)


def canonical_class_sql(col: str = "classification") -> str:
    """Reply classifications carry provenance suffixes (-llm/-auto). For COUNTING they are one
    canonical class — 'positive-llm' and 'positive-auto' are both positive. Spec phase 13:
    one authoritative classification model across dashboard, analytics and pipeline."""
    return ("CASE "
            "WHEN " + col + " LIKE 'positive%' THEN 'positive' "
            "WHEN " + col + " LIKE 'not_interested%' THEN 'not_interested' "
            "WHEN " + col + " LIKE 'negative%' THEN 'not_interested' "
            "WHEN " + col + " LIKE 'ooo%' THEN 'ooo' "
            "WHEN " + col + " LIKE 'unsubscribe%' THEN 'unsubscribe' "
            "ELSE coalesce(nullif(" + col + ", ''), 'unknown') END")

def record_worker_error(conn, task: str, exc: BaseException, run_id: str = "") -> None:
    """BUG 3: background-task failures must be durable, classified and queryable — never
    silently swallowed. Personal data is not logged; only task, error type and message head."""
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS worker_errors(
                id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT, error_class TEXT,
                message TEXT, run_id TEXT, created_at TEXT)"""
        )
        conn.execute(
            "INSERT INTO worker_errors(task,error_class,message,run_id,created_at) VALUES(?,?,?,?,?)",
            (task, type(exc).__name__, str(exc)[:400], run_id, now_iso()),
        )
        conn.commit()
    except Exception:
        pass

def recover_orphaned_processing(conn: sqlite3.Connection | None = None) -> int:
    """BUG 5: worker-crash recovery. Records claimed into 'processing' by a worker that
    then died would otherwise sit forever. After a 2-hour lease expiry, return them to
    pending (attempt counter preserved so permanent-failure paths still terminate).
    The 2h lease is deliberately far longer than any real send attempt, so a live worker
    is never double-claimed; provider-acceptance uncertainty is bounded by the fact that
    a crashed worker almost always died before or during the provider call, not after."""
    own = conn is None
    if conn is None:
        conn = connect()
    try:
        # spec 02.2: ONE lease policy — 30 minutes, replacing the competing 30-minute startup
        # reset and 2-hour reclaim. attempt-aware: a row whose attempt ledger entry is unfinished
        # crashed mid-handoff — the outcome is uncertain, so it quarantines for reconciliation
        # instead of requeueing into a possible duplicate.
        lease_expiry = iso_z(datetime.utcnow() - timedelta(minutes=30))
        orphans = conn.execute(
            "SELECT id FROM send_queue WHERE status='processing' AND updated_at < ?",
            (lease_expiry,),
        ).fetchall()
        n = 0
        for orow in orphans:
            unfinished = conn.execute(
                "SELECT id FROM send_attempts WHERE queue_id=? AND finished_at IS NULL",
                (orow["id"],),
            ).fetchone()
            if unfinished:
                conn.execute(
                    "UPDATE send_queue SET status='uncertain', error=coalesce(error,'') || ' [uncertain: worker died mid-handoff — quarantined for reconciliation]', updated_at=? WHERE id=?",
                    (now_iso(), orow["id"]),
                )
                conn.execute(
                    "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) SELECT dot_number,'uncertain_handoff','email','worker died after attempt ledger opened — quarantined, never auto-retried',? FROM send_queue WHERE id=?",
                    (now_iso(), orow["id"]),
                )
            else:
                conn.execute(
                    "UPDATE send_queue SET status='pending', error=coalesce(error,'') || ' [recovered after worker interruption]', updated_at=? WHERE id=?",
                    (now_iso(), orow["id"]),
                )
            n += 1
        conn.commit()
        if n:
            try:
                conn.execute(
                    "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                    ("", "orphan_recovery", "email", f"requeued {n} processing records after lease expiry", now_iso()),
                )
                conn.commit()
            except Exception:
                pass
        return n
    except Exception as exc:
        print(f"ORPHAN RECOVERY ERROR: {exc}", flush=True)
        return 0
    finally:
        if own:
            conn.close()

PERMANENT_SMTP_RE = __import__("re").compile(
    r"mailbox (not found|unavailable|doesn.?t exist|disabled)|user unknown|no such user|invalid recipient|"
    r"recipient rejected|address rejected|does not exist|unknown address|unrouteable|relay access denied|"
    r"domain (doesn.?t exist|not found)|no mx|host unknown|550 5\.1\.1|551|553", __import__("re").I)
AUTH_ERROR_RE = __import__("re").compile(r"authentication (failed|error)|invalid credentials|access denied|535|account disabled", __import__("re").I)


def logical_broadcast_id(dot_number: str, template_id) -> str:
    """Logical identity for a sequence-less broadcast: per recipient+template so a genuinely
    different later broadcast stays legitimate while re-queuing the same one dedupes atomically."""
    import hashlib as _hl
    return "lb_" + _hl.sha256(f"{dot_number}|broadcast|{template_id}".encode()).hexdigest()[:28]


def campaign_id_for_sequence(conn, sequence_id) -> int | None:
    """Campaign attribution for sequence-driven mail (Stan's Dec 29 approval, item 3a refined):
    a lead's campaign is resolved relationally — campaigns.sequence_id matching the lead's
    sequence — NOT by the outreach_leads.assigned_campaign text label, which production data
    shows is a lifecycle marker ('auto'/'default'/'suppression'), never a campaign name.
    Deterministic on ambiguity: the lowest-numbered ACTIVE campaign wins; inactive campaigns
    never claim attribution. NULL when unmapped — honest 'no campaign' in analytics."""
    if not sequence_id:
        return None
    try:
        row = conn.execute(
            "SELECT id FROM campaigns WHERE sequence_id=? AND active=1 ORDER BY id LIMIT 1",
            (int(sequence_id),),
        ).fetchone()
        return int(row[0] if not hasattr(row, "keys") else row["id"]) if row else None
    except Exception:
        return None


def campaign_id_for_workspace(conn, workspace_id) -> int | None:
    """Campaign attribution for workspace-scoped programs (cyber2027): the active campaign
    belonging to the workspace, lowest id on ambiguity, NULL when none — same honesty rules
    as campaign_id_for_sequence. Stan Dec 29: attribution must cover both campaigns."""
    if not workspace_id:
        return None
    try:
        row = conn.execute(
            "SELECT id FROM campaigns WHERE workspace_id=? AND active=1 ORDER BY id LIMIT 1",
            (int(workspace_id),),
        ).fetchone()
        return int(row[0] if not hasattr(row, "keys") else row["id"]) if row else None
    except Exception:
        return None


def logical_step_id(dot_number: str, sequence_id, step_order) -> str:
    """Release audit 1 — durable logical message identity for sequence steps: the intended step
    within a specific enrollment (dot+sequence) and recipient. ONE identity shared by the worker,
    the scheduler, manual-due, immediate-manual, retries and broadcasts. deliberately separate
    from queue row ids (recyclable) and per-attempt correlation ids (per-try). legitimate later
    steps differ by step_order, so they are distinct identities — subsequent steps send normally."""
    import hashlib
    raw = f"{(dot_number or '').strip().lower()}|{int(sequence_id or 0)}|{int(step_order or 0)}"
    return "ls_" + hashlib.sha256(raw.encode()).hexdigest()[:28]


def _ensure_logical_identity_index(conn) -> None:
    """dec23 audit 1B: the atomic arbiter for concurrent duplicate submission. at most one
    OPEN attempt (outcome undecided) may exist per logical identity — enforced by sqlite
    itself, so the check-then-insert race between worker/manual/retry paths cannot produce
    two provider handoffs even under true concurrency. finished attempts are unaffected:
    proven-safe retries insert their own later attempt rows legitimately."""
    try:
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS send_attempts_one_open_per_logical
               ON send_attempts(logical_id) WHERE logical_id != '' AND outcome IS NULL"""
        )
        conn.commit()
    except sqlite3.IntegrityError:
        # pre-existing duplicate open rows (legacy data) — the index cannot be built until
        # reconciled. never silently pretend the protection exists: surface it.
        print("LOGICAL-INDEX WARNING: duplicate open attempts exist — reconcile before index can be enforced", flush=True)
    except Exception as exc:
        print(f"LOGICAL-INDEX ERROR: {exc}", flush=True)


def _ensure_logical_id_columns(conn) -> None:
    for table in ("send_queue", "send_attempts"):
        try:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if "logical_id" not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN logical_id TEXT NOT NULL DEFAULT ''")
                conn.commit()
        except Exception:
            pass


def _ensure_sender_reservation_columns(conn) -> None:
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(send_attempts)").fetchall()}
        if "sender_account_id" not in cols:
            conn.execute("ALTER TABLE send_attempts ADD COLUMN sender_account_id INTEGER")
            conn.commit()
    except Exception:
        pass


def _ensure_unsubscribe_events(conn) -> None:
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS unsubscribe_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_message_id INTEGER,
            recipient TEXT NOT NULL DEFAULT '',
            dot_number TEXT NOT NULL DEFAULT '',
            sender_account_id INTEGER,
            sender_email TEXT NOT NULL DEFAULT '',
            sender_domain TEXT NOT NULL DEFAULT '',
            campaign_id INTEGER,
            kind TEXT NOT NULL DEFAULT 'confirmed',
            source TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(sent_message_id)
        )""")
    except Exception:
        pass


class HandoffCompletedError(Exception):
    """The provider handoff COMPLETED (acceptance observed or plausibly observed) but a local
    persistence step after it failed. the send is factually uncertain: never classify as
    pre-submission, never auto-retry — quarantine for reconciliation."""


def execute_authorized_submission(conn, settings, client, *, recipient: str, subject: str, body: str,
                                  dot_number: str = "", is_first_touch: bool = False, queue_id: int = 0,
                                  account_dict: dict | None = None, tracking_token: str = "",
                                  pixel_url: str = "", unsub_url: str = "", click_base: str = "",
                                  extra_headers: dict | None = None, campaign_id=None, logical_id: str = "") -> str:
    """Independent-audit P0 — THE single marketing submission primitive. Every path (worker,
    immediate manual, manual-due, campaigns, retries) must hand off through here:
    1. unified dispatch gate evaluated immediately before handoff (current settings, not cached)
    2. durable attempt + correlation id committed BEFORE the network call
    3. duplicate-evidence guard: prior accepted/unfinished attempt for this queue row forbids handoff
    4. acceptance evidence closed + committed independently of everything downstream
    Raises DispatchRefused when the gate blocks; returns provider message id on acceptance.

    Deliverability-first link policy (operator directive Dec 31 — applies to every campaign,
    present and future): first-touch emails never carry tracked/redirected links. Link
    redirects are a spam-filter negative signal exactly when placement is most fragile;
    click analytics begin with follow-ups where engagement intent already exists."""
    if is_first_touch:
        click_base = ""
    # release audit 2: resolve the applicable campaign immediately before submission on EVERY
    # path — a campaign paused after enrollment must stop worker, manual-due and immediate
    # manual submissions identically. an unreadable campaign state denies rather than guesses.
    if campaign_id is None and dot_number:
        try:
            crow = conn.execute("SELECT campaign_id FROM outreach_leads WHERE dot_number=?", (dot_number,)).fetchone()
            if crow and crow["campaign_id"]:
                campaign_id = int(crow["campaign_id"])
            else:
                # release-check dec24: migrated leads may carry their campaign identity in the
                # enrollment ledger rather than the legacy lead row — resolve the correct
                # campaign there before concluding none applies.
                try:
                    erow = conn.execute(
                        "SELECT campaign_id FROM enrollments WHERE dot_number=? AND status IN ('active','positive') ORDER BY id DESC LIMIT 1",
                        (dot_number,),
                    ).fetchone()
                    if erow and erow["campaign_id"]:
                        campaign_id = int(erow["campaign_id"])
                except Exception:
                    pass
        except Exception:
            raise DispatchRefused("campaign_unknown: campaign state unreadable — fail closed")
    acct_ws = None
    try:
        if account_dict and account_dict.get("workspace_id"):
            acct_ws = int(account_dict["workspace_id"])
    except Exception:
        acct_ws = None
    dec = dispatch_decision(conn, recipient=recipient, dot_number=dot_number,
                            is_first_touch=is_first_touch, campaign_id=campaign_id, workspace_id=acct_ws)
    if not dec["allow"]:
        raise DispatchRefused(dec["rule"] + ": " + dec.get("reason", ""))
    if queue_id and submission_already_evidenced(conn, queue_id):
        raise DuplicateSubmissionRefused("prior submission evidence exists for queue row " + str(queue_id))
    # operator-cancellation race guard: an enrollment paused/closed while its row was
    # processing flips the row to cancelled mid-flight — the unconditional post-handoff
    # write would then resurrect it as sent and, worse, the mail would actually go out.
    # the reservation+handoff below is milliseconds, so rechecking here closes the window
    # for every human-speed cancellation. cancelled rows must never be submitted by ANY
    # path; other statuses are legitimate in-flight states on some manual paths.
    if queue_id:
        try:
            qrow = conn.execute("SELECT status FROM send_queue WHERE id=?", (queue_id,)).fetchone()
            if qrow and qrow["status"] == "cancelled":
                raise DispatchRefused("operator_cancelled: queue row cancelled while submission was being prepared — no handoff")
        except DispatchRefused:
            raise
        except Exception:
            pass  # unreadable is not evidence of cancellation; the other guards still hold
    _ensure_logical_id_columns(conn)
    if logical_id:
        # the durable logical identity is authoritative even when no queue row exists (manual
        # paths historically passed queue_id=0 — never a substitute for identity). prior accepted
        # or UNFINISHED evidence for this logical step forbids another handoff on any path.
        try:
            ev = conn.execute(
                "SELECT 1 FROM send_attempts WHERE logical_id=? AND (outcome='accepted' OR finished_at IS NULL) LIMIT 1",
                (logical_id,),
            ).fetchone()
        except Exception:
            raise DuplicateSubmissionRefused("attempt ledger unreadable — fail closed for logical identity " + logical_id)
        if ev:
            raise DuplicateSubmissionRefused("prior submission evidence exists for logical identity " + logical_id)
    # round-5 A3: THE final rendered-message gate, centralized — worker, direct, due,
    # staggered, broadcast, campaign, follow-up and retry paths all hand off through here,
    # so the final artifact is inspected exactly once, identically, everywhere. a nonempty
    # template whose merge field renders to an empty subject must never reach a provider.
    # warnings are operator-visible quality notes; only blocking findings refuse.
    try:
        _pf = message_preflight(subject, body, settings, is_followup=not is_first_touch)
        _pf_blocks = [f for f in _pf if f.get("severity") == "block"]
    except Exception:
        _pf_blocks = [{"check": "preflight_error", "detail": "preflight inspection itself failed — fail closed"}]
    if _pf_blocks:
        raise DispatchRefused("preflight_blocked: " + "; ".join(f["check"] for f in _pf_blocks[:4]) + " — " + str(_pf_blocks[0].get("detail") or "")[:160])
    corr = secrets.token_urlsafe(12)
    _ensure_logical_identity_index(conn)
    _ensure_sender_reservation_columns(conn)
    acct_id = 0
    try:
        if account_dict and account_dict.get("id"):
            acct_id = int(account_dict["id"])
    except Exception:
        acct_id = 0
    try:
        # round-5 A2: sender eligibility + remaining capacity are verified in the SAME write
        # transaction as the attempt reservation. BEGIN IMMEDIATE takes sqlite's write lock
        # up front, so two concurrent workers can never both observe one remaining slot and
        # both spend it — the second either blocks then re-reads the exhausted capacity or
        # fails the atomic claim. no enabled/verified/healthy sender with remaining capacity
        # means ZERO provider calls on every path, with a specific defer reason.
        conn.execute("BEGIN IMMEDIATE")
        try:
            n_acc = int(conn.execute("SELECT count(*) FROM sender_accounts").fetchone()[0])
            inventory_readable = True
        except Exception:
            n_acc = 0
            inventory_readable = False
        # P02 item 5: the GLOBAL daily limit is enforced inside the same write transaction —
        # two concurrent workers competing for the final global slot can never both reserve it.
        # usage reconciles attempt reservations with pre-migration sent_messages rows exactly
        # once (matched by provider_message_id).
        # independent-audit: re-read the operator limit from the settings table INSIDE the
        # reservation transaction — a limit lowered after claim but before handoff must stop
        # the submission. the caller's settings snapshot is stale by construction here.
        try:
            _live = conn.execute("SELECT value FROM settings WHERE key='daily_limit'").fetchone()
            _live_limit = parse_daily_limit((_live[0] if _live else None) if _live else settings.get("daily_limit"))
        except Exception:
            _live_limit = parse_daily_limit(settings.get("daily_limit"))
        global_limit = min(parse_daily_limit(settings.get("daily_limit")), _live_limit)
        if global_limit <= 0:
            conn.rollback()
            raise DispatchRefused("global_cap_zero: explicit global daily limit is zero — zero authorized sends on every path")
        if global_capacity_used_today(conn) >= global_limit:
            conn.rollback()
            raise DispatchRefused("global_cap_reached: global daily limit %d exhausted (reservations + sends today) — deferring; next check next business day" % global_limit)
        if acct_id:
            arow = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (acct_id,)).fetchone()
            if not arow:
                conn.rollback()
                raise DispatchRefused("sender_removed: sender account %d no longer exists — refusing handoff" % acct_id)
            if not int(arow["enabled"] or 0):
                conn.rollback()
                raise DispatchRefused("sender_disabled: sender account %d is disabled — refusing handoff; next check next worker cycle" % acct_id)
            if account_throttled(conn, acct_id):
                conn.rollback()
                raise DispatchRefused("sender_throttled: sender account %d in backoff — refusing handoff" % acct_id)
            cap = effective_daily_cap(dict(arow))
            reserved = sender_capacity_used_today(conn, acct_id)
            if cap <= 0 or int(reserved) >= cap:
                conn.rollback()
                raise DispatchRefused("sender_cap_reached: sender account %d at daily capacity (%d/%d reserved) — deferring; next check next worker cycle" % (acct_id, int(reserved), cap))
        else:
            # P02 item 1: the legacy zero-sender-account fallback is REMOVED. zero configured
            # accounts, zero enabled accounts, unreadable inventory or missing account selection
            # all mean zero marketing provider calls — never a silent settings-level send.
            # development and testing use isolated fake providers with explicit sender fixtures.
            conn.rollback()
            if not inventory_readable:
                raise DispatchRefused("sender_inventory_unreadable: cannot verify sender eligibility — failing closed, zero provider calls")
            if n_acc == 0:
                raise DispatchRefused("no_sender_configured: zero sender accounts configured — zero provider calls; configure an approved sender in Settings")
            raise DispatchRefused("no_eligible_sender: sender accounts exist but none was selected with remaining capacity — zero provider calls; never falling back to global credentials")
        try:
            if logical_id:
                # dec23 audit: check+insert as ONE atomic statement — sqlite evaluates the whole
                # INSERT...SELECT...WHERE NOT EXISTS in a single operation, so the evidence check
                # and the claim can never be split by a concurrent commit. zero rows inserted =
                # evidence appeared between the fast-path check and now = refuse.
                cur = conn.execute(
                    """INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,sender_account_id)
                       SELECT ?,?,?,?,?,?,?
                       WHERE NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=?
                                         AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
                    (queue_id or 0, corr, 1, recipient or "", now_iso(), logical_id, acct_id or None, logical_id),
                )
                if not (cur.rowcount and cur.rowcount > 0):
                    conn.rollback()
                    raise DuplicateSubmissionRefused("atomic evidence-guarded insert inserted zero rows — concurrent submission refused for " + logical_id)
            else:
                cur = conn.execute(
                    "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,sender_account_id) VALUES(?,?,?,?,?,?,?)",
                    (queue_id or 0, corr, 1, recipient or "", now_iso(), logical_id or "", acct_id or None),
                )
            conn.commit()
        except sqlite3.IntegrityError:
            # the atomic arbiter fired: another path already holds an open attempt for this
            # logical identity. this is the race the evidence SELECT cannot close — refuse.
            try:
                conn.rollback()
            except Exception:
                pass
            raise DuplicateSubmissionRefused("concurrent open attempt exists for logical identity " + (logical_id or "?") + " — atomic index refusal")
    except sqlite3.OperationalError as begin_exc:
        # BEGIN IMMEDIATE itself contention-failed: no reservation was made — nothing reached
        # the provider. surface as a retriable refusal, never as a send failure.
        try:
            conn.rollback()
        except Exception:
            pass
        raise DispatchRefused("reservation_contended: write lock unavailable — deferring to next cycle") from begin_exc
    attempt_id = cur.lastrowid
    try:
        message_id = send_email(client, settings, recipient, subject, body, pixel_url, unsub_url,
                                account_dict, click_base, first_send=is_first_touch,
                                extra_headers=extra_headers)
    except Exception:
        # caller classifies; the attempt close happens in the caller's error path where the
        # error text is known. re-raise with the attempt id attached for exactly that purpose.
        raise
    close_error = None
    for close_try in range(4):
        try:
            conn.execute(
                "UPDATE send_attempts SET finished_at=?,outcome='accepted',provider_message_id=? WHERE id=?",
                (now_iso(), message_id or "", attempt_id),
            )
            conn.commit()
            close_error = None
            break
        except sqlite3.OperationalError as lock_exc:
            if "locked" in str(lock_exc) and close_try < 3:
                time.sleep(0.3 * (close_try + 1))
                close_error = lock_exc
            else:
                close_error = lock_exc
                break
        except Exception as persist_exc:
            close_error = persist_exc
            break
    if close_error is not None:
        # release audit 1: the provider HAS accepted — a missing local acknowledgement write
        # must never authorize another submission. raise the dedicated post-handoff signal so
        # every error path quarantines as uncertain instead of classifying pre-submission.
        raise HandoffCompletedError(
            f"provider accepted (message id {message_id or 'unknown'}) but acceptance persistence failed: {close_error}"
        ) from close_error
    return message_id


class DispatchRefused(Exception):
    pass


class DuplicateSubmissionRefused(Exception):
    pass


SELECTION_PROFILE_KEYS = (
    ["send_status_" + k for k in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                                   "discontinued", "cancelled", "unknown", "none", "other")]
    + ["aq_share_" + k for k in ("active", "pending", "inactive", "other", "withdrawn", "revoked", "suspended", "none")]
    + ["aq_redistribute", "seq_for_status_" + "active"]
)


def _selection_snapshot(conn) -> dict:
    """Current targeting selection as a portable dict — statuses, shares, redistribution,
    sequence mappings. Deliberately EXCLUDES holds and the global pause: safety state is
    never part of a selection profile."""
    snap: dict = {}
    keys = ["send_status_" + k for k in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                                          "discontinued", "cancelled", "unknown", "none", "other")]
    keys += ["aq_share_" + k for k in ("active", "pending", "inactive", "other", "withdrawn", "revoked", "suspended", "none")]
    keys += ["aq_redistribute"]
    keys += ["seq_for_status_" + k for k in ("active", "pending", "inactive", "withdrawn", "revoked", "none", "other")]
    for k in keys:
        try:
            v = get_setting(conn, k)
            if v not in (None, ""):
                snap[k] = v
        except Exception:
            pass
    return snap


def save_selection_profile(conn, name: str) -> bool:
    """Save the current targeting selection as a named profile."""
    name = (name or "").strip()[:60]
    if not name:
        return False
    conn.execute(
        "CREATE TABLE IF NOT EXISTS selection_profiles(name TEXT PRIMARY KEY, snapshot TEXT, created_at TEXT, updated_at TEXT)"
    )
    ts = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO selection_profiles(name,snapshot,created_at,updated_at) VALUES(?,?,coalesce((SELECT created_at FROM selection_profiles WHERE name=?),?),?)",
        (name, json.dumps(_selection_snapshot(conn)), name, ts, ts),
    )
    conn.commit()
    return True


def list_selection_profiles(conn) -> list:
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS selection_profiles(name TEXT PRIMARY KEY, snapshot TEXT, created_at TEXT, updated_at TEXT)"
        )
        return [dict(r) for r in conn.execute("SELECT name, created_at, updated_at FROM selection_profiles ORDER BY name").fetchall()]
    except Exception:
        return []


def apply_selection_profile(conn, name: str) -> bool:
    """Apply a saved profile to live targeting settings. NEVER touches holds, the global
    pause, or any safety state — those are operator decisions independent of targeting."""
    try:
        row = conn.execute("SELECT snapshot FROM selection_profiles WHERE name=?", ((name or "").strip(),)).fetchone()
    except Exception:
        return False
    if not row:
        return False
    try:
        snap = json.loads(row["snapshot"] or "{}")
    except Exception:
        return False
    ts = now_iso()
    for k, v in snap.items():
        if k.startswith("status_hold_") or k == "sending_paused":
            continue  # belt-and-suspenders: safety keys never apply even if hand-edited in
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, str(v), ts))
    conn.commit()
    return True


@router.get("/api/ses/selection-profiles")
def list_profiles_api():
    conn = connect()
    try:
        return {"profiles": list_selection_profiles(conn)}
    finally:
        conn.close()


@router.post("/api/ses/selection-profiles")
def save_profile_api(payload: dict[str, Any]):
    conn = connect()
    try:
        ok = save_selection_profile(conn, (payload or {}).get("name", ""))
        if not ok:
            raise HTTPException(status_code=400, detail="name required")
        return {"ok": True, "profiles": list_selection_profiles(conn)}
    finally:
        conn.close()


@router.post("/api/ses/selection-profiles/apply")
def apply_profile_api(payload: dict[str, Any]):
    conn = connect()
    try:
        ok = apply_selection_profile(conn, (payload or {}).get("name", ""))
        if not ok:
            raise HTTPException(status_code=404, detail="profile not found")
        return {"ok": True}
    finally:
        conn.close()


def submission_already_evidenced(conn: sqlite3.Connection, queue_id: int) -> bool:
    """Independent-audit P0: before ANY provider handoff, inspect attempt history. An accepted
    attempt — or an unfinished one (in-flight or crashed mid-handoff) — is proof a submission
    may already exist at the provider. Automatic resubmission in either case can duplicate the
    carrier's email, so it is forbidden regardless of the queue row's status."""
    try:
        row = conn.execute(
            "SELECT count(*) FROM send_attempts WHERE queue_id=? AND (outcome='accepted' OR finished_at IS NULL)",
            (int(queue_id),),
        ).fetchone()
        return bool(row and row[0])
    except Exception:
        # unreadable ledger must fail CLOSED for resubmission safety
        return True


def classify_send_error(error: str) -> tuple[str, bool, int]:
    """BUG 9: classify provider/SMTP failures -> (class, retryable, backoff_minutes).
    permanent recipient failures are never retried; throttling backs off longest;
    auth/config errors are not retryable per-message (need operator intervention)."""
    e = (error or "").lower()
    if not e:
        return "unknown", True, 15
    if PERMANENT_SMTP_RE.search(e):
        return "permanent_recipient", False, 0
    if AUTH_ERROR_RE.search(e):
        return "auth_config", False, 0
    if THROTTLE_ERROR_RE.search(e) or "rate" in e and "limit" in e:
        return "provider_throttle", True, 60
    if "remaining daily capacity" in e:
        return "capacity", True, 45
    # spec 02.3: errors AFTER bytes may have reached the provider are UNCERTAIN handoffs —
    # a timeout/reset mid-conversation can mean the provider accepted and the ack died.
    # these are never automatically resubmitted: they quarantine for reconciliation.
    # "unexpectedly closed"/"server disconnected": the classic post-acceptance smtp death —
    # DATA or final dot was already transmitted, ack never arrived. ambiguous = uncertain.
    if any(t in e for t in ("timeout", "timed out", "connection reset", "reset by peer", "broken pipe", "eof", "incomplete", "unexpectedly closed", "server disconnected", "connection closed")):
        return "uncertain_handoff", False, 0
    # provably pre-submission failures (nothing reached the wire) are safe retryables
    if any(t in e for t in ("refused", "unreachable", "try again", "temporar", "421", "450", "452", "name or service", "dns")):
        return "temporary", True, 15
    if "database" in e or "sqlite" in e or "locked" in e:
        return "database", True, 5
    return "unknown", True, 15

def record_accepted_send(conn, *, dot_number, template_id, sequence_id, step_order, recipient,
                         subject, body, provider_message_id, tracking_token="", sender_account_id=None,
                         rfc_message_id="", body_hash="", created_at=None, campaign_id=None):
    """Single persistence path for provider-accepted sends (spec 02.1): named fields make
    column/value mismatches structurally impossible. Every marketing path records acceptance
    through here so provider ID, account, body hash and timestamps are always complete."""
    return conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,
           provider_message_id,tracking_token,status,error,created_at,sender_account_id,rfc_message_id,body_hash,campaign_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (dot_number, template_id, sequence_id, step_order, recipient, subject, body,
         provider_message_id, tracking_token, "sent", "", created_at or now_iso(),
         sender_account_id, rfc_message_id or "", body_hash or "", campaign_id),
    )


def permission_record(conn, contact: str, channel: str = "email", purpose: str = "recruiting") -> dict | None:
    """Latest permission ledger row for a contact+channel+purpose (spec 01.4)."""
    try:
        row = conn.execute(
            "SELECT * FROM recipient_permissions WHERE lower(contact)=lower(?) AND channel=? AND purpose=? ORDER BY id DESC LIMIT 1",
            (contact or "", channel, purpose),
        ).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def permission_withdraw(conn, contact: str, channel: str, reason: str, source: str = "recipient") -> None:
    """Record a withdrawal of permission — unsubscribe, complaint, DNC, verbal request.
    Withdrawals are terminal: nothing automatically reverses them (spec 01.4)."""
    ts = now_iso()
    try:
        conn.execute(
            """INSERT INTO recipient_permissions(contact,channel,purpose,status,source,withdrawn_ts,withdrawal_reason,created_at,updated_at)
               VALUES(?,?,?,'withdrawn',?,?,?,?,?)""",
            ((contact or "").lower(), channel, "recruiting", source, ts, reason or "", ts, ts),
        )
    except Exception:
        pass


def recipient_eligible(conn, contact: str, channel: str = "email") -> tuple[bool, str]:
    """Channel-aware eligibility (spec 01.4, operator-clarified Dec 22).

    Email: CAN-SPAM opt-out regime — B2B cold outreach needs no prior opt-in; ONLY an explicit
    withdrawal (unsubscribe/complaint) hard-stops. Missing/unknown/expired records do not block.
    The ledger still never infers permission from an FMCSA listing or mailbox validity.

    SMS/calls: TCPA — affirmative documented consent required, currently effective, unexpired.
    """
    rec = permission_record(conn, contact, channel)
    if rec and rec["status"] == "withdrawn":
        return False, "permission withdrawn: " + (rec.get("withdrawal_reason") or "")
    if channel in ("sms", "call", "voice"):
        if not rec or rec["status"] != "affirmative":
            return False, "no affirmative consent on file for " + channel
        if rec.get("expiry_ts") and rec["expiry_ts"] < now_iso():
            return False, "permission expired"
        # a grant effective in the future authorizes nothing today — eligibility is
        # evaluated at the moment of the decision, never in advance (release audit 3).
        if rec.get("effective_ts") and rec["effective_ts"] > now_iso():
            return False, "permission not yet effective"
    return True, ""


def _workspace_for_campaign(conn, campaign_id) -> int | None:
    """Resolve a campaign's workspace: direct column first, then the link table. None means
    legacy/unlinked — the global settings layer applies, never a guess."""
    if not campaign_id:
        return None
    try:
        row = conn.execute("SELECT workspace_id FROM campaigns WHERE id=?", (int(campaign_id),)).fetchone()
        if row and (row["workspace_id"] if hasattr(row, "keys") else row[0]):
            return int(row["workspace_id"] if hasattr(row, "keys") else row[0])
    except Exception:
        pass
    try:
        row = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (int(campaign_id),)).fetchone()
        if row and (row["workspace_id"] if hasattr(row, "keys") else row[0]):
            return int(row["workspace_id"] if hasattr(row, "keys") else row[0])
    except Exception:
        pass
    return None


def dispatch_decision(conn, recipient: str = "", dot_number: str = "", is_first_touch: bool = False,
                      campaign_id: int | None = None, when=None, workspace_id: int | None = None) -> dict:
    """Unified pre-dispatch policy evaluation (spec 01): ONE authorization decision shared by
    immediate sends, manual due sends, the worker, broadcasts, retries and re-engagement.
    Side-effect-free — pure evaluation, safe for previews. Checked at enrollment, scheduling
    and immediately before provider handoff. Returns allow/rule/reason/next_eligible."""
    recipient = (recipient or "").strip().lower()
    # per-workspace operational settings: campaign-derived workspace wins (the campaign is the
    # authoritative business context); the caller-supplied workspace (e.g. sender-account-derived)
    # is the fallback. Neither present = the global layer exactly as before — zero behavior
    # change until the first override row exists.
    ws_eff = workspace_id or _workspace_for_campaign(conn, campaign_id)
    settings = ses_settings_ws(conn, ws_eff) if ws_eff else ses_settings(conn)
    if when is None:
        # policy time comes from the clock abstraction, not a raw datetime.now — production
        # behavior identical (real clock), but tests can pin determinism at one source
        try:
            from app.clock import now_utc as _clock_now
            # now_utc() returns NAIVE UTC, but sending_policy's documented naive-input
            # semantic is business-local wall clock (the test corpus depends on it) —
            # passing the naive value through made production weekday/holiday evaluation
            # wrong by the UTC offset: friday 4-5pm PT evaluated as saturday and follow-ups
            # were refused in the last hour of every friday window. pin the correct
            # timezone here so the policy layer's astimezone conversion is truthful.
            when = _clock_now().replace(tzinfo=timezone.utc)
        except Exception:
            when = None
    # 1. global emergency stop — no marketing submissions from any entry point
    if (settings.get("sending_paused") or "0") in ("1", "true", "yes", "on"):
        return {"allow": False, "rule": "global_pause", "reason": "global sending pause is active", "next_eligible": None}
    # 2. campaign delivery pause — no submissions for a paused campaign, including queued work
    if campaign_id:
        try:
            crow = conn.execute("SELECT active FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
            if crow is None:
                return {"allow": False, "rule": "campaign_missing", "reason": f"campaign {campaign_id} does not exist — nothing is eligible for it", "next_eligible": None}
            if not int(crow["active"] or 0):
                return {"allow": False, "rule": "campaign_paused", "reason": f"campaign {campaign_id} delivery paused", "next_eligible": None}
        except Exception:
            # eligibility data unreadable — deny rather than guess (spec 01.2)
            return {"allow": False, "rule": "campaign_unknown", "reason": "campaign state unreadable", "next_eligible": None}
        # release-check dec24 CRITICAL: the workspace lifecycle is authoritative at the final
        # submission boundary — a portal pause/archive/draft must stop the worker, manual,
        # retry and simultaneous paths identically. campaigns without any link are legacy
        # pre-migration rows and keep their existing behavior.
        try:
            lrow = conn.execute("SELECT lifecycle, sending_enabled FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        except Exception:
            lrow = "unreadable"
        if lrow == "unreadable":
            return {"allow": False, "rule": "workspace_unknown", "reason": "workspace link state unreadable — fail closed", "next_eligible": None}
        if lrow is not None:
            try:
                lws = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
                if lws is not None and workspace_id and int(lws["workspace_id"] or 0) != int(workspace_id):
                    return {"allow": False, "rule": "workspace_mismatch", "reason": f"submission workspace {workspace_id} does not match campaign {campaign_id} workspace — misrouted, never send", "next_eligible": None}
            except Exception:
                return {"allow": False, "rule": "workspace_unknown", "reason": "workspace membership unreadable — fail closed", "next_eligible": None}
            lc = (lrow["lifecycle"] or "").strip().lower()
            if lc in ("paused", "archived", "draft"):
                return {"allow": False, "rule": "workspace_" + lc, "reason": f"campaign {campaign_id} workspace lifecycle is {lc} — no submissions", "next_eligible": None}
            if lc == "active" and not int(lrow["sending_enabled"] or 0):
                return {"allow": False, "rule": "workspace_sending_off", "reason": f"campaign {campaign_id} sending disabled at workspace level", "next_eligible": None}
    # 3. recipient suppression — blocklist/unsubscribe/complaint/hard-bounce oracle
    if recipient:
        try:
            if is_blocked(conn, recipient):
                return {"allow": False, "rule": "recipient_suppressed", "reason": "recipient is suppressed", "next_eligible": None}
        except Exception:
            return {"allow": False, "rule": "suppression_unknown", "reason": "suppression state unreadable", "next_eligible": None}
    # 3b. recipient permission ledger — withdrawn/expired consent is a hard stop (spec 01.4)
    if recipient:
        try:
            ok_perm, why_perm = recipient_eligible(conn, recipient, "email")
            if not ok_perm:
                return {"allow": False, "rule": "permission_ineligible", "reason": why_perm, "next_eligible": None}
        except Exception:
            # independent-audit: an UNREADABLE permission ledger is not consent — fail closed.
            return {"allow": False, "rule": "permission_unknown", "reason": "permission ledger unreadable — fail closed", "next_eligible": None}
    # 4. authority reputation hold — PRIORITY SIGNAL ONLY, never a hard stop (operator
    # directive jan 1: "even when some categories are on hold (auto or manual), the full
    # daily available capacity should be used"). holds shape intake ordering in the
    # planner (held pools backfill last, newest-first); they never cancel sends.
    # rationale: (a) follow-up recipients are already proven deliverable by the first
    # successful send — cancelling them on pool statistics is logically wrong and was
    # the dec31/jan1 mass-cancellation churn; (b) first-touch protection lives in
    # per-email/per-domain bounce suppression and newest-first ordering, not pool blocks.
    # enforcement measurement continues in enforce_status_health for visibility/alerting.

    # 4b. scoped operator holds (spec 01.3): hold unsent first touches / hold pending follow-ups —
    # deliberately separate from intake-only targeting switches and the global emergency stop.
    ft_key = "hold_first_touches" if is_first_touch else "hold_followups"
    if (get_setting(conn, ft_key) or "").strip() in ("1", "true", "yes", "on"):
        return {"allow": False, "rule": ft_key, "reason": ("first touches held by operator" if is_first_touch else "follow-ups held by operator"), "next_eligible": "when the hold is lifted"}
    # 5. per-day sending policy — first touches vs follow-ups, rechecked at dispatch time
    try:
        pol = sending_policy(conn, when)
        if is_first_touch and not pol.get("first_touch", True):
            return {"allow": False, "rule": "day_policy_first_touch", "reason": "first touches disabled today by schedule policy", "next_eligible": "next permitted day"}
        if not is_first_touch and not pol.get("followup", True):
            return {"allow": False, "rule": "day_policy_followup", "reason": "follow-ups disabled today by schedule policy", "next_eligible": "next permitted day"}
    except Exception:
        pass
    # 6. rolling weekly contact limit — rechecked after scheduling, before handoff
    if recipient:
        try:
            cap = int(settings.get("max_weekly_per_lead") or 0)
        except Exception:
            cap = 0
        if cap > 0:
            try:
                week_ago = iso_z(datetime.utcnow() - timedelta(days=7))
                n = conn.execute(
                    "SELECT count(*) FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' AND created_at >= ?",
                    (recipient, week_ago)).fetchone()[0] or 0
                if n >= cap:
                    return {"allow": False, "rule": "weekly_limit", "reason": f"weekly contact limit {cap} reached ({n} in 7d)", "next_eligible": "rolling 7d window"}
            except Exception:
                pass
    # 7. cross-workspace shared frequency guard — rechecked at dispatch, not just at enqueue:
    # a contact mailed by one business within the guard window must not receive the sibling
    # business's marketing days later even if the row was enqueued before the first send.
    # same-workspace sends are unaffected, so legacy single-workspace operation is unchanged.
    # DispatchRefused defers (never cancels) — the row retries when the window opens.
    if recipient and campaign_id:
        try:
            from app.workspaces import shared_frequency_check  # deferred: import graph hygiene
            link_row = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (int(campaign_id),)).fetchone()
            if link_row and link_row["workspace_id"]:
                freq = shared_frequency_check(conn, recipient, int(link_row["workspace_id"]))
                if not freq["eligible"]:
                    return {"allow": False, "rule": "shared_frequency_guard",
                            "reason": freq.get("detail") or "another workspace mailed this contact recently",
                            "next_eligible": f"{freq.get('next_eligible_days', '?')}d"}
        except Exception:
            pass
    return {"allow": True, "rule": "ok", "reason": "", "next_eligible": None}


def message_preflight(subject: str, body: str, settings: dict | None = None, is_followup: bool = False) -> list[dict]:
    """M2.7: deterministic pre-send message inspection. each finding: check/severity/detail.
    severity 'block' = the message must not send (compliance or broken content);
    'warn' = operator-visible quality issue. no network, no guessing — string evidence only."""
    findings: list[dict] = []
    subj = subject or ""
    txt = body or ""
    settings = settings or {}
    # unexpanded template placeholders — a carrier must never receive raw merge syntax
    import re as _re
    leftover = _re.findall(r"\{\{\s*[a-z_][a-z0-9_]*\s*\}\}", txt, _re.I) + _re.findall(r"\{\{\s*[a-z_][a-z0-9_]*\s*\}\}", subj, _re.I)
    leftover = [m for m in leftover if "unsubscribe" not in m.lower()]
    if leftover:
        findings.append({"check": "unexpanded_placeholders", "severity": "block",
                         "detail": "unexpanded merge fields: " + ", ".join(sorted(set(leftover))[:5])})
    if not subj.strip():
        findings.append({"check": "subject_missing", "severity": "block", "detail": "empty subject"})
    if len(txt.strip()) < 20:
        findings.append({"check": "body_trivial", "severity": "warn", "detail": "body under 20 chars — not a real message"})
    # misleading reply/forward prefixes on FIRST touches — several states treat a fake 'Re:'
    # cold email as deceptive; follow-ups threading a real conversation are exempt.
    if not is_followup and _re.match(r"^\s*(re|fwd?)\s*:", subj, _re.I):
        findings.append({"check": "misleading_reply_prefix", "severity": "warn",
                         "detail": "subject impersonates a reply on a first touch"})
    # legal identity + postal contact (CAN-SPAM) — the compliance footer normally adds these;
    # preflight verifies the final artifact actually carries them.
    _addr = (settings.get("postal_address") or "").strip()
    if not _addr or "[Add your postal address]" in _addr:
        findings.append({"check": "postal_contact", "severity": "block",
                         "detail": "no valid postal address configured — CAN-SPAM requires one in every message"})
    elif _addr.lower() not in txt.lower():
        findings.append({"check": "postal_contact", "severity": "block",
                         "detail": "configured postal address absent from the final rendered body"})
    if "unsub" not in txt.lower():
        findings.append({"check": "unsubscribe_missing", "severity": "block",
                         "detail": "no unsubscribe mechanism present in the final body"})
    # broken links — malformed protocol-relative or empty hrefs in html bodies
    for m in _re.findall(r'href=["\']([^"\']*)["\']', txt, _re.I):
        if not m.startswith(("http://", "https://", "mailto:")):
            findings.append({"check": "broken_link", "severity": "warn", "detail": f"non-absolute or empty href: {m[:60]}"})
            break
    # legal identity: sender company/name should appear somewhere in the body
    sender_name = (settings.get("sender_name") or "").strip()
    if sender_name and sender_name.lower() not in txt.lower():
        findings.append({"check": "sender_identity", "severity": "warn",
                         "detail": "configured sender name absent from body — identity unclear to recipient"})
    return findings


def first_touch_share(conn) -> float:
    """Guaranteed minimum share of the day's sends reserved for first-touch (step_order=1)
    rows when capacity is scarce — follow-ups may not monopolize a ramp-capped day.
    Configurable via first_touch_share setting (0 disables, 1 = first-touch always first).
    Default 0.5: half the day's capacity is guaranteed available to new-contact acquisition."""
    try:
        raw = get_setting(conn, "first_touch_share", "0.5")
        share = float(raw if raw not in (None, "") else "0.5")
    except Exception:
        share = 0.5
    import math
    if not math.isfinite(share):
        # nan/inf parse as floats but bypass min/max clamping through IEEE comparison
        # semantics — a malformed non-finite setting must mean the default, never an
        # accidental extreme (OC-5 round-23 review)
        share = 0.5
    return max(0.0, min(1.0, share))


def _claim_ordered(conn, ts_now: str, day_start: str, day_end: str, has_link: bool, first_touch_only: bool) -> int | None:
    # first-touch means coalesce(step_order,1)<=1 everywhere in this codebase (step_order 0
    # and NULL are first-touch in the dispatch guards and analytics) — the share mechanism
    # uses the same definition. SQL functions cannot be table-alias-qualified, so the filter
    # is spelled out per branch rather than string-substituted.
    if not has_link:
        ft_filter = "AND coalesce(step_order,1)<=1" if first_touch_only else ""
        row = conn.execute(
            f"""SELECT id FROM send_queue
               WHERE status='pending' AND scheduled_at<=? {ft_filter}
               ORDER BY step_order DESC, scheduled_at ASC LIMIT 1""",
            (ts_now,),
        ).fetchone()
        return int(row["id"]) if row else None
    ft_filter = "AND coalesce(sq.step_order,1)<=1" if first_touch_only else ""
    row = conn.execute(
        f"""
        SELECT sq.id FROM send_queue sq
        LEFT JOIN campaign_workspace_link l ON l.campaign_id = sq.campaign_id
        WHERE sq.status='pending' AND sq.scheduled_at<=? {ft_filter}
        ORDER BY
          COALESCE((SELECT count(*) FROM send_queue s2
                    LEFT JOIN campaign_workspace_link l2 ON l2.campaign_id = s2.campaign_id
                    WHERE s2.status='sent' AND s2.updated_at>=? AND s2.updated_at<?
                      AND COALESCE(l2.workspace_id,-1) = COALESCE(l.workspace_id,-1)), 0) ASC,
          sq.step_order DESC, sq.scheduled_at ASC
        LIMIT 1
        """,
        (ts_now, day_start, day_end),
    ).fetchone()
    return int(row["id"]) if row else None


def next_claimable_id(conn, ts_now: str) -> int | None:
    """Fair tenant scheduling: when several workspaces (or the legacy funnel — null-campaign
    rows form a tenant of their own) have due rows, the LEAST-SERVED tenant goes first, so no
    single workspace's backlog may starve the others. per-tenant sent-today counts come from
    send_queue itself; ties fall through to the original step_order/scheduled_at ordering, so
    single-tenant behavior is byte-identical to before.

    First-touch guarantee (dec 28, operator-approved): while the day's first-touch share of
    sends is below first_touch_share (default 0.5) and a first-touch row is due, the first-touch
    row is claimed first — otherwise step_order DESC ordering means step-1 rows are claimed
    dead last and a follow-up wave can consume the entire ramp-capped day (observed in
    production dec 28: 865 follow-ups, zero first-touches)."""
    day_start, day_end = business_day_bounds_utc()
    # fairness requires the workspace schema; legacy single-business databases (and any
    # pre-migration environment) fall back to the original ordering — correctness first:
    # fairness is only meaningful when tenants exist.
    has_link = conn.execute(
        "SELECT count(*) c FROM sqlite_master WHERE type='table' AND name='campaign_workspace_link'"
    ).fetchone()["c"]
    share = first_touch_share(conn)
    if share > 0:
        stat = conn.execute(
            "SELECT count(*) total, sum(case when coalesce(step_order,1)<=1 then 1 else 0 end) ft FROM send_queue WHERE status='sent' AND updated_at>=? AND updated_at<?",
            (day_start, day_end),
        ).fetchone()
        total = int((stat["total"] if stat else 0) or 0)
        ft = int((stat["ft"] if stat else 0) or 0)
        # zero sends yet: legacy ordering applies — the share mechanism engages from the
        # first send of the day (a follow-up first send makes the ratio 0, so first-touch
        # is preferred from send two onward). this preserves the documented byte-identical
        # ordering contract for the day-start edge while losing at most one send of priority.
        deficit = total > 0 and (ft / total) < share
        if deficit:
            cid = _claim_ordered(conn, ts_now, day_start, day_end, bool(has_link), first_touch_only=True)
            if cid is not None:
                return cid
    return _claim_ordered(conn, ts_now, day_start, day_end, bool(has_link), first_touch_only=False)


def process_send_queue(max_items: int = 1) -> dict[str, Any]:
    if not os.path.exists(_fmcsa_path_str()):
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    processed: list[dict[str, Any]] = []
    try:
        ensure_fmcsa_attached(conn)
        conn.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
        # spec 02.2: NO inline reset here — orphan recovery is owned solely by
        # recover_orphaned_processing under the single 30-minute lease policy.
        settings = ses_settings(conn)
        daily_limit = parse_daily_limit(settings.get("daily_limit"))
        if (settings.get("sending_paused") or "0") == "1":
            return {"processed": 0, "items": [], "deferred": "sending paused in settings"}
        from app.clock import now_utc as _now_utc
        _bstart, _bend = business_day_bounds_utc()
        today_stat = conn.execute(
            "SELECT count(*) total, sum(case when bounced_at is not null then 1 else 0 end) bnc FROM sent_messages WHERE status='sent' AND created_at>=? AND created_at<?",
            (_bstart, _bend),
        ).fetchone()
        # trailing 3h window, not the calendar day: a calendar-day measure deadlocks —
        # once tripped it blocks the very sends that would dilute the ratio back under
        # the ceiling, so one dirty tranche kills the whole day (production jan 2: 19
        # bounces in a single morning hour paused 9+ hours of clean capacity). a trailing
        # window keeps the protection real — sustained high bounce still pauses — but the
        # pause expires naturally as the dirty window slides out.
        trail_stat = conn.execute(
            "SELECT count(*) total, sum(case when bounced_at is not null then 1 else 0 end) bnc FROM sent_messages WHERE status='sent' AND created_at >= clockts('-3 hours')",
        ).fetchone()
        if trail_stat and int(trail_stat["total"] or 0) >= 10 and (int(trail_stat["bnc"] or 0) / int(trail_stat["total"])) > 0.08:
            return {"processed": 0, "items": [], "deferred": "auto-paused: bounce rate above 8% in trailing 3h"}
        rolling = conn.execute(
            "SELECT count(*) total, sum(case when bounced_at is not null then 1 else 0 end) bnc, sum(case when complained_at is not null then 1 else 0 end) cmp FROM sent_messages WHERE status='sent' AND created_at >= clockts('-7 days')",
        ).fetchone()
        if rolling and int(rolling["total"] or 0) >= 50:
            brate = int(rolling["bnc"] or 0) / int(rolling["total"])
            crate = int(rolling["cmp"] or 0) / int(rolling["total"])
            if brate > 0.03:
                print(f"REPUTATION GUARD: rolling 7d bounce rate {brate:.2%} > 3% — pausing all sends", flush=True)
                return {"processed": 0, "items": [], "deferred": f"auto-paused: rolling bounce rate {brate:.1%} exceeds 3%"}
            if crate > 0.0008:
                print(f"REPUTATION GUARD: rolling 7d complaint rate {crate:.3%} > 0.08% — pausing all sends", flush=True)
                return {"processed": 0, "items": [], "deferred": f"auto-paused: rolling complaint rate {crate:.2%} exceeds 0.08%"}
        total_budget = daily_send_budget(conn, settings)
        already_today = int((today_stat["total"] if today_stat else 0) or 0)
        hour_budget = hourly_send_budget(settings, total_budget, already_today)
        pace_cap = hour_pace_allowance(hour_budget)
        if sends_this_hour(conn) >= hour_budget:
            return {"processed": 0, "items": [], "deferred": f"paced: hourly budget {hour_budget} reached (spreading {total_budget}/day across window)"}
        if sends_this_hour(conn) >= pace_cap:
            return {"processed": 0, "items": [], "deferred": f"paced: minute allowance {pace_cap}/{hour_budget} reached — spreading sends evenly across the hour"}
        for _ in range(max(1, min(max_items, 20))):
            ts_now = now_iso()
            in_flight = int((conn.execute("SELECT count(*) c FROM send_queue WHERE status='processing'").fetchone()["c"] or 0))
            if int((conn.execute("SELECT count(*) c FROM sent_messages WHERE status='sent' AND created_at>=?", (ct_midnight_utc(),)).fetchone()["c"] or 0)) + in_flight >= total_budget:
                break
            if sends_this_hour(conn) + in_flight >= hour_budget:
                break
            if sends_this_hour(conn) + in_flight >= hour_pace_allowance(hour_budget):
                break
            # fair tenant scheduling lives in next_claimable_id — extracted so the ordering
            # policy is unit-testable in isolation; the worker only performs the atomic claim.
            _cid = next_claimable_id(conn, ts_now)
            claim = None
            if _cid is not None:
                claim = conn.execute(
                    """
                    UPDATE send_queue SET status='processing',attempts=attempts+1,updated_at=?
                    WHERE id=? AND status='pending'
                    RETURNING *
                    """,
                    (ts_now, _cid),
                ).fetchone()
            conn.commit()
            if not claim:
                break
            item: dict[str, Any] = {"id": claim["id"], "dot_number": claim["dot_number"], "recipient": claim["recipient"]}
            rcpt = (claim["recipient"] or "").strip().lower()
            dom = rcpt.split("@")[-1] if "@" in rcpt else ""
            lead_state = conn.execute(
                "SELECT status FROM outreach_leads WHERE dot_number=?",
                (claim["dot_number"],),
            ).fetchone()
            # release audit 2: implicit note-based domain inference removed here too —
            # individual opt-outs never suppress other contacts at the domain; explicit
            # organization-wide rows are enforced through the blocklist checks below.
            bl_hit = conn.execute(
                "SELECT count(*) c FROM blocklist WHERE lower(value)=lower(?) AND kind='email'", (rcpt,)
            ).fetchone() if rcpt else {"c": 0}
            suppressed_now = (lead_state and lead_state["status"] in ("do_not_contact", "not_interested", "unsubscribed")) or (bl_hit and int(bl_hit["c"] or 0) > 0) or is_blocked(conn, rcpt)
            if suppressed_now:
                conn.execute(
                    "UPDATE send_queue SET status='cancelled',error='suppressed at send time',updated_at=? WHERE id=?",
                    (now_iso(), claim["id"]),
                )
                conn.commit()
                item.update({"status": "suppressed", "note": "recipient suppressed after enqueue — send aborted"})
                processed.append(item)
                continue
            # enrollment-liveness invariant (approval batch item 5): a queue row staged
            # for a specific enrollment must never dispatch when that enrollment is gone
            # or no longer active — pause/close/delete must mean the mail never leaves.
            if claim["enrollment_id"] is not None:
                try:
                    enr = conn.execute(
                        "SELECT status FROM enrollments WHERE id=?", (claim["enrollment_id"],),
                    ).fetchone()
                except Exception:
                    # table missing/unreadable while a row references it: unverifiable —
                    # the invariant then defaults to never-send rather than crash-looping
                    enr = "unverifiable"
                if enr == "unverifiable" or not enr or (enr["status"] or "") != "active":
                    why = "unverifiable" if enr == "unverifiable" else "missing or inactive"
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error=? ,updated_at=? WHERE id=?",
                        (f"enrollment {why} at send time", now_iso(), claim["id"]),
                    )
                    conn.commit()
                    item.update({"status": "cancelled", "note": f"enrollment {why} — send aborted"})
                    processed.append(item)
                    continue
            # cyber2027 send-time recheck: rows belonging to the program re-verify the
            # series is still active and the business still passes the 50+ eligibility
            # policy NOW — not at enqueue time. Opt-outs/replies/deals since enqueue also
            # cancel. Queued-stale rows never dispatch on old evidence.
            try:
                _c27_sid = claim["cyber2027_series_id"] if "cyber2027_series_id" in claim.keys() else None
            except Exception:
                _c27_sid = None
            if _c27_sid is not None:
                from app.cyber2027_api import opt_out_check as _c27_optout, eligibility_lookup as _c27_lookup
                from app import cyber2027 as _c27
                _c27_ser = conn.execute("SELECT phase FROM cyber2027_series WHERE id=?", (int(_c27_sid),)).fetchone()
                _c27_biz = conn.execute(
                    "SELECT b.* FROM cyber2027_business b JOIN cyber2027_series s ON s.business_id=b.id WHERE s.id=?", (int(_c27_sid),)
                ).fetchone()
                _cancel = None
                if not _c27_ser or _c27_ser["phase"] in ("stopped", "done"):
                    _cancel = "series stopped or complete"
                elif _c27_biz and _c27_optout(conn, _c27_biz):
                    _cancel = "opt-out/reply/active-deal since enqueue"
                elif _c27_biz:
                    _lead = _c27_lookup(conn, _c27_biz["dot_number"])
                    if _lead is None:
                        _cancel = "registry record missing — unverifiable"
                    else:
                        # warmup_active=None: the intake band (10-14 warmup / 15+ standard) is a
                        # point-in-time FUNNEL policy, not a continuing-eligibility invariant.
                        # a 12-truck carrier admitted during warmup must finish its series even
                        # after warmup ends — re-applying the band here cancelled exactly those
                        # carriers (independent-audit case). authority loss, opt-outs, replies
                        # and deals still stop the series above.
                        _dec = _c27.evaluate_eligibility(_lead, warmup_active=None)
                        if _dec["verdict"] != "eligible":
                            _cancel = "eligibility lost since enqueue: " + (_dec["reasons"][0] if _dec["reasons"] else "?")[:150]
                if _cancel:
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE id=?",
                        ("cyber2027 recheck: " + _cancel, now_iso(), claim["id"]),
                    )
                    conn.commit()
                    item.update({"status": "cancelled", "note": "cyber2027 send-time recheck failed — " + _cancel})
                    processed.append(item)
                    continue

            _ensure_schema(conn)
            dup_window = int(get_setting(conn, "duplicate_window_days") or 30)
            dupe_hit = None
            dupe_reason = ""
            if claim["sequence_id"] is not None:
                row_d = conn.execute(
                    """
                    SELECT dot_number FROM sent_messages
                    WHERE lower(recipient)=lower(?) AND status='sent'
                      AND coalesce(sequence_id,-1)=coalesce(?, -1) AND coalesce(step_order,-1)=coalesce(?, -1)
                      AND dot_number != ? LIMIT 1
                    """,
                    (rcpt, claim["sequence_id"], claim["step_order"], claim["dot_number"]),
                ).fetchone()
                if row_d:
                    dupe_hit = row_d["dot_number"]
                    dupe_reason = "duplicate: same recipient+step already sent via another lead record"
            else:
                row_d = conn.execute(
                    """
                    SELECT dot_number FROM sent_messages
                    WHERE lower(recipient)=lower(?) AND status='sent'
                      AND coalesce(template_id,-1)=coalesce(?, -1)
                      AND created_at >= clockts(?)
                      AND dot_number != ? LIMIT 1
                    """,
                    (rcpt, claim["template_id"], f"-{dup_window} days", claim["dot_number"]),
                ).fetchone()
                if row_d:
                    dupe_hit = row_d["dot_number"]
                    dupe_reason = f"duplicate: same template sent to this address within {dup_window} days"
            if not dupe_hit and claim["sequence_id"] is not None:
                row_f = conn.execute(
                    """
                    SELECT dot_number, sequence_id FROM send_queue
                    WHERE lower(recipient)=lower(?) AND status='pending'
                      AND dot_number != ? AND sequence_id IS NOT NULL
                      AND coalesce(sequence_id,-1) != coalesce(?, -1) LIMIT 1
                    """,
                    (rcpt, claim["dot_number"], claim["sequence_id"]),
                ).fetchone()
                if row_f:
                    dupe_hit = row_f["dot_number"]
                    dupe_reason = "duplicate: address already active in another funnel"
            if dupe_hit:
                ts_d = now_iso()
                conn.execute(
                    "UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE id=?",
                    (dupe_reason, ts_d, claim["id"]),
                )
                conn.execute(
                    "UPDATE send_queue SET status='cancelled',error='duplicate lead record — funnel stopped',updated_at=? WHERE dot_number=? AND status='pending'",
                    (ts_d, claim["dot_number"]),
                )
                conn.execute(
                    "UPDATE outreach_leads SET duplicate_of=?,updated_at=? WHERE dot_number=?",
                    (dupe_hit, ts_d, claim["dot_number"]),
                )
                record_event(conn, claim["dot_number"], "duplicate_detected", "email", None, None, f"Duplicate of DOT {dupe_hit} — {dupe_reason}")
                conn.commit()
                item.update({"status": "cancelled", "reason": dupe_reason})
                processed.append(item)
                continue
            if sent_today(conn) >= daily_limit:
                tomorrow = date.today() + timedelta(days=1)
                retry_dt = datetime.combine(tomorrow, datetime.min.time()) + timedelta(seconds=random.randint(300, 3600))
                conn.execute(
                    "UPDATE send_queue SET status='pending',scheduled_at=?,error='daily limit reached',updated_at=? WHERE id=?",
                    (iso_z(retry_dt), now_iso(), claim["id"]),
                )
                conn.commit()
                item.update({"status": "deferred", "reason": "daily limit reached", "scheduled_at": iso_z(retry_dt)})
                processed.append(item)
                continue
            try:
                lead_row = conn.execute("SELECT phy_state FROM fmcsa.leads WHERE dot_number=?", (claim["dot_number"],)).fetchone()
                state = (lead_row["phy_state"] if lead_row else "") or ""
                # per-workspace operational settings: the recipient window is a BUSINESS-hours
                # concept belonging to the sending business — resolve the row's workspace
                # (pinned sender account first, campaign second) and overlay its overrides.
                # No override rows anywhere = byte-identical global behavior (proven in tests).
                row_settings = settings
                try:
                    row_ws = None
                    pin_ws = int(claim["sender_account_id"] or 0) if "sender_account_id" in claim.keys() else 0
                    if pin_ws:
                        aw = conn.execute("SELECT workspace_id FROM sender_accounts WHERE id=?", (pin_ws,)).fetchone()
                        if aw and aw["workspace_id"]:
                            row_ws = int(aw["workspace_id"])
                    if row_ws is None and "campaign_id" in claim.keys() and claim["campaign_id"]:
                        row_ws = _workspace_for_campaign(conn, claim["campaign_id"])
                    if row_ws:
                        ws_overlay = workspace_settings_map(conn, row_ws)
                        if ws_overlay:
                            row_settings = dict(settings)
                            row_settings.update(ws_overlay)
                except Exception:
                    row_settings = settings  # overlay failure must never change behavior — fall back to global
                open_now, next_open = recipient_window(row_settings, state)
                # independent-audit: a CLOSED window must defer regardless of whether a next-open
                # instant was computed. with recipient tz unavailable the fallback returns
                # next_open=None and the old double condition fell through and SENT. compute the
                # next business-window open in America/Chicago as the conservative defer target.
                if not open_now:
                    if next_open is None:
                        try:
                            from zoneinfo import ZoneInfo
                            _ctz = ZoneInfo("America/Chicago")
                            _sh, _sm = (int(x) for x in (row_settings.get("send_window_start") or "08:00").split(":"))
                            from app.clock import now_utc as _nw
                            _now_ct = _nw().replace(tzinfo=timezone.utc).astimezone(_ctz)
                            for _off in range(0, 9):
                                _d = _now_ct.date() + timedelta(days=_off)
                                if (row_settings.get("send_weekdays_only") or "0") == "1" and _d.weekday() >= 5:
                                    continue
                                _cand = datetime(_d.year, _d.month, _d.day, _sh, _sm, tzinfo=_ctz)
                                if _cand > _now_ct:
                                    next_open = _cand
                                    break
                        except Exception:
                            next_open = None
                    if next_open is None:
                        # cannot compute ANY future window — fail closed: defer one hour,
                        # never send outside a window we cannot evaluate.
                        next_open = now_utc().replace(tzinfo=timezone.utc) + timedelta(hours=1)
                    conn.execute(
                        "UPDATE send_queue SET status='pending',scheduled_at=?,error='',updated_at=? WHERE id=?",
                        (iso_z(next_open.astimezone(timezone.utc).replace(tzinfo=None)), now_iso(), claim["id"]),
                    )
                    conn.commit()
                    item.update({"status": "deferred", "reason": "recipient-local window", "scheduled_at": iso_z(next_open.astimezone(timezone.utc).replace(tzinfo=None))})
                    processed.append(item)
                    continue
                require_sender(settings)
                client = mail_client(settings)
                pinned = int(claim["sender_account_id"] or 0) if "sender_account_id" in claim.keys() else 0
                if pinned:
                    # pinned-identity rows (multi-campaign enrollments pin a workspace-owned
                    # allowlisted sender at enqueue time): use exactly that sender or DEFER.
                    # never substitute another account — borrowing a foreign workspace identity
                    # is the cardinal separation violation, and even same-workspace substitution
                    # bypasses the campaign allowlist. capacity exhaustion defers to later.
                    pin_id = pinned
                    account = conn.execute("SELECT * FROM sender_accounts WHERE id=? AND enabled=1", (pin_id,)).fetchone()
                    pin_ok = bool(account) and not account_throttled(conn, pin_id) and account_sent_today(conn, pin_id) < effective_daily_cap(account)
                    if not pin_ok:
                        retry_dt = datetime.utcnow() + timedelta(minutes=random.randint(30, 90))
                        conn.execute(
                            "UPDATE send_queue SET status='pending',scheduled_at=?,error='pinned sender unavailable — deferred, never substituted',updated_at=? WHERE id=?",
                            (iso_z(retry_dt), now_iso(), claim["id"]),
                        )
                        conn.commit()
                        item.update({"status": "deferred", "reason": "pinned sender unavailable — never substituted"})
                        processed.append(item)
                        continue
                else:
                    account = pick_sender_account(conn, settings)
                if not account:
                    raise RuntimeError("No enabled sender account with remaining daily capacity")
                account_dict = dict(account)
                vdomain = claim["recipient"].rsplit("@", 1)[-1] if "@" in (claim["recipient"] or "") else ""
                ok_domain, why = validate_domain_for_sending(conn, vdomain)
                if not ok_domain:
                    ts_v = now_iso()
                    conn.execute("UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE id=?", (f"invalid domain: {why}", ts_v, claim["id"]))
                    conn.execute("UPDATE outreach_leads SET status='do_not_contact',updated_at=? WHERE dot_number=? AND status NOT IN ('do_not_contact','not_interested','closed')", (ts_v, claim["dot_number"]))
                    conn.execute("UPDATE send_queue SET status='cancelled',error='invalid domain pre-check',updated_at=? WHERE dot_number=? AND status='pending'", (ts_v, claim["dot_number"]))
                    conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)", (claim["dot_number"], "email_validation_failed", "email", f"{claim['recipient']} — {why}", ts_v))
                    conn.commit()
                    item.update({"status": "cancelled", "reason": f"invalid domain: {why}"})
                    processed.append(item)
                    continue
                if is_blocked(conn, claim["recipient"]):
                    ts_bl = now_iso()
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='blocklisted',updated_at=? WHERE id=?",
                        (ts_bl, claim["id"]),
                    )
                    conn.commit()
                    item.update({"status": "cancelled", "reason": "blocklisted"})
                    processed.append(item)
                    continue
                if is_filing_agent(conn, claim["recipient"]):
                    n_shared = shared_carrier_count(conn, claim["recipient"] or "")
                    ts_fa = now_iso()
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='filing agent: shared address',updated_at=? WHERE id=?",
                        (ts_fa, claim["id"]),
                    )
                    conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)", (claim["dot_number"], "filing_agent_skip", "email", f"send-time cancel: shared address ({n_shared} carriers)", ts_fa))
                    # retire the lead so it never re-enters the queue — otherwise it churns
                    # through claim/cancel every batch forever
                    conn.execute(
                        "UPDATE outreach_leads SET status='suppressed',next_follow_up=NULL,updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up','positive')",
                        (ts_fa, claim["dot_number"]),
                    )
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='filing agent: shared address',updated_at=? WHERE dot_number=? AND status='pending'",
                        (ts_fa, claim["dot_number"]),
                    )
                    conn.commit()
                    item.update({"status": "cancelled", "reason": "filing agent shared address"})
                    processed.append(item)
                    continue
                try:
                    # unified dispatch decision (spec 01): the same policy evaluation for every
                    # marketing path — global pause, campaign pause, suppression, authority hold,
                    # day policy, weekly contact limit. rechecked immediately before handoff.
                    camp_row = conn.execute("SELECT campaign_id FROM outreach_leads WHERE dot_number=?", (claim["dot_number"],)).fetchone()
                    first_touch = int(claim["step_order"] or 1) <= 1
                    verdict = dispatch_decision(
                        conn,
                        recipient=claim["recipient"] or "",
                        dot_number=claim["dot_number"] or "",
                        is_first_touch=first_touch,
                        campaign_id=(camp_row["campaign_id"] if camp_row else None),
                    )
                    if not verdict["allow"]:
                        ts_ar = now_iso()
                        # hard stops (pause/hold/suppression/campaign) cancel; policy windows defer
                        deferrable = verdict["rule"] in ("day_policy_first_touch", "day_policy_followup", "weekly_limit", "hold_first_touches", "hold_followups", "campaign_paused", "workspace_paused", "workspace_archived", "workspace_draft", "workspace_sending_off")
                        if deferrable:
                            conn.execute("UPDATE send_queue SET status='pending',scheduled_at=substr(clockts('+1 day'),1,11)||'13:00:00Z',error=?,updated_at=? WHERE id=?", (verdict["rule"], ts_ar, claim["id"]))
                            conn.execute("UPDATE outreach_leads SET next_follow_up=substr(clockts('+1 day'),1,10),updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')", (ts_ar, claim["dot_number"]))
                        else:
                            conn.execute("UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE id=?", (verdict["rule"] + ": " + verdict["reason"], ts_ar, claim["id"]))
                            # defer rather than retire: restrictions can lift. without a bump the lead
                            # is due again next batch and churns claim/cancel indefinitely.
                            # dec23 audit 1C: record the deferral explicitly (hold key, original
                            # due date) so a later hold release restores exactly the records this
                            # hold displaced — never unrelated 12-15 day reminders.
                            try:
                                if verdict["rule"] == "authority_hold":
                                    _ah_row = conn.execute("SELECT coalesce(authority_status,'') ast FROM fmcsa.leads WHERE dot_number=?", (claim["dot_number"],)).fetchone()
                                    _ah_key = canonical_authority_status((_ah_row["ast"] if _ah_row is not None else "") or "")
                                    _orig = conn.execute("SELECT next_follow_up FROM outreach_leads WHERE dot_number=?", (claim["dot_number"],)).fetchone()
                                    conn.execute(
                                        "INSERT INTO hold_deferrals(hold_key,dot_number,queue_id,original_next_follow_up,created_at) VALUES(?,?,?,?,?)",
                                        (_ah_key, claim["dot_number"], claim["id"], ((_orig["next_follow_up"] or "") if _orig else ""), ts_ar),
                                    )
                            except Exception as _hd_exc:
                                print(f"HOLD-DEFERRAL RECORD ERROR: {_hd_exc}", flush=True)
                            conn.execute("UPDATE outreach_leads SET next_follow_up=substr(clockts('+14 days'),1,10),updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')", (ts_ar, claim["dot_number"]))
                        conn.commit()
                        item.update({"status": "deferred" if deferrable else "cancelled", "reason": verdict["rule"]})
                        processed.append(item)
                        continue
                except Exception as exc:
                    ts_ae = now_iso()
                    print(f"AUTHORITY CHECK ERROR row {claim['id']}: {exc}", flush=True)
                    conn.execute("UPDATE send_queue SET status='pending',updated_at=? WHERE id=?", (ts_ae, claim["id"]))
                    conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)", (claim["dot_number"], "authority_check_error", "email", f"fail-closed defer: {exc}", ts_ae))
                    conn.commit()
                    item.update({"status": "deferred", "reason": "authority check error"})
                    processed.append(item)
                    continue
                try:
                    excl = {s.strip().upper() for s in get_setting(conn, "excluded_states", "").split(",") if s.strip()}
                    if excl:
                        xs_row = conn.execute("SELECT coalesce(phy_state,'') st FROM fmcsa.leads WHERE dot_number=?", (claim["dot_number"],)).fetchone()
                        if xs_row is not None and (xs_row["st"] or "").strip().upper() in excl:
                            ts_xs = now_iso()
                            conn.execute("UPDATE send_queue SET status='cancelled',error='excluded state',updated_at=? WHERE id=?", (ts_xs, claim["id"]))
                            conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)", (claim["dot_number"], "excluded_state_skip", "email", "send-time cancel: excluded state", ts_xs))
                            conn.execute("UPDATE outreach_leads SET next_follow_up=substr(clockts('+30 days'),1,10),updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')", (ts_xs, claim["dot_number"]))
                            conn.commit()
                            item.update({"status": "cancelled", "reason": "excluded state"})
                            processed.append(item)
                            continue
                except Exception as exc:
                    print(f"EXCLUDED STATE CHECK ERROR row {claim['id']}: {exc}", flush=True)
                    conn.execute("UPDATE send_queue SET status='pending',updated_at=? WHERE id=?", (now_iso(), claim["id"]))
                    conn.commit()
                    item.update({"status": "deferred", "reason": "state check error"})
                    processed.append(item)
                    continue
                try:
                    nore_states = {s.strip().upper() for s in get_setting(conn, "no_re_prefix_states", "WA").split(",") if s.strip()}
                    st_row = conn.execute("SELECT coalesce(phy_state,'') st FROM fmcsa.leads WHERE dot_number=?", (claim["dot_number"],)).fetchone()
                    lead_state = ((st_row["st"] if st_row else "") or "").strip().upper()
                    if nore_states and (claim["subject"] or "").lower().startswith("re:") and lead_state in nore_states:
                        claim["subject"] = (claim["subject"] or "")[3:].strip() or claim["subject"]
                    if lead_state == "WA" and get_setting(conn, "wa_strict_subjects", "1") in ("1", "true", "on"):
                        import re as _re2
                        subj = claim["subject"] or ""
                        deceptive = _re2.search(r"^\s*(re|fwd?)\s*:|following up on our|as (we )?discussed|per our (conversation|call)", subj, _re2.I)
                        if deceptive:
                            ts_wa = now_iso()
                            conn.execute("UPDATE send_queue SET status='cancelled',error='WA deceptive subject blocked',updated_at=? WHERE id=?", (ts_wa, claim["id"]))
                            conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)", (claim["dot_number"], "wa_subject_block", "email", f"blocked deceptive subject: {subj[:80]}", ts_wa))
                            conn.commit()
                            item.update({"status": "cancelled", "reason": "WA deceptive subject"})
                            processed.append(item)
                            continue
                except Exception:
                    pass
                if not recipient_valid(claim["recipient"]):
                    ts_inv = now_iso()
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='invalid recipient domain',updated_at=? WHERE id=?",
                        (ts_inv, claim["id"]),
                    )
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='invalid recipient domain',updated_at=? WHERE lower(recipient)=lower(?) AND status='pending'",
                        (ts_inv, claim["recipient"]),
                    )
                    suppress_email(conn, claim["recipient"], "invalid recipient domain")
                    conn.commit()
                    item.update({"status": "cancelled", "reason": "invalid recipient domain"})
                    processed.append(item)
                    continue
                tracking_token = secrets.token_urlsafe(18)
                base_url = public_base_url(settings)
                pixel_url = tracking_pixel_url_from_base(base_url, tracking_token) if base_url else ""
                unsub_url = unsubscribe_url(base_url, tracking_token) if base_url else ""
                click_base = f"{base_url}/api/click/{tracking_token}" if base_url else ""
                final_subject = claim["subject"]
                final_body = claim["body"]
                if (settings.get("spintax_enabled") or "0") == "1":
                    final_subject = spintax(final_subject)
                    final_body = spintax(final_body)
                import hashlib as _hl
                body_hash = _hl.md5((final_body or '').encode()).hexdigest()[:8]
                acct_email = (account_dict or {}).get("sender_email") or settings.get("sender_email") or ""
                hdrs, rfc_id = thread_headers_for(conn, claim["dot_number"], claim["sequence_id"], int(claim["step_order"] or 0), acct_email)
                if unsub_url and "{{unsubscribe_url}}" in final_body:
                    final_body = final_body.replace("{{unsubscribe_url}}", unsub_url)
                final_subject = (final_subject or "").replace("\r", " ").replace("\n", " ").strip()
                final_body = apply_compliance_footer(final_body, settings, unsub_url, workspace_postal_for_account(conn, account_dict), workspace_signature_for_account(conn, account_dict))
                # M2.7: deterministic preflight on the final rendered message — blocking
                # findings cancel with a reviewable error instead of shipping broken/compliance-
                # violating content. never invents data; findings are string-evidence only.
                try:
                    _pf = message_preflight(final_subject, final_body, settings, is_followup=int(claim["step_order"] or 1) > 1)
                    _pf_blocks = [f for f in _pf if f["severity"] == "block"]
                    if _pf_blocks:
                        ts_pf = now_iso()
                        conn.execute(
                            "UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE id=?",
                            ("preflight: " + "; ".join(f["detail"] for f in _pf_blocks)[:240], ts_pf, claim["id"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            (claim["dot_number"] or "", "preflight_blocked", "email",
                             "; ".join(f["check"] for f in _pf_blocks)[:200], ts_pf),
                        )
                        conn.commit()
                        item.update({"status": "cancelled", "reason": "preflight: " + _pf_blocks[0]["check"]})
                        processed.append(item)
                        continue
                except Exception as _pf_exc:
                    print(f"PREFLIGHT ERROR row {claim['id']}: {_pf_exc}", flush=True)
                try:
                    # independent-audit P0 guard: never open a second submission when attempt
                    # history already evidences one — however this row returned to pending.
                    if submission_already_evidenced(conn, claim["id"]):
                        conn.execute(
                            "UPDATE send_queue SET status='uncertain',error=?,updated_at=? WHERE id=?",
                            ("[uncertain_handoff] prior submission evidence exists — duplicate handoff refused, reconcile via /api/reconciliation", now_iso(), claim["id"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            (claim["dot_number"] or "", "uncertain_handoff", "email", "duplicate submission refused at pre-handoff evidence check", now_iso()),
                        )
                        conn.commit()
                        item.update({"status": "uncertain", "note": "prior submission evidence — handoff refused"})
                        processed.append(item)
                        continue
                    # spec 02.2: persist a durable attempt + correlation id BEFORE network submission
                    # and commit it — a crash mid-handoff leaves evidence the recovery policy reads;
                    # the commit also avoids holding the SQLite write transaction during network I/O.
                    _ensure_logical_id_columns(conn)
                    # dec23 audit 1B: the row's durable stored identity wins — a broadcast/retried
                    # row keeps the identity it was enqueued with, so attempt evidence, quarantine
                    # and rebroadcast dedupe all bind to the SAME logical message. only sequence
                    # rows without a stored identity rebuild the step identity.
                    _lid = ""
                    try:
                        _lid = (claim["logical_id"] or "").strip()
                    except Exception:
                        _lid = ""
                    if not _lid and claim["sequence_id"]:
                        _lid = logical_step_id(claim["dot_number"], claim["sequence_id"], claim["step_order"])
                    if _lid:
                        # release audit 1: the logical identity guard applies inside the worker too —
                        # a manual submission of the same step leaves evidence the worker must respect
                        _lev = conn.execute(
                            "SELECT 1 FROM send_attempts WHERE logical_id=? AND (outcome='accepted' OR finished_at IS NULL) LIMIT 1",
                            (_lid,),
                        ).fetchone()
                        if _lev:
                            conn.execute(
                                "UPDATE send_queue SET status='uncertain',error=?,updated_at=? WHERE id=?",
                                ("[uncertain_handoff] logical-identity evidence exists — duplicate handoff refused, reconcile via /api/reconciliation", now_iso(), claim["id"]),
                            )
                            conn.commit()
                            item.update({"status": "uncertain", "note": "logical-identity evidence — handoff refused"})
                            processed.append(item)
                            continue
                    # P02 item 4: the worker no longer bypasses the shared primitive — the SAME
                    # authorization, atomic capacity reservation, sender attribution and provider
                    # submission mechanism as every other path. sender_account_id is mandatory:
                    # the reservation inside execute_authorized_submission refuses accountless
                    # handoffs before any provider call.
                    try:
                        message_id = execute_authorized_submission(
                            conn, settings, client, recipient=claim["recipient"], subject=final_subject, body=final_body,
                            dot_number=claim["dot_number"] or "", is_first_touch=int(claim["step_order"] or 0) <= 1,
                            queue_id=claim["id"], account_dict=account_dict, tracking_token=tracking_token,
                            pixel_url=pixel_url, unsub_url=unsub_url, click_base=click_base,
                            extra_headers=hdrs, logical_id=_lid,
                            campaign_id=int(claim["campaign_id"]) if "campaign_id" in claim.keys() and claim["campaign_id"] else None)
                    except DuplicateSubmissionRefused:
                        conn.execute(
                            "UPDATE send_queue SET status='uncertain',error=?,updated_at=? WHERE id=?",
                            ("[uncertain_handoff] duplicate submission evidence — atomic refusal, reconcile via /api/reconciliation", now_iso(), claim["id"]),
                        )
                        conn.commit()
                        item.update({"status": "uncertain", "note": "atomic identity refusal"})
                        processed.append(item)
                        continue
                    except DispatchRefused as refused:
                        # gate refusal before any handoff: defer, never error — the specific reason
                        # (sender capacity, global capacity, hold, suppression) is operator-visible.
                        conn.execute(
                            "UPDATE send_queue SET status='pending',error=?,updated_at=? WHERE id=?",
                            (str(refused)[:240], now_iso(), claim["id"]),
                        )
                        conn.commit()
                        item.update({"status": "deferred", "reason": str(refused)[:160]})
                        processed.append(item)
                        continue
                    # acceptance evidence is now durable independently of everything below —
                    # a lock in record_accepted_send can never erase proof the provider said yes.
                except SuppressedRecipient as supp:
                    # independent-audit: distinguish SYSTEM-level health holds (complaint-rate
                    # ceiling) from recipient-specific suppression. a health hold is a pause,
                    # not a verdict on the recipient: the row HOLDS (pending, retried when the
                    # ceiling clears), the lead is NOT withdrawn, and no open send-attempt
                    # leaks unfinished.
                    _sys_hold = "complaint rate at/above" in str(supp) or "auto-paused" in str(supp)
                    if _sys_hold:
                        ts_h = now_iso()
                        conn.execute(
                            "UPDATE send_attempts SET finished_at=?,outcome='not_submitted' WHERE queue_id=? AND finished_at IS NULL",
                            (ts_h, claim["id"]),
                        )
                        conn.execute(
                            "UPDATE send_queue SET status='pending',scheduled_at=substr(clockts('+3 hours'),1,19)||'Z',error=?,updated_at=? WHERE id=?",
                            ("system health hold: " + str(supp)[:200], ts_h, claim["id"]),
                        )
                        conn.commit()
                        item.update({"status": "deferred", "note": "system health hold — row held, never a contact withdrawal"})
                        processed.append(item)
                        continue
                    conn.execute(
                        "UPDATE send_attempts SET finished_at=?,outcome='not_submitted' WHERE queue_id=? AND finished_at IS NULL",
                        (now_iso(), claim["id"]),
                    )
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE id=?",
                        ("suppressed at send time: " + str(supp), now_iso(), claim["id"]),
                    )
                    # a suppressed recipient can NEVER be emailed — retire the lead from the
                    # funnel so it stops re-enrolling and crowding live leads out of every batch.
                    conn.execute(
                        "UPDATE outreach_leads SET status='suppressed',next_follow_up=NULL,updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up','positive')",
                        (now_iso(), claim["dot_number"]),
                    )
                    conn.execute(
                        "UPDATE send_queue SET status='cancelled',error='lead retired (suppressed)',updated_at=? WHERE dot_number=? AND status='pending' AND id!=?",
                        (now_iso(), claim["dot_number"], claim["id"]),
                    )
                    conn.commit()
                    item.update({"status": "suppressed", "note": str(supp)[:120]})
                    processed.append(item)
                    continue
                ts = now_iso()
                dot = claim["dot_number"]
                existing = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                if existing:
                    conn.execute("UPDATE outreach_leads SET status='contacted',last_contacted_at=?,updated_at=? WHERE dot_number=?", (ts, ts, dot))
                else:
                    conn.execute(
                        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,last_contacted_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (dot, "contacted", "direct-send", "", ts, ts, ts),
                    )
                cursor = record_accepted_send(
                    conn, dot_number=dot, template_id=claim["template_id"], sequence_id=claim["sequence_id"],
                    step_order=claim["step_order"], recipient=claim["recipient"], subject=final_subject,
                    body=final_body, provider_message_id=message_id, tracking_token=tracking_token,
                    sender_account_id=account_dict["id"], rfc_message_id=rfc_id, body_hash=body_hash, created_at=ts,
                    campaign_id=int(claim["campaign_id"]) if "campaign_id" in claim.keys() and claim["campaign_id"] else None,
                )
                conn.execute(
                    "UPDATE send_queue SET status='sent',sent_message_id=?,error='',updated_at=? WHERE id=?",
                    (cursor.lastrowid, ts, claim["id"]),
                )
                if claim["sequence_id"] and int(claim["step_order"] or 0) >= 1:
                    seq_id = int(claim["sequence_id"])
                    step_order = int(claim["step_order"])
                    cur_step_row = conn.execute("SELECT delay_days FROM sequence_steps WHERE sequence_id=? AND step_order=?", (seq_id, step_order)).fetchone()
                    following = next_step(conn, seq_id, step_order)
                    if following:
                        delay_delta = max(0, int(following["delay_days"] or 0) - int(cur_step_row["delay_days"] if cur_step_row else 0))
                        conn.execute(
                            "UPDATE outreach_leads SET status='follow_up',current_step=?,next_follow_up=?,last_contacted_at=?,updated_at=? WHERE dot_number=?",
                            (step_order, (date.today() + timedelta(days=delay_delta)).isoformat(), ts, ts, dot),
                        )
                    else:
                        conn.execute(
                            "UPDATE outreach_leads SET status='nurture',current_step=?,next_follow_up=NULL,last_contacted_at=?,updated_at=? WHERE dot_number=?",
                            (step_order, ts, ts, dot),
                        )
                record_event(conn, dot, "direct_email_sent", "email", claim["template_id"], claim["sequence_id"], f"queued message {message_id}")
                conn.commit()
                item.update({"status": "sent", "message_id": message_id})
            except Exception as exc:
                error = clean_aws_error(exc)
                try:
                    if account and THROTTLE_ERROR_RE.search(error or ""):
                        record_throttle(conn, int(account["id"]), error)
                except Exception:
                    pass
                attempts = int(claim["attempts"] or 1)
                err_class, retryable_class, backoff_min = classify_send_error(error)
                ts = now_iso()  # quarantine paths below use ts — must exist before any of them
                # release audit 1: three-way classification, ordering safety-critical.
                # (a) HandoffCompletedError — acceptance OBSERVED, persistence after it failed:
                #     the attempt stays open as durable uncertain evidence, never closed, never retried.
                # (b) error text classifies as uncertain-handoff (timeout/reset after bytes may have
                #     reached the provider): the open attempt stays open — it IS the evidence.
                # (c) PROVEN-SAFE failures (rejected before acceptance — 421/refused/permanent):
                #     the current attempt closes with its outcome and normal retry rules apply.
                # evidence evaluation excludes the CURRENT open attempt: an unfinished attempt opened
                # for the very submission that just failed is not independent evidence of a prior handoff.
                _post_handoff = isinstance(exc, HandoffCompletedError)
                _cur_att_row = conn.execute(
                    "SELECT max(id) mid FROM send_attempts WHERE queue_id=? AND finished_at IS NULL",
                    (claim["id"],),
                ).fetchone()
                _cur_att = int(_cur_att_row["mid"] or 0) if _cur_att_row else 0
                try:
                    _other_ev = conn.execute(
                        "SELECT 1 FROM send_attempts WHERE queue_id=? AND id!=? AND (outcome='accepted' OR finished_at IS NULL) LIMIT 1",
                        (claim["id"], _cur_att),
                    ).fetchone()
                except Exception:
                    _other_ev = True  # unreadable ledger fails closed
                _uncertain_text = err_class == "uncertain_handoff"
                _evidenced = _post_handoff or bool(_other_ev) or _uncertain_text
                if not _evidenced:
                    try:
                        conn.execute(
                            "UPDATE send_attempts SET finished_at=?,outcome=?,error=? WHERE id=? AND finished_at IS NULL",
                            (now_iso(), "pre_submission_error", error[:400], _cur_att),
                        )
                    except Exception:
                        pass
                # independent-audit P0: if the attempt ledger shows acceptance evidence for this
                # row (the handoff succeeded but downstream persistence failed — lock, crash),
                # every retry decision is void. quarantine; reconciliation owns the truth.
                if _evidenced:
                    try:
                        conn.execute(
                            "UPDATE send_queue SET status='uncertain',error=?,updated_at=? WHERE id=?",
                            ("[uncertain_handoff] acceptance evidence exists but local persistence incomplete: " + error[:600], ts, claim["id"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            (claim["dot_number"] or "", "uncertain_handoff", "email", "accepted-attempt evidence with incomplete local persistence — quarantined, never resent", ts),
                        )
                        conn.commit()
                    except Exception:
                        pass
                    item.update({"status": "uncertain", "note": "acceptance evidence — quarantined"})
                    processed.append(item)
                    continue
                # throttled sends get more attempts (they're not recipient failures);
                # permanent/auth failures never retry regardless of count
                max_attempts = 5 if err_class in ("provider_throttle", "capacity") else 3
                retry = retryable_class and attempts < max_attempts
                if "remaining daily capacity" in error:
                    retry_dt = datetime.utcnow().replace(microsecond=0) + timedelta(minutes=random.randint(40, 60))
                    conn.execute(
                        "UPDATE send_queue SET status='pending',scheduled_at=?,attempts=0,error='sender accounts at capacity',updated_at=? WHERE id=?",
                        (iso_z(retry_dt), ts, claim["id"]),
                    )
                    # release audit 4: the batch-wide 25-item rescheduling fallback is removed —
                    # only the item that actually hit capacity defers, and the batch breaks.
                    # other due work stays due with its original schedule intact; mass silent
                    # rescheduling no longer muddles the unused-capacity evidence.
                    conn.commit()
                    item.update({"status": "deferred", "reason": "sender accounts at capacity", "scheduled_at": iso_z(retry_dt)})
                    processed.append(item)
                    break
                _log.error("send failed qid=%s rcpt=%s retry=%s: %s", claim["id"] if claim is not None else "?", claim["recipient"] if claim is not None else "?", retry, error[:300])
                if err_class == "uncertain_handoff":
                    # spec 02.3: the provider may have accepted before the response died — automatic
                    # resubmission would duplicate the carrier's email. quarantine for reconciliation;
                    # only operator review or a matched provider event resolves these.
                    conn.execute(
                        "UPDATE send_queue SET status='uncertain',error=?,updated_at=? WHERE id=?",
                        ("[uncertain_handoff] " + error[:900], ts, claim["id"]),
                    )
                    conn.execute(
                        "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                        (claim["dot_number"], "uncertain_handoff", "email", "timeout/reset after possible provider acceptance — quarantined for reconciliation, never auto-retried", ts),
                    )
                    conn.commit()
                    item.update({"status": "uncertain", "reason": "uncertain handoff — quarantined for reconciliation"})
                    processed.append(item)
                    continue
                if retry:
                    # bounded exponential backoff: base by error class, doubling per attempt, capped 4h
                    backoff = min(240, backoff_min * (2 ** max(0, attempts - 1)))
                    retry_dt = datetime.utcnow().replace(microsecond=0) + timedelta(minutes=backoff + random.randint(0, 10))
                    conn.execute(
                        "UPDATE send_queue SET status='pending',scheduled_at=?,error=?,updated_at=? WHERE id=?",
                        (iso_z(retry_dt), ("[%s] " % err_class) + error[:950], ts, claim["id"]),
                    )
                    item.update({"status": "retry_scheduled", "error": error, "error_class": err_class, "scheduled_at": iso_z(retry_dt)})
                else:
                    conn.execute(
                        "UPDATE send_queue SET status='failed',error=?,updated_at=? WHERE id=?",
                        (error[:1000], ts, claim["id"]),
                    )
                    conn.execute(
                        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (claim["dot_number"], claim["template_id"], claim["sequence_id"], claim["step_order"], claim["recipient"], claim["subject"], claim["body"], "", "failed", error, ts),
                    )
                    if err_class == "permanent_recipient":
                        try:
                            suppress_email(conn, claim["recipient"], "permanent SMTP failure: invalid recipient")
                        except Exception:
                            pass
                    if err_class == "auth_config":
                        try:
                            from app import alerts as _al
                            _al.fire_alert(conn, ses_settings(conn), "auth_failure", "sender", "Sender authentication failure — check credentials: " + error[:150])
                        except Exception:
                            pass
                    item.update({"status": "failed", "error": error, "error_class": err_class})
                record_event(conn, claim["dot_number"], "direct_email_retry" if retry else "direct_email_failed", "email", claim["template_id"], claim["sequence_id"], error)
                conn.commit()
            processed.append(item)
        return {"processed": len(processed), "items": processed}
    finally:
        conn.close()


def ab_comparison(conn: sqlite3.Connection, id_a: int, id_b: int) -> dict:
    """P24 visibility: head-to-head variant comparison using the bandit's own reward
    definition — first-touch credited for ANY downstream reply. probability estimated
    by Monte Carlo on the posterior; honest about small samples."""
    def params(tid: int) -> tuple[int, int]:
        try:
            r = conn.execute(
                """SELECT count(*) s,
                     sum(case when EXISTS (SELECT 1 FROM sent_messages r2 WHERE r2.dot_number=sm.dot_number AND r2.replied_at IS NOT NULL) then 1 else 0 end) rp
                   FROM sent_messages sm WHERE sm.template_id=? AND sm.status='sent' AND sm.step_order<=1""",
                (tid,),
            ).fetchone()
            return int(r["s"] or 0), int(r["rp"] or 0)
        except Exception:
            return 0, 0
    sa, ra = params(id_a)
    sb, rb = params(id_b)
    out = {
        "a": {"template_id": id_a, "sent": sa, "replies": ra, "rate": round(100.0 * ra / sa, 2) if sa else 0.0},
        "b": {"template_id": id_b, "sent": sb, "replies": rb, "rate": round(100.0 * rb / sb, 2) if sb else 0.0},
        "prob_b_beats_a": None, "verdict": "insufficient_data",
    }
    if sa >= 10 and sb >= 10:
        wins = 0
        trials = 4000
        for _ in range(trials):
            if random.betavariate(rb + 1.0, max(1.0, sb - rb + 1.0)) > random.betavariate(ra + 1.0, max(1.0, sa - ra + 1.0)):
                wins += 1
        p = wins / trials
        out["prob_b_beats_a"] = round(p, 3)
        if p >= 0.95:
            out["verdict"] = "b_wins"
        elif p <= 0.05:
            out["verdict"] = "a_wins"
        else:
            out["verdict"] = "inconclusive"
    return out


def bandit_pick_variant(conn: sqlite3.Connection, id_a: int, id_b: int) -> int:
    """Thompson sampling over reply outcomes: sample each variant's posterior reply-rate
    distribution and pick the winner — automatically favors proven templates while still
    exploring uncertain ones. Prior Beta(1,1) = uniform; evidence accrues per send."""
    def params(tid: int) -> tuple[float, float]:
        # reward must credit the first-touch variant for ANY downstream reply — replies are
        # stamped on the latest sent message (usually the bump), so naive per-template reply
        # counts starve first touches of their own reward and the bandit never converges.
        try:
            r = conn.execute(
                """SELECT count(*) s,
                     sum(case when EXISTS (SELECT 1 FROM sent_messages r2 WHERE r2.dot_number=sm.dot_number AND r2.replied_at IS NOT NULL) then 1 else 0 end) rp
                   FROM sent_messages sm WHERE sm.template_id=? AND sm.status='sent' AND sm.step_order<=1""",
                (tid,),
            ).fetchone()
            sent = int(r["s"] or 0)
            rep = int(r["rp"] or 0)
        except Exception:
            sent, rep = 0, 0
        return rep + 1.0, max(1.0, sent - rep + 1.0)
    best_id, best_sample = id_a, -1.0
    for tid in (id_a, id_b):
        a, b = params(tid)
        s = random.betavariate(a, b)
        if s > best_sample:
            best_sample, best_id = s, tid
    return best_id


def enqueue_due_funnel_steps(batch: int = 3) -> int:
    if not os.path.exists(_fmcsa_path_str()):
        return 0
    conn = connect()
    added = 0
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        pol = sending_policy(conn)
        # configurable policy (spec phase 6): when follow-ups are disabled today, only
        # first-touch-stage leads are eligible — otherwise ancient-due followups crowd the
        # batch window and starve the first-touch flow.
        fup_sql = "AND ol.current_step = 0" if not pol["followup"] else ""
        due = rows(
            conn,
            """
            SELECT ol.dot_number,ol.sequence_id,ol.current_step,
                   l.legal_name,l.company_officer,l.email_address,l.phy_state,l.power_units,l.docket_number
            FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            WHERE ol.sequence_id IS NOT NULL
              AND ol.status IN ('queued','follow_up','positive')
              """ + fup_sql + """
              AND coalesce(ol.next_follow_up, substr(clockts(),1,10)) <= substr(clockts(),1,10)
            ORDER BY (ol.status='positive') DESC,
              (SELECT count(*) FROM sent_messages smx WHERE smx.dot_number=ol.dot_number AND smx.opened_at IS NOT NULL AND coalesce(smx.bot_open,0)=0) > 0 DESC,
              coalesce(ol.next_follow_up, substr(clockts(),1,10)) ASC
            LIMIT ?
            """,
            (batch * 4,),
        )
        for lead in due:
            if added >= batch:
                break
            # release audit 3: one eligibility policy at scheduling too — permission lost
            # before scheduling means no queue row is ever created. research records stay
            # visible in the pipeline; they simply never consume scheduling capacity.
            try:
                ok_sched, why_sched = recipient_eligible(conn, (lead.get("email_address") or "").strip().lower(), "email")
                if not ok_sched:
                    continue
            except Exception:
                continue  # unreadable eligibility fails closed at scheduling as well
            step = next_step(conn, int(lead["sequence_id"]), int(lead["current_step"] or 0))
            if not step:
                # sequence finished — park durably in nurture instead of leaving the lead at the
                # head of the due queue forever (queue starvation: finished leads were re-fetched
                # every run, crowding valid leads out of the batch window).
                if int(lead["current_step"] or 0) == 0:
                    # spec 05: step-zero rows with a missing/invalid sequence can never advance —
                    # without durable parking they block the ENTIRE batch window indefinitely
                    # (24 invalid older rows starved every valid lead behind them). park with a
                    # reviewable reason instead of churning forever.
                    try:
                        ts_park0 = now_iso()
                        conn.execute(
                            "UPDATE outreach_leads SET status='nurture', next_follow_up=?, updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')",
                            (iso_z(datetime.utcnow() + timedelta(days=45)), ts_park0, lead["dot_number"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?)",
                            (lead["dot_number"], "invalid_sequence_parked", "email", int(lead["sequence_id"] or 0),
                             f"step-zero lead references sequence {lead['sequence_id']} with no usable first step — parked for manual review", ts_park0),
                        )
                        conn.commit()
                    except Exception:
                        pass
                elif int(lead["current_step"] or 0) >= 1:
                    try:
                        ts_park = now_iso()
                        conn.execute(
                            "UPDATE outreach_leads SET status='nurture', next_follow_up=?, updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')",
                            (iso_z(datetime.utcnow() + timedelta(days=45)), ts_park, lead["dot_number"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            (lead["dot_number"], "sequence_completed", "email", "no further steps — parked to nurture for re-engagement", ts_park),
                        )
                        conn.commit()
                    except Exception:
                        pass
                continue
            if step["channel"] != "email":
                continue
            # configurable policy (spec phase 6): when follow-ups are disabled today they must
            # not leak into the queue; first touches flow according to their own policy flag.
            if int(step["step_order"] or 0) >= 2 and not pol["followup"]:
                continue
            if int(step["step_order"] or 0) <= 1 and not pol["first_touch"]:
                continue
            variant_id = step["template_id"]
            b_id = step["template_b_id"] if "template_b_id" in step.keys() else None
            engaged_id = step["template_engaged_id"] if "template_engaged_id" in step.keys() else None
            if engaged_id and int(step["step_order"] or 0) >= 2:
                opened = conn.execute(
                    "SELECT 1 FROM sent_messages WHERE dot_number=? AND opened_at IS NOT NULL AND coalesce(bot_open,0)=0 LIMIT 1",
                    (lead["dot_number"],),
                ).fetchone()
                if opened:
                    variant_id = engaged_id
                elif b_id:
                    variant_id = bandit_pick_variant(conn, int(variant_id), int(b_id))
            elif b_id:
                variant_id = bandit_pick_variant(conn, int(variant_id), int(b_id))
            template = conn.execute("SELECT * FROM templates WHERE id=? AND active=1", (variant_id,)).fetchone()
            email = (lead.get("email_address") or "").strip()
            if not template or not email or "@" not in email:
                continue
            if is_blocked(conn, email):
                continue
            if int(step["step_order"]) == 1:
                already = conn.execute(
                    "SELECT id, dot_number FROM sent_messages WHERE lower(recipient)=lower(?) AND step_order IN (0,1) AND status='sent' AND coalesce(sequence_id,2)=? ORDER BY id DESC LIMIT 1",
                    (email, int(lead["sequence_id"])),
                ).fetchone()
                if already:
                    if str(already["dot_number"] or "") == str(lead["dot_number"] or ""):
                        # step 1 genuinely went out for THIS lead but advancement never happened —
                        # advance now instead of churning the batch window forever (root cause of
                        # the Dec 23 funnel constipation: 270+ due leads stuck at step 0).
                        nxt = next_step(conn, int(lead["sequence_id"]), 1)
                        delay = max(0, int(nxt["delay_days"] or 0)) if nxt else 45
                        ts_adv = now_iso()
                        conn.execute(
                            "UPDATE outreach_leads SET current_step=1, next_follow_up=?, updated_at=? WHERE dot_number=? AND current_step=0",
                            ((datetime.utcnow() + timedelta(days=delay)).date().isoformat() if nxt else (datetime.utcnow() + timedelta(days=45)).date().isoformat(), ts_adv, lead["dot_number"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            (lead["dot_number"], "step_advance_repair", "email", "step 1 already sent — advancement repaired at scheduling", ts_adv),
                        )
                        conn.commit()
                    else:
                        # the email already received step 1 under a DIFFERENT carrier — shared or
                        # stale mailbox (filing agents). park durably instead of spamming the rest
                        # of the sequence into a mailbox that already knows the pitch.
                        ts_dup = now_iso()
                        conn.execute(
                            "UPDATE outreach_leads SET status='nurture', next_follow_up=?, updated_at=? WHERE dot_number=? AND status IN ('queued','follow_up')",
                            ((datetime.utcnow() + timedelta(days=45)).date().isoformat(), ts_dup, lead["dot_number"]),
                        )
                        conn.execute(
                            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                            (lead["dot_number"], "shared_mailbox_parked", "email", "email already received step 1 under another carrier — parked", ts_dup),
                        )
                        conn.commit()
                    continue
            dupe = conn.execute(
                "SELECT id, status FROM send_queue WHERE dot_number=? AND sequence_id=? AND step_order=? AND status IN ('pending','processing','sent') ORDER BY id DESC LIMIT 1",
                (lead["dot_number"], lead["sequence_id"], int(step["step_order"])),
            ).fetchone()
            if dupe:
                if dupe["status"] == "sent":
                    # the step's row already completed but the lead never advanced — same repair.
                    nxt2 = next_step(conn, int(lead["sequence_id"]), int(step["step_order"]))
                    delay2 = max(0, int(nxt2["delay_days"] or 0)) if nxt2 else 45
                    ts_adv2 = now_iso()
                    conn.execute(
                        "UPDATE outreach_leads SET current_step=?, next_follow_up=?, updated_at=? WHERE dot_number=? AND current_step < ?",
                        (int(step["step_order"]), (datetime.utcnow() + timedelta(days=delay2)).date().isoformat(), ts_adv2, lead["dot_number"], int(step["step_order"])),
                    )
                    conn.execute(
                        "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                        (lead["dot_number"], "step_advance_repair", "email", f"step {step['step_order']} already sent — advancement repaired at scheduling", ts_adv2),
                    )
                    conn.commit()
                continue
            # frequency limit (spec scenario 47): max emails per lead per rolling 7 days.
            # default uncapped (funnel cadence already spaces steps) — operator sets max_weekly_per_lead.
            try:
                max_weekly = int(get_setting(conn, "max_weekly_per_lead") or 0)
            except Exception:
                max_weekly = 0
            if max_weekly > 0:
                try:
                    week_n = conn.execute(
                        "SELECT count(*) FROM sent_messages WHERE dot_number=? AND status='sent' AND created_at >= ?",
                        (lead["dot_number"], iso_z(datetime.utcnow() - timedelta(days=7))),
                    ).fetchone()[0] or 0
                    if int(week_n) >= max_weekly:
                        continue
                except Exception:
                    pass
            prev_subj = prior_step1_subject(conn, lead["dot_number"], lead["sequence_id"])
            extra = {"sender_name": settings.get("sender_name"), "sender_postal_address": settings.get("postal_address")}
            try:
                _fl = conn.execute("SELECT ai_first_line FROM outreach_leads WHERE dot_number=?", (lead["dot_number"],)).fetchone()
                if _fl and _fl["ai_first_line"]:
                    extra["ai_first_line"] = _fl["ai_first_line"] + chr(10) + chr(10)
                else:
                    _comp = (lead.get("legal_name") or "your company") if isinstance(lead, dict) else (lead["legal_name"] or "your company")
                    _st = (lead.get("phy_state") or "") if isinstance(lead, dict) else (lead["phy_state"] or "")
                    _comp = _sentence_case_company(_comp)
                    _ast = ""
                    try:
                        _arow = conn.execute("SELECT coalesce(authority_status,'') ast FROM fmcsa.leads WHERE dot_number=?", ((lead.get("dot_number") if isinstance(lead, dict) else lead["dot_number"]),)).fetchone()
                        _ast = (_arow["ast"] if _arow else "") or ""
                    except Exception:
                        _ast = ""
                    extra["ai_first_line"] = status_aware_first_line(_comp, _st, _ast)
            except Exception:
                pass
            if prev_subj:
                extra["previous_subject"] = prev_subj
            subject = render_text(template["subject"], lead, extra)
            body = render_text(template["body"], lead, extra)
            ts = now_iso()
            scheduled = iso_z(datetime.utcnow().replace(microsecond=0) + timedelta(seconds=random.randint(30, 120) + added * random.randint(15, 40)))
            # engagement-timing: for follow-ups to leads with 2+ human opens, deliver at the hour
            # this carrier habitually reads email — lands on top of the inbox instead of buried.
            if int(step["step_order"]) >= 2:
                try:
                    open_hours = [
                        int(r["h"]) for r in conn.execute(
                            "SELECT cast(strftime('%H', opened_at) AS INTEGER) h FROM sent_messages WHERE dot_number=? AND opened_at IS NOT NULL AND coalesce(bot_open,0)=0",
                            (lead["dot_number"],),
                        ).fetchall()
                    ]
                    if len(open_hours) >= 2:
                        modal_hour = max(set(open_hours), key=open_hours.count)
                        now_utc = datetime.utcnow()
                        target = now_utc.replace(hour=modal_hour, minute=random.randint(2, 55), second=random.randint(0, 59), microsecond=0)
                        if target <= now_utc + timedelta(minutes=2):
                            target += timedelta(days=1)
                        scheduled = iso_z(target)
                except Exception:
                    pass
            # release audit 1: atomic ownership of the logical step identity. the insert itself
            # carries the dedupe — a queue row or attempt ledger evidence (accepted OR unfinished,
            # including quarantined uncertain work) for the same logical step forbids a second row,
            # across scheduler cycles, worker restarts and lease expiry. queue rows being cancelled
            # or sent do not block: a legitimately new later step has a different identity.
            _ensure_logical_id_columns(conn)
            lid = logical_step_id(lead["dot_number"], lead["sequence_id"], int(step["step_order"]))
            cur_ins = conn.execute(
                """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,campaign_id)
                   SELECT ?,?,?,?,?,?,?,'pending',?,0,'',?,?,?,?
                   WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
                     AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
                (lead["dot_number"], variant_id, lead["sequence_id"], int(step["step_order"]), email, subject, body, scheduled, ts, ts, lid,
                 campaign_id_for_sequence(conn, lead["sequence_id"]),
                 lid, lid),
            )
            if cur_ins.rowcount < 1:
                continue
            added += 1
        if added:
            conn.commit()
        return added
    finally:
        conn.close()


def enqueue_due_enrollment_steps(batch: int = 25) -> dict:
    """New-style multi-campaign enrollment dispatch driver — the missing link between the
    decision layer (prepare_campaign_submission, workspaces.py) and the shared send queue.

    Ownership rule (load-bearing for production): legacy funnel contacts — any dot_number
    with an outreach_leads row — are owned by the legacy driver and are SKIPPED here, even
    when an enrollment row also exists (5,285 active legacy-migration enrollments on the
    production recruiting campaign would otherwise double-drive the funnel). The new driver
    owns only contacts the legacy engine never touched — the cybersecurity fill audience.

    Every candidate passes prepare_campaign_submission BEFORE any queue row exists: lifecycle,
    sending_enabled, workspace readiness, purpose/channel authorization, cross-workspace
    suppression, shared frequency guard, sender ownership + allowlist. The queue row pins the
    exact sender the decision layer chose; dispatch uses it or defers, never substitutes.
    Enrollment advancement mirrors the legacy contract: step advances at enqueue time and
    next_follow_up carries the following step's delay."""
    if not os.path.exists(_fmcsa_path_str()):
        return {"enqueued": 0, "deferred": 0, "closed": 0, "skipped_legacy": 0, "blocked": 0}
    from app.workspaces import prepare_campaign_submission  # deferred: workspace_api imports ses
    conn = connect()
    out = {"enqueued": 0, "deferred": 0, "closed": 0, "skipped_legacy": 0, "blocked": 0, "no_sequence": 0}
    try:
        ensure_fmcsa_attached(conn)
        _ensure_logical_id_columns(conn)
        settings = ses_settings(conn)
        due = rows(
            conn,
            """
            SELECT e.id eid, e.campaign_id, e.workspace_id, e.dot_number, e.contact_email,
                   e.step, e.sequence_id
            FROM enrollments e
            JOIN campaign_workspace_link l ON l.campaign_id = e.campaign_id
            WHERE e.status='active'
              AND l.lifecycle='active'
              AND coalesce(l.sending_enabled,0)=1
              AND e.sequence_id IS NOT NULL
              AND coalesce(e.contact_email,'') != ''
              AND coalesce(e.next_follow_up, substr(clockts(),1,10)) <= substr(clockts(),1,10)
            ORDER BY coalesce(e.next_follow_up,'') ASC, e.id ASC
            LIMIT ?
            """,
            (batch * 4,),
        )
        for enr in due:
            if out["enqueued"] >= batch:
                break
            eid = int(enr["eid"])
            dot = enr["dot_number"]
            # ownership: legacy funnel contacts belong to the legacy driver — no overlap, ever.
            legacy_row = conn.execute("SELECT 1 FROM outreach_leads WHERE dot_number=? LIMIT 1", (dot,)).fetchone()
            if legacy_row:
                out["skipped_legacy"] += 1
                continue
            seq_id = int(enr["sequence_id"])
            step = next_step(conn, seq_id, int(enr["step"] or 0))
            ts_now = now_iso()
            if not step:
                if int(enr["step"] or 0) == 0:
                    # zero-step enrollment with a sequence that has no usable first step —
                    # misconfiguration, never silent: close with a reviewable reason.
                    conn.execute(
                        "UPDATE enrollments SET status='closed', close_reason='invalid_sequence', closed_at=? WHERE id=? AND status='active'",
                        (ts_now, eid),
                    )
                    conn.commit()
                    out["no_sequence"] += 1
                else:
                    conn.execute(
                        "UPDATE enrollments SET status='completed', close_reason='sequence_complete', closed_at=? WHERE id=? AND status='active'",
                        (ts_now, eid),
                    )
                    conn.commit()
                    out["closed"] += 1
                continue
            recipient = (enr["contact_email"] or "").strip().lower()
            step_order = int(step["step_order"])
            # scheduling-time eligibility: permission lost before scheduling means no queue row.
            try:
                ok_sched, _why = recipient_eligible(conn, recipient, "email")
                if not ok_sched:
                    continue
            except Exception:
                continue  # unreadable eligibility fails closed at scheduling as well
            decision = prepare_campaign_submission(
                conn, eid, step=step_order, recipient=recipient, subject="", body="",
            )
            if not decision["ready"]:
                reasons = decision.get("reasons") or []
                kinds = {r.get("reason") for r in reasons if isinstance(r, dict)}
                if "suppressed" in kinds:
                    # durable cross-workspace suppression is permanent — close, never retry hourly.
                    conn.execute(
                        "UPDATE enrollments SET status='closed', close_reason='suppressed', closed_at=? WHERE id=? AND status='active'",
                        (ts_now, eid),
                    )
                    conn.commit()
                    out["closed"] += 1
                    continue
                # everything else is a deferral — warmup capacity, frequency guard timing,
                # disabled sending — the enrollment stays active and retries tomorrow.
                defer_days = 1
                for r in reasons:
                    if isinstance(r, dict) and r.get("next_eligible_days"):
                        try:
                            defer_days = max(defer_days, int(r["next_eligible_days"]))
                        except Exception:
                            pass
                conn.execute(
                    "UPDATE enrollments SET next_follow_up=? WHERE id=? AND status='active'",
                    ((datetime.utcnow() + timedelta(days=defer_days)).date().isoformat(), eid),
                )
                conn.commit()
                out["deferred"] += 1
                out.setdefault("defer_reasons", {}).update({k: out.get("defer_reasons", {}).get(k, 0) + 1 for k in kinds if k})
                continue
            # template resolution: bandit variant when the step carries a B template.
            variant_id = step["template_id"]
            try:
                b_id = step["template_b_id"] if "template_b_id" in step.keys() else None
                if variant_id and b_id:
                    variant_id = bandit_pick_variant(conn, int(variant_id), int(b_id))
            except Exception:
                pass
            if not variant_id:
                conn.execute(
                    "UPDATE enrollments SET next_follow_up=? WHERE id=? AND status='active'",
                    ((datetime.utcnow() + timedelta(days=1)).date().isoformat(), eid),
                )
                conn.commit()
                out["blocked"] += 1
                continue
            template = conn.execute("SELECT * FROM templates WHERE id=?", (variant_id,)).fetchone()
            if not template:
                conn.execute(
                    "UPDATE enrollments SET next_follow_up=? WHERE id=? AND status='active'",
                    ((datetime.utcnow() + timedelta(days=1)).date().isoformat(), eid),
                )
                conn.commit()
                out["blocked"] += 1
                continue
            lead_row = conn.execute("SELECT * FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
            lead = dict(lead_row) if lead_row else {"dot_number": dot, "legal_name": "", "email_address": recipient}
            lead["email_address"] = recipient
            # sender identity comes from the PINNED account, never the global default — a cyber
            # campaign signed "Stan @ Truck Provider" would be a foreign-brand artifact.
            try:
                pin_acct = conn.execute("SELECT sender_name FROM sender_accounts WHERE id=?", (int(decision["sender_account_id"]),)).fetchone()
                acct_sender_name = (pin_acct["sender_name"] or "").strip() if pin_acct else ""
            except Exception:
                acct_sender_name = ""
            extra = {"sender_name": acct_sender_name or settings.get("sender_name"), "sender_postal_address": settings.get("postal_address")}
            prev_subj = prior_step1_subject(conn, dot, seq_id)
            if prev_subj:
                extra["previous_subject"] = prev_subj
            subject = render_text(template["subject"], lead, extra)
            body = render_text(template["body"], lead, extra)
            ts = now_iso()
            scheduled = iso_z(datetime.utcnow().replace(microsecond=0) + timedelta(seconds=random.randint(30, 120) + out["enqueued"] * random.randint(15, 40)))
            lid = logical_step_id(dot, seq_id, step_order)
            cur_ins = conn.execute(
                """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id,enrollment_id)
                   SELECT ?,?,?,?,?,?,?,'pending',?,0,'',?,?,?,?,?,?
                   WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
                     AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
                (dot, variant_id, seq_id, step_order, recipient, subject, body, scheduled, ts, ts, lid,
                 int(decision["sender_account_id"]), int(enr["campaign_id"]), eid, lid, lid),
            )
            if cur_ins.rowcount < 1:
                # the logical step already has evidence — repair advancement instead of churning.
                nxt_r = next_step(conn, seq_id, step_order)
                delay_r = max(0, int(nxt_r["delay_days"] or 0)) if nxt_r else 45
                conn.execute(
                    "UPDATE enrollments SET step=?, next_follow_up=? WHERE id=? AND status='active' AND step < ?",
                    (step_order, (datetime.utcnow() + timedelta(days=delay_r)).date().isoformat(), eid, step_order),
                )
                conn.commit()
                continue
            # advancement at enqueue time, mirroring the legacy contract: the step is owned by
            # the durable queue row now; next_follow_up carries the FOLLOWING step's delay.
            nxt = next_step(conn, seq_id, step_order)
            delay = max(0, int(nxt["delay_days"] or 0)) if nxt else 45
            conn.execute(
                "UPDATE enrollments SET step=?, next_follow_up=? WHERE id=? AND status='active'",
                (step_order, (datetime.utcnow() + timedelta(days=delay)).date().isoformat(), eid),
            )
            conn.commit()
            out["enqueued"] += 1
        return out
    finally:
        conn.close()



def poll_s3_inbound_background() -> None:
    if not os.path.exists(_fmcsa_path_str()):
        return
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        out = poll_s3_inbound(settings, conn)
        if out.get("replies") or out.get("errors"):
            print(f"S3 INBOUND: {out}", flush=True)
        conn.commit()
    except Exception as exc:
        print(f"S3 INBOUND ERROR: {exc}", flush=True)
    finally:
        conn.close()


def poll_sqs_background() -> None:
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        if not settings.get("sqs_queue_url"):
            return
        result = poll_sqs_messages(settings, conn, 2)
        # additionally cancel queue items for bounced recipients detected via SES events
        if result.get("suppressed"):
            conn.commit()
    except Exception:
        pass
    finally:
        conn.close()





BLACKLISTS = ["dbl.spamhaus.org", "multi.surbl.org", "multi.uribl.com"]


def dnsbl_check(domain: str, zone: str) -> bool | None:
    try:
        import subprocess
        out = subprocess.run(["dig", "+short", "+time=3", "+tries=1", f"{domain}.{zone}"], capture_output=True, text=True, timeout=6).stdout.strip().split()
        ips = [x for x in out if re.match(r"^\d+\.\d+\.\d+\.\d+$", x)]
        if not ips:
            return False
        ip = ips[0]
        if ip.startswith("127.255.255.") or ip == "127.0.0.1":
            return None
        return True
    except Exception:
        return None


def check_blacklists() -> dict[str, Any]:
    conn = connect()
    results: list[dict[str, Any]] = []
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS blacklist_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                domain TEXT NOT NULL,
                list_name TEXT NOT NULL,
                listed INTEGER NOT NULL DEFAULT 0,
                checked_at TEXT NOT NULL,
                UNIQUE(domain, list_name)
            )
            """
        )
        domains = [r[0] for r in conn.execute("SELECT DISTINCT lower(substr(sender_email, instr(sender_email,'@')+1)) FROM sender_accounts WHERE provider='ses'").fetchall()]
        ts = now_iso()
        for dom in domains:
            listed_on = []
            for zone in BLACKLISTS:
                hit = dnsbl_check(dom, zone)
                if hit is None:
                    continue
                conn.execute(
                    "INSERT INTO blacklist_checks(domain,list_name,listed,checked_at) VALUES(?,?,?,?) ON CONFLICT(domain,list_name) DO UPDATE SET listed=excluded.listed,checked_at=excluded.checked_at",
                    (dom, zone, 1 if hit else 0, ts),
                )
                if hit:
                    listed_on.append(zone)
            results.append({"domain": dom, "listed_on": listed_on})
        conn.commit()
    finally:
        conn.close()
    return {"results": results, "any_listed": any(r["listed_on"] for r in results)}


def maybe_check_blacklists() -> None:
    now = datetime.utcnow()
    if now.hour != 12:
        return
    conn = connect()
    try:
        settings = ses_settings(conn)
        today = date.today().isoformat()
        if (get_setting(conn, "last_blacklist_check") or "") == today:
            return
        result = check_blacklists()
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('last_blacklist_check',?,clockts())", (today,))
        conn.commit()
        if result["any_listed"]:
            bad = [f"{r['domain']}: {', '.join(r['listed_on'])}" for r in result["results"] if r["listed_on"]]
            send_notification(conn, settings, "WARNING: sending domain blacklisted", "One or more sending domains appear on a DNS blacklist:\n\n" + "\n".join(bad) + "\n\nPause that domain's identities and investigate. Portal: https://portal.truck-provider.com")
    except Exception:
        pass
    finally:
        conn.close()


@router.post("/api/ses/check-blacklists")
def check_blacklists_endpoint():
    return check_blacklists()



def _status_key(raw: str) -> str:
    s = (raw or "").strip().lower()
    return {"": "none", "active": "active", "pending": "pending", "withdrawn": "withdrawn", "inactive": "inactive", "revoked": "revoked", "suspended": "suspended"}.get(s, "other")


def state_engagement_scores(conn: sqlite3.Connection) -> dict[str, float]:
    """Bayesian-smoothed per-state engagement score from actual send outcomes.
    Shrinks small samples toward the global mean so a 2-reply fluke can't dominate ordering."""
    try:
        try:
            ensure_fmcsa_attached(conn)
        except Exception:
            pass
        total_sent = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] or 0
        if total_sent < 500:
            return {}
        rows_ = conn.execute(
            """
            SELECT upper(coalesce(l.phy_state,'')) st, count(*) sent,
                   sum(case when sm.replied_at is not null then 1 else 0 end) replies,
                   sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opens
            FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number=sm.dot_number
            WHERE sm.status='sent' GROUP BY st
            """
        ).fetchall()
        tot_r = sum(r[2] for r in rows_) or 0
        tot_o = sum(r[3] for r in rows_) or 0
        tot_s = sum(r[1] for r in rows_) or 1
        prior = (2.0 * tot_r + tot_o) / (2.0 * tot_s)
        scores: dict[str, float] = {}
        for st, sent, rep, opn in rows_:
            if not st:
                continue
            # shrinkage: weight evidence by volume; n=200 means half-way between prior and observed
            obs = (2.0 * rep + opn) / (2.0 * sent)
            w = sent / (sent + 200.0)
            scores[st] = w * obs + (1 - w) * prior
        return scores
    except Exception as exc:
        print(f"STATE SCORING ERROR: {exc}", flush=True)
        return {}


def provider_engagement_scores(conn: sqlite3.Connection) -> dict[str, float]:
    """Bayesian-smoothed per-provider engagement (gmail/yahoo/outlook/aol/custom).
    Production data dec 2025: custom-domain carriers engage ~2x gmail rates, yahoo/aol
    are near-zero — ordering intake by this redirects capacity toward leads who read."""
    try:
        try:
            ensure_fmcsa_attached(conn)
        except Exception:
            pass
        total_sent = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] or 0
        if total_sent < 500:
            return {}
        rows_ = conn.execute(
            """
            SELECT CASE
                     WHEN lower(l.email_address) LIKE '%@gmail.com' THEN 'gmail'
                     WHEN lower(l.email_address) LIKE '%@yahoo%' THEN 'yahoo'
                     WHEN lower(l.email_address) LIKE '%@outlook%' OR lower(l.email_address) LIKE '%@hotmail%' THEN 'outlook'
                     WHEN lower(l.email_address) LIKE '%@aol%' THEN 'aol'
                     ELSE 'custom' END pv,
                   count(*) sent,
                   sum(case when sm.replied_at is not null then 1 else 0 end) replies,
                   sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opens
            FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number=sm.dot_number
            WHERE sm.status='sent' GROUP BY pv
            """
        ).fetchall()
        tot_r = sum(r[2] for r in rows_) or 0
        tot_o = sum(r[3] for r in rows_) or 0
        tot_s = sum(r[1] for r in rows_) or 1
        prior = (2.0 * tot_r + tot_o) / (2.0 * tot_s)
        scores: dict[str, float] = {}
        for pv, sent, rep, opn in rows_:
            obs = (2.0 * rep + opn) / (2.0 * sent)
            w = sent / (sent + 200.0)
            scores[pv] = w * obs + (1 - w) * prior
        return scores
    except Exception as exc:
        print(f"PROVIDER SCORING ERROR: {exc}", flush=True)
        return {}


def provider_bucket_sql(email_expr: str = "lower(l.email_address)") -> str:
    return ("CASE WHEN {e} LIKE '%@gmail.com' THEN 'gmail'"
            " WHEN {e} LIKE '%@yahoo%' THEN 'yahoo'"
            " WHEN {e} LIKE '%@outlook%' OR {e} LIKE '%@hotmail%' THEN 'outlook'"
            " WHEN {e} LIKE '%@aol%' THEN 'aol' ELSE 'custom' END").format(e=email_expr)




# ── configurable qualification engine (spec phase 11) ─────────────────────────
# weighted scoring over registry signals; weights are operator-tunable settings so the
# definition of "qualified" is visible and adjustable, not buried in ingest heuristics.
QUAL_WEIGHT_DEFAULTS = {
    "qw_relevant_op": 25,      # for-hire property trucking operation
    "qw_flatbed": 20,          # flatbed/step-deck compatibility signals
    "qw_owner_op": 15,         # owner-operator scale (1 truck, few drivers)
    "qw_authority": 15,        # authority situation — active/new authorities need freight
    "qw_equipment": 10,        # equipment coherence
    "qw_geo": 5,               # geographic suitability
    "qw_contact": 10,          # contact data quality
}

def qualification_score(conn, lead) -> dict:
    """Score a registry lead 0-100 across the spec's dimensions. Weights come from
    settings (qw_* keys) so operators can retune without a deploy. Never excludes
    solely from a business name — name signals only add, cargo/operation data decides."""
    if isinstance(lead, sqlite3.Row):
        lead = dict(lead)
    w = {}
    for key, default in QUAL_WEIGHT_DEFAULTS.items():
        try:
            w[key] = float(get_setting(conn, key) or default)
        except Exception:
            w[key] = default
    dims = {}
    # relevant trucking operation: for-hire property carrier beats passenger/household/private
    try:
        cdef = (lead.get("classdef") or "").lower()
        cop = (lead.get("carrier_operation") or "").lower()
        excl = (lead.get("exclusion_tags") or "").lower()
        if excl and excl not in ("", "none"):
            dims["relevant_op"] = 0.0
        elif "for hire" in cop or "for-hire" in cop or "interstate" in cop:
            dims["relevant_op"] = 1.0
        elif "property" in cdef or cdef == "":
            dims["relevant_op"] = 0.6
        else:
            dims["relevant_op"] = 0.3
    except Exception:
        dims["relevant_op"] = 0.3
    # flatbed compatibility: cargo freight tags from ingest classification
    try:
        tags = (lead.get("freight_tags") or "")
        if "cargo_flatbed_strong" in tags or "name_flatbed" in tags:
            dims["flatbed"] = 1.0
        elif "cargo_flatbed_general" in tags:
            dims["flatbed"] = 0.7
        elif "cargo_reefer" in tags or "name_reefer" in tags:
            dims["flatbed"] = 0.3  # reefer operators can pull flatbed but rarely want to
        elif "cargo_power_only_or_dry_van" in tags or "cargo_dry_van" in tags:
            dims["flatbed"] = 0.2
        else:
            dims["flatbed"] = 0.4  # unclassified — general freight is often flatbed-compatible
    except Exception:
        dims["flatbed"] = 0.4
    # owner-operator likelihood: 1 truck (pre-filtered) with 1-2 drivers is the archetype
    try:
        drivers = int(lead.get("total_drivers") or 0)
        if drivers in (1, 2):
            dims["owner_op"] = 1.0
        elif drivers <= 4:
            dims["owner_op"] = 0.6
        elif drivers == 0:
            dims["owner_op"] = 0.7  # unreported — common for new single-truck authorities
        else:
            dims["owner_op"] = 0.2
    except Exception:
        dims["owner_op"] = 0.5
    # authority situation: active/pending new authorities are the most freight-hungry
    try:
        status = (lead.get("authority_status") or "").strip().lower()
        age = int(lead.get("authority_age_days") or 9999)
        if status == "active" and age <= 540:
            dims["authority"] = 1.0
        elif status == "pending":
            dims["authority"] = 0.9
        elif status == "active":
            dims["authority"] = 0.6
        elif status in ("", "none"):
            dims["authority"] = 0.4
        else:
            dims["authority"] = 0.3
    except Exception:
        dims["authority"] = 0.4
    # equipment coherence: truck_units consistent with a real operating power unit
    try:
        pu = int(lead.get("power_units") or 0)
        tu = int(lead.get("truck_units") or 0)
        dims["equipment"] = 1.0 if pu >= 1 and (tu == 0 or tu >= pu) else 0.5
    except Exception:
        dims["equipment"] = 0.5
    # geographic: US continental states
    try:
        st = (lead.get("phy_state") or "").strip().upper()
        dims["geo"] = 1.0 if st and st not in ("AK", "HI", "PR", "GU", "VI") and len(st) == 2 else 0.4
    except Exception:
        dims["geo"] = 0.4
    # contact data quality
    try:
        cs = int(lead.get("contact_score") or 0)
        has_ph = int(lead.get("has_phone") or 0) or int(lead.get("has_cell") or 0)
        # spec 04: ingest computes contact_score on a 0-5 scale — normalize on that scale.
        # tolerate legacy 0-100 values only when clearly out of the 0-5 range.
        if cs:
            cs_norm = (cs / 5.0) if cs <= 5 else (cs / 100.0)
        else:
            cs_norm = 0.5  # missing ≠ measured zero: unknown contact quality stays neutral
        dims["contact"] = min(1.0, cs_norm + (0.2 if has_ph else 0.0))
    except Exception:
        dims["contact"] = 0.5
    total = round(sum(dims[k] * w["qw_" + k] for k in dims), 1)
    return {"score": total, "dimensions": {k: round(v, 2) for k, v in dims.items()}}


def assign_campaign(conn: sqlite3.Connection, dot: str, status_key: str) -> int:
    """Spec phase 12: enroll the lead into the first active campaign whose audience
    includes its authority status and whose enrollment limit is not exhausted.
    Returns campaign id or 0."""
    try:
        ensure_campaigns_schema(conn)
        camps = conn.execute("SELECT * FROM campaigns WHERE active=1 ORDER BY id").fetchall()
        for c in camps:
            inc = [s.strip().lower() for s in (c["statuses_include"] or "").split(",") if s.strip()]
            exc = [s.strip().lower() for s in (c["statuses_exclude"] or "").split(",") if s.strip()]
            if inc and status_key not in inc:
                continue
            if status_key in exc:
                continue
            min_fit = (c["min_fit"] or "").strip()
            if min_fit:
                try:
                    lead_row = conn.execute("SELECT * FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                    if lead_row is not None:
                        score = int(qualification_score(conn, dict(lead_row)).get("score") or 0)
                        if score < int(min_fit):
                            continue
                except Exception:
                    pass
            limit = int(c["enrollment_limit"] or 0)
            if limit > 0:
                n = int(conn.execute("SELECT count(*) FROM outreach_leads WHERE campaign_id=?", (c["id"],)).fetchone()[0] or 0)
                if n >= limit:
                    continue
            conn.execute("UPDATE outreach_leads SET campaign_id=? WHERE dot_number=?", (c["id"], dot))
            return int(c["id"])
    except Exception:
        pass
    return 0


def auto_queue_leads(trigger: str = "scheduled") -> int:
    conn = connect()
    added = 0
    _run_id = 0
    _run_start = time.time()
    try:
        _ensure_schema(conn)
        conn.execute(
            "INSERT INTO enrollment_runs(trigger,state,started_at) VALUES(?,?,?)",
            (trigger, "RUNNING", now_iso()),
        )
        conn.commit()
        _run_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0] or 0)
    except Exception:
        pass
    try:
        if not os.path.exists(_fmcsa_path_str()):
            return 0
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        if (settings.get("auto_queue_enabled") or "0") != "1":
            return 0
        evaluate_campaign_stop_conditions(conn)
        # dynamic capacity-aware throttle: each first-touch eventually costs up to
        # 7 sequence sends, so sustainable daily intake = total warmup capacity / 7.
        # rises automatically as the warmup ramp grows. (stan decision dec 8)
        try:
            total_cap = sum(
                effective_daily_cap(dict(a)) if hasattr(a, "keys") else effective_daily_cap(a)
                for a in conn.execute("SELECT * FROM sender_accounts WHERE enabled=1").fetchall()
            )
        except Exception:
            total_cap = 0
        try:
            seq_row = conn.execute("SELECT id FROM sequences WHERE active=1 ORDER BY id LIMIT 1").fetchone()
            steps_depth = int(conn.execute("SELECT count(*) FROM sequence_steps WHERE sequence_id=?", (seq_row[0],)).fetchone()[0] or 7) if seq_row else 7
        except Exception:
            steps_depth = 7
        # weekend-aware weekly budget (operator directive dec 11): followups only send
        # mon-fri, so the binding constraint is that weekly followup demand
        # (intake x (depth-1)) fits in 5 weekday capacities: budget = 5C/(depth-1).
        # intake is skewed toward weekends (2.2x weight) because first-touches face zero
        # followup competition there and owner-operators actually read email on weekends.
        # total weekly intake is unchanged-or-slightly-lower vs the old uniform math —
        # send volume is untouched (capacity-bound either way); what improves is that
        # sequences finish on time instead of starving behind an oversubscribed backlog.
        # capacity-fill controller (operator directive dec 30): dynamically sized so the
        # system sends at full daily capacity — follow-ups reserve first, intake backfills
        # the rest, rolling weekly budget prevents future starvation.
        _fill = dynamic_intake_target(conn, settings, total_cap, steps_depth)
        # no max(1) floor (independent-audit): an explicit zero — operator-disabled intake or
        # genuinely exhausted capacity — must mean ZERO admissions, not one.
        target = max(0, _fill["target"])
        today = date.today().isoformat()
        already = int(conn.execute("SELECT count(*) FROM outreach_events WHERE event_type='auto_queued' AND substr(created_at,1,10)=?", (today,)).fetchone()[0] or 0)
        # dec31 production defect: never subtract `already` from the dynamic target.
        # the controller is closed-loop — spare already nets out everything sent or staged
        # today, so subtracting the morning's intake count double-deducts it and every
        # intraday refill mathematically zeroed out the moment morning intake exceeded
        # afternoon spare (measured in production: zero refills ever, queue drained by 1pm).
        remaining = target
        if remaining <= 0:
            return 0
        default_seq = conn.execute("SELECT id FROM sequences WHERE active=1 ORDER BY id LIMIT 1").fetchone()
        if not default_seq:
            return 0
        _ensure_schema(conn)
        if not _email_counts_ready(conn):
            rebuild_email_counts(conn)
        shared_threshold = max(2, int(get_setting(conn, "shared_address_threshold") or 3))
        # per-status share allocation of the daily target; newest-first within each status
        share_keys = ["active", "pending", "inactive", "other"]
        shares = {}
        for k in share_keys:
            try:
                shares[k] = max(0, int(get_setting(conn, "aq_share_" + k) or 0))
            except Exception:
                shares[k] = 0
        # redistribution (spec phase 3): allocation shares normalize across ENABLED
        # categories only — a paused/restricted category's share no longer silently
        # disappears, it flows to the categories that can actually use it.
        _fine_to_share = {"active": "active", "pending": "pending", "inactive": "inactive",
                          "withdrawn": "other", "revoked": "other", "suspended": "other",
                          "discontinued": "other", "cancelled": "other", "unknown": "other",
                          "none": "other", "other": "other"}
        # fine-grained mode: if the operator sets aq_share_<fine> for any pooled status
        # (withdrawn/revoked/suspended/none/other), allocation switches to per-status shares
        # and the pooled 'other' bucket no longer applies. conversion evidence justifies
        # weighting e.g. withdrawn heavily while starving zero-converting 'none'.
        fine_shares = {}
        fine_mode = False
        # trigger keys exclude 'other' itself: aq_share_other is a pooled-bucket setting
        # with a shipped default — its mere presence must not flip allocation into fine mode
        for fk in ("withdrawn", "revoked", "suspended", "none"):
            raw = (get_setting(conn, "aq_share_" + fk) or "").strip()
            if raw:
                fine_mode = True
            try:
                fine_shares[fk] = max(0, int(raw or 0))
            except Exception:
                fine_shares[fk] = 0
        try:
            fine_shares["other"] = max(0, int((get_setting(conn, "aq_share_other") or "").strip() or 0)) if fine_mode else fine_shares.get("other", 0)
        except Exception:
            pass
        if fine_mode:
            def share_of(fk):
                return shares.get(fk, 0) if fk in ("active", "pending", "inactive") else fine_shares.get(fk, 0)
            enabled_share_keys = {fk for fk in _fine_to_share if status_targeting_enabled(conn, fk) and share_of(fk) >= 0}
            total_share = sum(share_of(fk) for fk in enabled_share_keys if status_targeting_enabled(conn, fk)) or 1
        else:
            def share_of(fk):
                return shares.get(_fine_to_share[fk], 0)
            enabled_share_keys = {_fine_to_share[fk] for fk in _fine_to_share if status_targeting_enabled(conn, fk)}
            total_share = sum(shares.get(k, 0) for k in enabled_share_keys) or 1
        seq_cache: dict[str, int] = {}

        def seq_for(key: str) -> int:
            if key not in seq_cache:
                mapped = (get_setting(conn, "seq_for_status_" + key) or "").strip()
                sid = 0
                if mapped.isdigit():
                    row = conn.execute("SELECT id FROM sequences WHERE id=? AND active=1", (int(mapped),)).fetchone()
                    if row:
                        sid = int(row["id"])
                seq_cache[key] = sid or int(default_seq["id"])
            return seq_cache[key]

        def enabled(key: str) -> bool:
            # shares collapse everything non-active/pending/inactive into 'other' for allocation,
            # but the on/off switch uses the finer-grained status key
            return status_targeting_enabled(conn, key)

        ts = now_iso()
        consumed = {"active": 0, "pending": 0, "inactive": 0, "other": 0,
                    "withdrawn": 0, "revoked": 0, "suspended": 0, "none": 0}
        # spec 04: ONE planner — execution consumes the exact same allocation computation the
        # simulator previews. pass order, budgets, inventory caps, redistribution and the daily
        # ceiling all come from compute_allocation_plan; this loop executes per-lead eligibility.
        _plan = compute_allocation_plan(conn, settings)
        for _pass in _plan["passes"]:
            fine = _pass["status"]
            if added >= remaining:
                break
            budget = int(_pass["planned"] or 0)
            if budget <= 0:
                continue
            pass_taken = 0
            if fine in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                        "discontinued", "cancelled", "unknown"):
                status_sql = f"lower(coalesce(l.authority_status,'')) = '{fine}'"
            elif fine == "none":
                status_sql = "coalesce(l.authority_status,'') = ''"
            else:
                status_sql = "lower(coalesce(l.authority_status,'')) NOT IN ('active','pending','inactive','withdrawn','revoked','suspended','discontinued','cancelled','unknown','') AND coalesce(l.authority_status,'') != ''"
            excl_states = {s.strip().upper() for s in get_setting(conn, "excluded_states", "").split(",") if s.strip()}
            excl_sql = ""
            excl_params: list = []
            if excl_states:
                excl_sql = "AND upper(coalesce(l.phy_state,'')) NOT IN (" + ",".join("?" for _ in excl_states) + ")"
                excl_params = sorted(excl_states)
            if "state_scores" not in locals():
                state_scores = state_engagement_scores(conn)
                provider_scores = provider_engagement_scores(conn)
                state_case = ""
                if state_scores:
                    order_parts = " ".join("WHEN '%s' THEN %.5f" % (st.replace("'", ""), sc) for st, sc in sorted(state_scores.items(), key=lambda kv: -kv[1])[:60])
                    state_case = "(CASE upper(coalesce(l.phy_state,'')) " + order_parts + " ELSE 0 END)"
                prov_case = ""
                if provider_scores:
                    prov_parts = " ".join("WHEN '%s' THEN %.5f" % (pv, sc) for pv, sc in provider_scores.items())
                    prov_case = "(CASE " + provider_bucket_sql() + " " + prov_parts + " ELSE 0 END)"
                quality_sql = _lead_quality_sql("l")
                if state_case and prov_case:
                    # multiplicative: both are engagement-rate evidence on the same scale;
                    # a dead provider can't be rescued by a hot state and vice versa
                    state_order_sql = "(coalesce(" + state_case + ",0)+0.0001) * (coalesce(" + prov_case + ",0)+0.0001) DESC, "
                elif state_case or prov_case:
                    state_order_sql = (state_case or prov_case) + " DESC, "
                else:
                    state_order_sql = ""
            candidates = rows(
                conn,
                f"""
                SELECT l.* FROM fmcsa.leads l
                WHERE l.has_email=1 AND l.power_units = 1
                  AND l.fit_category IN ('high_confidence','qualified')
                  {excl_sql}
                  AND {status_sql}
                  AND NOT EXISTS (SELECT 1 FROM outreach_leads ol WHERE ol.dot_number=l.dot_number)
                  AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=l.dot_number)
                  AND NOT EXISTS (SELECT 1 FROM sent_messages sme WHERE lower(sme.recipient)=lower(trim(l.email_address)))
                  AND coalesce((SELECT carriers FROM email_carrier_counts ecc WHERE ecc.email=lower(trim(l.email_address))), 1) < ?
                  AND NOT EXISTS (SELECT 1 FROM recipient_permissions rp
                              WHERE lower(rp.contact)=lower(trim(l.email_address)) AND rp.channel='email'
                                AND rp.purpose='recruiting' AND rp.status='withdrawn')
                  AND (lower(substr(l.email_address, instr(l.email_address,'@')+1)) IN ('aol.com','att.net','comcast.net','gmail.com','googlemail.com','hotmail.com','icloud.com','live.com','mac.com','mail.com','me.com','msn.com','outlook.com','proton.me','protonmail.com','sbcglobal.net','verizon.net','yahoo.com','ymail.com','zoho.com')
                        OR (SELECT count(DISTINCT smh.recipient) FROM sent_messages smh
                        WHERE smh.bounced_at IS NOT NULL AND smh.bounced_at >= clockts('-90 days')
                          AND lower(substr(smh.recipient, instr(smh.recipient,'@')+1)) = lower(substr(l.email_address, instr(l.email_address,'@')+1))) < 2)
                  {quality_sql}
                ORDER BY l.qualifying_date DESC, {state_order_sql}l.dot_number ASC LIMIT ?
                """,
                (excl_params + [shared_threshold, budget * 3]) if excl_params else (shared_threshold, budget * 3),
            )
            # mailbox probing (operator-enabled): verify candidate mailboxes exist before
            # they cost warmup sends. dead mailboxes skip enrollment AND are suppressed
            # centrally; catchall/unknown/probe-down never block — fail-open by design.
            probe_verdicts = {}
            try:
                from app.mailprobe import batch_verify, probe_enabled as _probe_on
                if _probe_on(conn):
                    probe_verdicts = batch_verify(conn, [l["email_address"] or "" for l in candidates])
            except Exception:
                probe_verdicts = {}
            probe_invalid = 0
            for lead in candidates:
                if added >= remaining or pass_taken >= budget:
                    break
                dot = lead["dot_number"]
                em = (lead["email_address"] or "").strip()
                if not em or is_blocked(conn, em):
                    continue
                # deterministic-quality pre-filter: role/typo/malformed addresses can never
                # succeed — don't waste queue slots that send-time would cancel anyway.
                em_l = em.lower()
                em_local = em_l.split("@")[0] if "@" in em_l else ""
                em_dom = em_l.rsplit("@", 1)[-1] if "@" in em_l else ""
                if email_syntax_invalid(em_l) or em_local in ROLE_ADDRESSES or em_dom in TYPO_DOMAINS:
                    continue
                if probe_verdicts.get(em_l) == "invalid":
                    probe_invalid += 1
                    try:
                        conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
                                     (em_l, "email", "probe: mailbox does not exist", ts))
                        conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                                     (dot, "probe_invalid_skip", "system", "mailbox verified dead by RCPT probe — never enrolled", ts))
                    except Exception:
                        pass
                    continue
                prior = conn.execute("SELECT id FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' LIMIT 1", (em,)).fetchone()
                if prior:
                    continue
                # configurable qualification floor (spec phase 11): operator sets qual_min_score
                # to drop marginal-fit businesses before they cost warmup sends. default 0 = off.
                try:
                    min_score = float(get_setting(conn, "qual_min_score") or 0)
                except Exception:
                    min_score = 0
                if min_score > 0:
                    try:
                        if qualification_score(conn, lead)["score"] < min_score:
                            continue
                    except Exception:
                        pass
                skey = _status_key(lead["authority_status"] if "authority_status" in lead.keys() else "")
                # registry can carry duplicate rows for one dot across refreshes — INSERT OR IGNORE
                # plus a change-count check keeps one bad apple from aborting the whole batch
                conn.execute(
                    "INSERT OR IGNORE INTO outreach_leads(dot_number,status,assigned_campaign,sequence_id,current_step,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (dot, "queued", "auto", seq_for(skey), 0, "auto-queued", ts, ts),
                )
                if conn.execute("SELECT changes()").fetchone()[0] == 0:
                    continue
                camp_id = assign_campaign(conn, dot, skey)
                try:
                    from app.workspaces import sync_intake_enrollment
                    sync_intake_enrollment(conn, dot, em)
                except Exception:
                    pass
                # spec 03: sequence resolution order — a valid explicit campaign sequence wins,
                # then the permitted status mapping, then the approved default. an invalid explicit
                # sequence never silently falls back: it produces a reviewable error event instead.
                final_seq = seq_for(skey)
                seq_source = "status mapping"
                if camp_id:
                    try:
                        crow = conn.execute("SELECT sequence_id FROM campaigns WHERE id=?", (camp_id,)).fetchone()
                        explicit = int(crow["sequence_id"] or 0) if crow else 0
                    except Exception:
                        explicit = 0
                    if explicit:
                        valid = conn.execute("SELECT 1 FROM sequences WHERE id=? AND active=1", (explicit,)).fetchone()
                        if valid:
                            final_seq = explicit
                            seq_source = f"campaign {camp_id} explicit"
                        else:
                            conn.execute(
                                "INSERT INTO outreach_events(dot_number,event_type,channel,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?)",
                                (dot, "campaign_sequence_invalid", "email", explicit, f"campaign {camp_id} references missing/inactive sequence {explicit} — fell back to {final_seq}, needs operator review", ts),
                            )
                conn.execute("UPDATE outreach_leads SET sequence_id=? WHERE dot_number=?", (final_seq, dot))
                conn.execute(
                    "INSERT INTO outreach_events(dot_number,event_type,channel,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?)",
                    (dot, "auto_queued", "email", final_seq, f"auto-pipeline replenishment ({skey}) via {seq_source}", ts),
                )
                added += 1
                pass_taken += 1
        conn.commit()
    except Exception as exc:
        print(f"AUTOQUEUE ERROR: {exc}", flush=True)
        try:
            conn.execute(
                "UPDATE enrollment_runs SET state='FAILED', error=?, finished_at=?, duration_sec=? WHERE id=?",
                (str(exc)[:500], now_iso(), round(time.time() - _run_start, 2), _run_id),
            )
            conn.commit()
        except Exception:
            pass
        # spec 05: a failed run must leave the day open. propagate so the scheduler does NOT
        # stamp last_auto_queue_date and the next check retries instead of skipping the day.
        try:
            conn.close()
        except Exception:
            pass
        raise
    finally:
        try:
            if _run_id:
                cur = conn.execute("SELECT state FROM enrollment_runs WHERE id=?", (_run_id,)).fetchone()
                if cur and cur["state"] == "RUNNING":
                    final = "SUCCESS" if added else "NO_ELIGIBLE_INVENTORY"
                    conn.execute(
                        "UPDATE enrollment_runs SET state=?, enrolled=?, finished_at=?, duration_sec=? WHERE id=?",
                        (final, added, now_iso(), round(time.time() - _run_start, 2), _run_id),
                    )
                    conn.commit()
        except Exception:
            pass
        conn.close()
    try:
        _ic = connect()
        try:
            invalidate_inventory_cache(_ic)
        finally:
            _ic.close()
    except Exception:
        pass
    return added



def reengagement_sweep(conn=None) -> int:
    """Re-enroll cooled nurture leads back into step 1 of their sequence.
    Leads park in nurture (OOO, manual, post-sequence) with next_follow_up as the re-touch date.
    Once that date passes and they never replied, they re-enter the funnel from step 1.
    Capped per run; controlled by settings auto_reengage_enabled/auto_reengage_cap.
    """
    own = conn is None
    if conn is None:
        conn = connect()
    _reg_clock(conn)
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    try:
        if get_setting(conn, "auto_reengage_enabled", "0") != "1":
            return 0
        cap = int(get_setting(conn, "auto_reengage_cap", "30") or 30)
        rows = conn.execute(
            """SELECT ol.dot_number, l.email_address email, ol.sequence_id FROM outreach_leads ol
               JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
               WHERE ol.status='nurture'
                 AND (ol.paused_until IS NULL OR ol.paused_until='' OR ol.paused_until <= clockts())
                 AND ol.next_follow_up IS NOT NULL AND ol.next_follow_up != '' AND ol.next_follow_up <= clockts()
                 AND l.email_address IS NOT NULL AND l.email_address != ''
                 AND COALESCE(ol.sequence_id,2)=2
                 AND NOT EXISTS (SELECT 1 FROM replies r WHERE r.dot_number=ol.dot_number)
                 AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=ol.dot_number AND sm.bounced_at IS NOT NULL)
               LIMIT ?""",
            (cap,),
        ).fetchall()
        count = 0
        for row in rows:
            email = row["email"].strip().lower()
            if is_blocked(conn, email) or is_filing_agent(conn, email):
                continue
            conn.execute(
                """UPDATE outreach_leads
                   SET status='follow_up', current_step=0, next_follow_up=clockts(), updated_at=clockts()
                   WHERE dot_number=?""",
                (row["dot_number"],),
            )
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,notes,created_at) VALUES(?,?,?,clockts())",
                (row["dot_number"], "reengage", "cooling period over — re-entered funnel step 1"),
            )
            count += 1
        conn.commit()
        if count:
            print(f"reengagement sweep: {count} leads re-entered funnel")
        return count
    finally:
        if own:
            conn.close()


def positive_escalation(conn=None) -> int:
    """Re-alert when a positive reply has sat unworked for 20+ hours.
    'Unworked' = lead never moved to negotiating/signed/active and no newer outbound sent to them.
    Fires at most once per lead per 24h via the escalation flag event."""
    own = conn is None
    if conn is None:
        conn = connect()
    _reg_clock(conn)
    try:
        rows = conn.execute(
            """SELECT r.dot_number, r.sender, r.created_at reply_at
               FROM replies r
               JOIN outreach_leads ol ON ol.dot_number = r.dot_number
               WHERE r.classification LIKE 'positive%'
                 AND r.created_at <= clockts('-20 hours')
                 AND r.created_at >= clockts('-14 days')
                 AND ol.status NOT IN ('negotiating','signed','active','do_not_contact')
                 AND NOT EXISTS (
                     SELECT 1 FROM outreach_events e
                     WHERE e.dot_number=r.dot_number AND e.event_type='positive_escalation'
                       AND e.created_at >= clockts('-24 hours'))
               LIMIT 20"""
        ).fetchall()
        count = 0
        for row in rows:
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,notes,created_at) VALUES(?,?,?,clockts())",
                (row["dot_number"], "positive_escalation", f"positive reply unworked since {row['reply_at']}"),
            )
            count += 1
        conn.commit()
        if count:
            try:
                settings = ses_settings(conn)
                fire_webhook(settings, "positive_escalation", {"count": count, "leads": [dict(r) for r in rows]})
                lines = "\n".join(f"• {r['dot_number']} — {r['from_email']} (positive since {r['reply_at'][:16]})" for r in rows)
                send_notification(
                    conn, settings,
                    f"HOT LEADS WAITING — {count} positive repl{'y' if count == 1 else 'ies'} unworked 20h+",
                    "These carriers replied positively and have been waiting over 20 hours. Strike while hot:\n\n" + lines + "\n\nOpen the portal, call them, move them to negotiating.",
                )
            except Exception:
                pass
        return count
    finally:
        if own:
            conn.close()


def nurture_sweep() -> int:
    conn = connect()
    moved = 0
    try:
        cutoff = (datetime.utcnow() - timedelta(days=7)).isoformat() + "Z"
        leads = rows(
            conn,
            """
            SELECT DISTINCT ol.dot_number FROM outreach_leads ol
            WHERE ol.status IN ('contacted','follow_up')
              AND NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.dot_number=ol.dot_number AND sq.status='pending')
              AND EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=ol.dot_number AND sm.step_order>=3)
              AND NOT EXISTS (SELECT 1 FROM sent_messages sm2 WHERE sm2.dot_number=ol.dot_number AND sm2.replied_at IS NOT NULL)
              AND NOT EXISTS (SELECT 1 FROM send_queue sq2 WHERE sq2.dot_number=ol.dot_number AND sq2.status='sent' AND sq2.updated_at>?)
            LIMIT 200
            """,
            (cutoff,),
        )
        ts = now_iso()
        for lead in leads:
            conn.execute("UPDATE outreach_leads SET status='nurture',updated_at=? WHERE dot_number=? AND status IN ('contacted','follow_up')", (ts, lead["dot_number"]))
            conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)", (lead["dot_number"], "auto_nurture", "email", "funnel completed with no reply — moved to nurture", ts))
            moved += 1
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()
    return moved


def maybe_scan_opportunities() -> None:
    """Daily guard for the registry-diff scan — runs once per day, records failures visibly."""
    conn = connect()
    try:
        today = date.today().isoformat()
        if (get_setting(conn, "last_opportunity_scan_date") or "") == today:
            return
    finally:
        conn.close()
    conn2 = connect()
    try:
        stats = scan_opportunities(conn2)
        if "error" not in stats:
            conn2.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('last_opportunity_scan_date',?,clockts())", (today,))
            conn2.commit()
        else:
            print(f"opportunity scan failed — will retry next cycle: {stats['error']}", flush=True)
    except Exception as exc:
        print(f"opportunity scan error: {exc}", flush=True)
    finally:
        conn2.close()


def scan_opportunities(conn, scan_date: str | None = None) -> dict:
    """Carrier opportunity intelligence (spec 07A): diff the current registry against the
    last observed carrier state and persist transition events. Rules:
    - an event alone NEVER enrolls a recipient — it's recruiter intelligence, not permission
    - newly observed records are distinguished from real transitions via qualifying_date
    - dedupe keys make repeated scans idempotent; prior/current values preserved for review"""
    scan_date = scan_date or date.today().isoformat()
    ts = now_iso()
    ensure_fmcsa_attached(conn)
    stats = {"scanned": 0, "events": 0, "new_records": 0}
    try:
        cols = {r[1] for r in conn.execute("PRAGMA fmcsa.table_info(leads)").fetchall()}
        tags_expr = "freight_tags" if "freight_tags" in cols else "'' freight_tags"
        qd_expr = "qualifying_date" if "qualifying_date" in cols else "'' qualifying_date"
        leads = conn.execute(
            f"SELECT dot_number, authority_status, power_units, {tags_expr}, {qd_expr} FROM fmcsa.leads WHERE power_units=1 OR coalesce(power_units,0)>0"
        ).fetchall()
    except Exception as exc:
        return {"error": str(exc), **stats}
    known = {r["dot_number"]: dict(r) for r in conn.execute("SELECT * FROM carrier_state").fetchall()}
    ev_count = 0

    def emit(dot, kind, prior, current, conf, event_date):
        nonlocal ev_count
        key = f"{dot}|{kind}|{event_date}"
        cur = conn.execute(
            """INSERT OR IGNORE INTO opportunity_events(dot_number,event_kind,prior_value,current_value,source,event_date,observed_at,confidence,dedupe_key)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (dot, kind, str(prior or ""), str(current or ""), "registry_diff", event_date, ts, conf, key),
        )
        if cur.rowcount:
            ev_count += 1

    batch_state = []
    for lead in leads:
        stats["scanned"] += 1
        dot = str(lead["dot_number"] or "")
        if not dot:
            continue
        cur_status = (lead["authority_status"] or "").strip().lower()
        cur_pu = str(lead["power_units"] or "")
        cur_tags = lead["freight_tags"] or ""
        prior = known.get(dot)
        batch_state.append((dot, cur_status, cur_pu, cur_tags, ts))
        if prior is None:
            stats["new_records"] += 1
            # distinguish real new grants from newly observed long-standing carriers:
            # qualifying_date within the scan window = genuinely new authority
            qd = str(lead["qualifying_date"] or "")
            if qd and qd >= scan_date:
                emit(dot, "new_authority_grant", "", cur_status or "unknown", "high", qd)
            if cur_pu == "1":
                emit(dot, "new_single_truck_record", "", cur_status or "unknown", "low", scan_date)
            continue
        prev_status = (prior.get("authority_status") or "").strip().lower()
        prev_pu = str(prior.get("power_units") or "")
        if prev_status != cur_status:
            if cur_status in ("revoked", "withdrawn", "suspended") and prev_status in ("active", "pending"):
                emit(dot, "authority_lost_" + cur_status, prev_status, cur_status, "high", scan_date)
            elif cur_status == "active" and prev_status in ("revoked", "withdrawn", "suspended", "inactive"):
                emit(dot, "authority_reinstated", prev_status, cur_status, "high", scan_date)
            elif prev_status == "pending" and cur_status == "active":
                emit(dot, "authority_granted", prev_status, cur_status, "high", scan_date)
        try:
            if int(prev_pu or 0) > 1 and int(cur_pu or 0) == 1:
                emit(dot, "fleet_reduced_to_one", prev_pu, cur_pu, "medium", scan_date)
        except Exception:
            pass
    # batch upsert the state tracker
    for dot, st, pu, tags, seen in batch_state:
        conn.execute(
            """INSERT INTO carrier_state(dot_number,authority_status,power_units,freight_tags,first_seen,last_seen)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(dot_number) DO UPDATE SET authority_status=?,power_units=?,freight_tags=?,last_seen=?""",
            (dot, st, pu, tags, seen, seen, st, pu, tags, seen),
        )
    conn.commit()
    stats["events"] = ev_count
    return stats


def require_primary_admin(request) -> str:
    """Primary-admin gate for sensitive operator writes — same pattern as settings writes.
    fail closed on any error. returns the caller email."""
    from app import authx
    from app.google_auth import current_email
    conn0 = connect()
    try:
        allowed = sorted(authx.allowed_emails(conn0))
        primary = (ses_settings(conn0).get("primary_admin") or "").strip().lower() or (allowed[0] if allowed else "")
    finally:
        conn0.close()
    caller = (current_email(request) or "").strip().lower()
    if not caller or caller != primary:
        raise HTTPException(status_code=403, detail="permission import requires the primary admin")
    return caller


def permission_import_validate(rows_in: list[dict]) -> dict:
    """Validate operator-supplied permission records. every row must carry: contact, channel,
    purpose, affirmative status, source, proof reference and effective date. no row is ever
    inferred or auto-approved — missing proof means rejection. withdrawal precedence: a contact
    with a withdrawn record can never be re-granted through import (requires manual operator
    review, documented)."""
    valid, rejected = [], []
    required = ("contact", "source", "proof_ref", "effective_ts")
    for i, r in enumerate(rows_in or []):
        if not isinstance(r, dict):
            rejected.append({"row": i, "contact": str(r)[:80], "reason": "row must be an object with contact/source/proof_ref/effective_ts"})
            continue
        missing = [k for k in required if not (r.get(k) or "").strip()]
        if missing:
            rejected.append({"row": i, "contact": r.get("contact", ""), "reason": "missing required: " + ",".join(missing)})
            continue
        if "@" not in r.get("contact", "") and r.get("channel", "email") == "email":
            rejected.append({"row": i, "contact": r.get("contact", ""), "reason": "invalid contact address"})
            continue
        if (r.get("status") or "affirmative") != "affirmative":
            rejected.append({"row": i, "contact": r.get("contact", ""), "reason": "import only records affirmative permission — never bulk status edits"})
            continue
        valid.append({
            "contact": r["contact"].strip().lower(),
            "channel": (r.get("channel") or "email").strip(),
            "purpose": (r.get("purpose") or "recruiting").strip(),
            "status": "affirmative",
            "source": r["source"].strip(),
            "proof_ref": r["proof_ref"].strip(),
            "effective_ts": r["effective_ts"].strip(),
            "expiry_ts": (r.get("expiry_ts") or "").strip(),
        })
    return {"valid": valid, "rejected": rejected}


@router.post("/api/permission-import-preview")
def permission_import_preview_api(request: Request, payload: dict[str, Any]):
    """Controlled preview: validate and dedupe operator-supplied permission records against
    existing ledger state. nothing is written. response shows exactly what a commit would do."""
    conn = connect()
    try:
        operator = require_primary_admin(request)
        rows_in = payload.get("records") or []
        if len(rows_in) > 5000:
            return {"error": "batch too large — 5000 rows maximum per import"}
        rep = permission_import_validate(rows_in)
        for v in rep["valid"]:
            existing = permission_record(conn, v["contact"], v["channel"], v["purpose"])
            v["dedupe"] = "exact-duplicate" if (existing and existing["status"] == "affirmative"
                                                and (existing.get("proof_ref") or "") == v["proof_ref"]) else (
                "already-affirmative" if existing and existing["status"] == "affirmative" else (
                "WITHDRAWN-requires-manual-review" if existing and existing["status"] == "withdrawn" else "new"))
        counts = {}
        for v in rep["valid"]:
            counts[v["dedupe"]] = counts.get(v["dedupe"], 0) + 1
        return {"valid_count": len(rep["valid"]), "rejected": rep["rejected"], "dedupe_summary": counts,
                "would_insert": counts.get("new", 0), "records": rep["valid"][:200]}
    finally:
        conn.close()


@router.post("/api/permission-import-commit")
def permission_import_commit_api(request: Request, payload: dict[str, Any]):
    """Commit a validated permission import: inserts ONLY rows the preview classed as 'new' —
    withdrawn contacts are never re-granted (withdrawal precedence), exact duplicates skip.
    every insert is audit-trailed with provenance (source, proof reference, operator, batch id)."""
    conn = connect()
    try:
        operator = require_primary_admin(request)
        rep = permission_import_validate(payload.get("records") or [])
        ts = now_iso()
        batch = "pib_" + secrets.token_urlsafe(8)
        inserted, skipped, blocked = 0, 0, []
        for v in rep["valid"]:
            existing = permission_record(conn, v["contact"], v["channel"], v["purpose"])
            if existing and existing["status"] == "withdrawn":
                blocked.append({"contact": v["contact"], "reason": "withdrawal precedence — manual operator review required"})
                continue
            if existing and existing["status"] == "affirmative":
                skipped += 1
                continue
            conn.execute(
                """INSERT INTO recipient_permissions
                (contact, channel, purpose, status, source, proof_ref, effective_ts, expiry_ts, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (v["contact"], v["channel"], v["purpose"], "affirmative", v["source"], v["proof_ref"],
                 v["effective_ts"], v["expiry_ts"] or None, ts, ts),
            )
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                ("", "permission_imported", v["channel"],
                 f"affirmative permission recorded for {v['contact']} — source {v['source']}, proof {v['proof_ref']}, batch {batch}, operator {operator}", ts),
            )
            inserted += 1
        conn.commit()
        return {"batch": batch, "inserted": inserted, "skipped_duplicates": skipped,
                "blocked_withdrawn": blocked, "rejected": rep["rejected"]}
    finally:
        conn.close()


@router.get("/api/permission-impact-preview")
def permission_impact_preview():
    """Release-audit requirement before any production activation of fail-closed permission:
    how the affirmative-eligibility rules affect eligible inventory and projected volume.
    Read-only; never activates anything."""
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        # dec23 audit 2.2: separate the counts the old preview conflated — documented
        # affirmative evidence is NOT policy eligibility. seven contacts with zero grant
        # records must read affirmative=0, not 7-of-7.
        rows_out = []
        total_qualified = total_eligible = total_affirmative = total_withdrawn = 0
        for r in conn.execute(
            """SELECT lower(coalesce(l.authority_status,'')) st, count(*) total,
                      sum(case when NOT EXISTS (SELECT 1 FROM recipient_permissions rp
                              WHERE lower(rp.contact)=lower(l.email_address) AND rp.channel='email'
                                AND rp.purpose='recruiting' AND rp.status='withdrawn') then 1 else 0 end) eligible,
                      sum(case when EXISTS (SELECT 1 FROM recipient_permissions rp2
                              WHERE lower(rp2.contact)=lower(l.email_address) AND rp2.channel='email'
                                AND rp2.purpose='recruiting' AND rp2.status='affirmative') then 1 else 0 end) affirmative,
                      sum(case when EXISTS (SELECT 1 FROM recipient_permissions rp3
                              WHERE lower(rp3.contact)=lower(l.email_address) AND rp3.channel='email'
                                AND rp3.purpose='recruiting' AND rp3.status='withdrawn') then 1 else 0 end) withdrawn
               FROM fmcsa.leads l
               WHERE l.has_email=1 AND l.power_units=1 AND l.fit_category IN ('high_confidence','qualified')
               GROUP BY st ORDER BY total DESC"""
        ).fetchall():
            total = int(r["total"] or 0)
            elig = int(r["eligible"] or 0)
            aff = int(r["affirmative"] or 0)
            wd = int(r["withdrawn"] or 0)
            total_qualified += total
            total_eligible += elig
            total_affirmative += aff
            total_withdrawn += wd
            rows_out.append({
                "status": r["st"] or "none", "qualified": total,
                "affirmative_evidence": aff, "withdrawn": wd,
                "unknown_no_record": total - aff - wd,
                "policy_eligible_opt_out": elig,
                "pct_eligible": round(100.0 * elig / total, 2) if total else 0.0,
            })
        projected_daily = 0
        try:
            projected_daily = int(get_setting(conn, "auto_queue_daily") or 0)
        except Exception:
            pass
        days_of_inventory = round(total_eligible / projected_daily, 1) if projected_daily else None
        return {
            "by_status": rows_out,
            "total_qualified": total_qualified,
            # evidence counts — never relabeled
            "total_affirmative_evidence": total_affirmative,
            "total_withdrawn": total_withdrawn,
            "total_unknown_no_record": total_qualified - total_affirmative - total_withdrawn,
            # policy counts under the operating opt-out regime — a separate axis entirely
            "total_permission_eligible": total_eligible,
            "total_policy_eligible_opt_out": total_eligible,
            "projected_daily_intake": projected_daily,
            "days_of_eligible_inventory": days_of_inventory,
            "impact_summary": (f"evidence: {total_affirmative:,} of {total_qualified:,} qualified carriers hold documented "
                               f"affirmative permission; {total_withdrawn:,} withdrawn; "
                               f"{total_qualified - total_affirmative - total_withdrawn:,} have no permission record at all. "
                               f"policy: under the operating opt-out regime {total_eligible:,} are eligible absent a withdrawal. "
                               "eligibility and affirmative evidence are different counts — this preview never conflates them."),
            "policy_note": ("the business operates an opt-out regime by operator decision (dec 22): marketing email does not "
                            "require affirmative consent; withdrawals are permanent hard stops. SMS/calling keep affirmative "
                            "permission gates unchanged. AWS service terms may independently restrict unsolicited bulk mail — "
                            "route-level provider permission is a third, separate check."),
            "read_only": True,
        }
    finally:
        conn.close()


@router.get("/api/volume-diagnostic")
def volume_diagnostic_api(days: int = 7):
    """P1 release-audit diagnostic: read-only volume root-cause report, 7/30/90-day windows."""
    from app.volume_diagnostic import volume_diagnostic
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        days = days if days in (7, 30, 90) else 7
        return volume_diagnostic(conn, days=days)
    finally:
        conn.close()


@router.get("/api/reconciliation")
def reconciliation_api(since: str = "", until: str = ""):
    """Spec 06: operator exceptions view — last 24 hours by default, selectable windows."""
    from app.reconcile import reconcile_window
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        return reconcile_window(conn, since=since, until=until)
    finally:
        conn.close()


@router.post("/api/import/recruiting-csv")
def import_recruiting_csv(payload: dict[str, Any]):
    """Spec 07C: validated CSV import boundary. preview by default — commit only explicit.
    External dependency note: the live datatruck API connector is NOT implemented here;
    no credentials or contract exist. Everything local is testable via this CSV boundary,
    and the connector is documented as unverified in the operator guide."""
    from app.profitability import validate_csv_rows, import_facts
    text = payload.get("csv_text") or ""
    if not text.strip():
        raise HTTPException(status_code=400, detail="csv_text required")
    rows, errors = validate_csv_rows(text)
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        result = import_facts(conn, rows, filename=payload.get("filename") or "", commit=bool(payload.get("commit")))
        result["validation_errors"] = errors[:50]
        return result
    finally:
        conn.close()


@router.get("/api/profitability")
def profitability_api(since: str = "", until: str = "", campaign_id: int = 0, recruiter: str = ""):
    from app.profitability import profitability_report
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        return profitability_report(conn, since=since, until=until,
                                    campaign_id=campaign_id or None, recruiter=recruiter)
    finally:
        conn.close()


@router.get("/api/opportunities")
def list_opportunities(kind: str = "", limit: int = 100, unworked: int = 0):
    conn = connect()
    try:
        try:
            ensure_fmcsa_attached(conn)
        except Exception:
            pass
        where = "WHERE 1=1"
        params: list = []
        if kind:
            where += " AND event_kind=?"
            params.append(kind)
        if unworked:
            where += " AND worked_at=''"
        rows = conn.execute(
            f"""SELECT o.*, l.legal_name, l.phy_state, l.email_address, l.phone
                FROM opportunity_events o LEFT JOIN fmcsa.leads l ON l.dot_number=o.dot_number
                {where} ORDER BY o.observed_at DESC LIMIT ?""",
            params + [min(500, max(1, limit))],
        ).fetchall()
        return {"events": [dict(r) for r in rows], "count": len(rows)}
    finally:
        conn.close()


@router.post("/api/opportunities/scan")
def scan_opportunities_endpoint():
    conn = connect()
    try:
        return scan_opportunities(conn)
    finally:
        conn.close()


@router.post("/api/opportunities/{event_id}/work")
def work_opportunity(event_id: int, payload: dict[str, Any] | None = None):
    conn = connect()
    try:
        payload = payload or {}
        owner = (payload.get("owner") or "").strip()
        notes = (payload.get("notes") or "").strip()
        conn.execute(
            "UPDATE opportunity_events SET worked_at=?, owner=coalesce(nullif(?,''),owner), notes=coalesce(nullif(?,''),notes) WHERE id=?",
            (now_iso(), owner, notes, event_id),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def maybe_auto_queue() -> None:
    now = datetime.utcnow()
    if (now.hour, now.minute) < (12, 30):
        return
    conn = connect()
    refill = False
    try:
        settings = ses_settings(conn)
        today = date.today().isoformat()
        morning_done = (get_setting(conn, "last_auto_queue_date") or "") == today
        if morning_done:
            # intraday capacity-fill refill (operator directive dec 30): the morning intake
            # is typically dispatched within a few hours, after which dispatch idles with
            # capacity spare — production measured zero sends for 3 straight mid-window
            # hours once the queue drained. refill when inventory runs thin; the dynamic
            # controller recomputes spare capacity, rolling weekly budget and the operator
            # ceiling on every pass, so this cannot overfill.
            try:
                last_refill = float(get_setting(conn, "last_auto_queue_refill_epoch") or 0)
            except Exception:
                last_refill = 0.0
            if time.time() - last_refill < 7200:
                return
            try:
                pending = int(conn.execute("SELECT count(*) FROM send_queue WHERE status IN ('pending','processing')").fetchone()[0] or 0)
            except Exception:
                pending = 999  # unmeasurable — never refill blind
            if pending >= 100:
                return  # inventory healthy — refill only when the queue is actually draining
            refill = True
        else:
            refill = False
    finally:
        conn.close()
    if refill:
        try:
            auto_queue_leads("intraday-refill")
        except Exception as exc:
            print(f"AUTOQUEUE REFILL FAILED: {exc}", flush=True)
        # stamp regardless of outcome — the 2h throttle must apply even when supply or
        # eligibility scanning fails, otherwise the loop hot-scans every iteration
        conn3 = connect()
        try:
            conn3.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('last_auto_queue_refill_epoch',?,clockts())", (str(time.time()),))
            conn3.commit()
        finally:
            conn3.close()
        return
    try:
        added = auto_queue_leads()
    except Exception as exc:
        # spec 05: a FAILED run leaves the day open — no guard stamp, so the next scheduler
        # check retries. the failure is already recorded in enrollment_runs with the error.
        print(f"AUTOQUEUE FAILED — day left open for retry: {exc}", flush=True)
        return
    # write the date guard only after a successful run — writing it unconditionally meant a
    # failure silently consumed the whole day with zero retries.
    conn2 = connect()
    try:
        conn2.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('last_auto_queue_date',?,clockts())", (today,))
        conn2.commit()
    finally:
        conn2.close()
    nurture_sweep()
    reengagement_sweep()
    positive_escalation()


@router.post("/api/ses/auto-queue")
def auto_queue_endpoint():
    return {"added": auto_queue_leads()}


def ensure_placement_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS placement_probes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE, sender_account_id INTEGER, sender_email TEXT,
            probe_inbox TEXT, sent_at TEXT, result TEXT DEFAULT 'pending',
            folder TEXT DEFAULT '', checked_at TEXT
        )"""
    )


def send_placement_probe(conn: sqlite3.Connection, settings: dict[str, str]) -> bool:
    """Daily deliverability ground truth: send a probe from the next SES identity (round-robin)
    to our own controlled Gmail inbox; check_placement_probes then reads which folder it landed in."""
    probe_inbox = (get_setting(conn, "placement_probe_inbox") or "stan@truckprovider.com").strip()
    if (get_setting(conn, "placement_probes_enabled") or "1") not in ("1", "true", "on"):
        return False
    today = date.today().isoformat()
    ensure_placement_schema(conn)
    per_day = int(get_setting(conn, "placement_probes_per_day") or 4)
    sent_today = int(conn.execute("SELECT count(*) c FROM placement_probes WHERE substr(sent_at,1,10)=?", (today,)).fetchone()["c"] or 0)
    if sent_today >= per_day:
        return False
    # space probes through the day — the sender loop runs every 15s, without spacing
    # the whole daily batch would fire within a minute of midnight.
    last = conn.execute("SELECT max(sent_at) m FROM placement_probes WHERE substr(sent_at,1,10)=?", (today,)).fetchone()["m"]
    if last:
        try:
            last_dt = datetime.fromisoformat(str(last).replace("Z", ""))
            if (datetime.utcnow() - last_dt).total_seconds() < max(3600, int(20 / max(1, per_day) * 3600)):
                return False
        except Exception:
            pass
    accounts = rows(conn, "SELECT * FROM sender_accounts WHERE enabled=1 AND provider='ses' ORDER BY id")
    if not accounts:
        return False
    total = conn.execute("SELECT count(*) c FROM placement_probes").fetchone()["c"]
    account = accounts[int(total or 0) % len(accounts)]
    token = "pp" + secrets.token_urlsafe(12)
    subject = f"Placement check {token}"
    body = "This is an automated deliverability placement probe. Ignore.\n\nToken: " + token
    # mirror REAL campaign copy — a benign-content probe would overestimate true placement.
    # subject keeps the unique token prefix so IMAP readback can find it; body uses the first
    # active step-1 template verbatim (spintax-rendered) so content filters see the real thing.
    try:
        tmpl = conn.execute(
            "SELECT subject, body FROM templates WHERE channel='email' AND coalesce(active,1)=1 ORDER BY id LIMIT 1"
        ).fetchone()
        if tmpl and (tmpl["body"] or "").strip():
            raw_body = tmpl["body"] or ""
            try:
                raw_body = spintax(raw_body)
            except Exception:
                pass
            sample_fields = {
                "officer_first_name": "Sample", "company_name": "Sample Carrier LLC", "state": "TX",
                "sender_name": "Stan", "sender_postal_address": "3104 Edloe St, Houston TX 77027",
                "unsubscribe_url": "https://portal.truck-provider.com/api/unsub/probe",
            }
            for k, v in sample_fields.items():
                raw_body = raw_body.replace("{{" + k + "}}", v)
            raw_body = re.sub(r"\{\{[a-z_]+\}\}", "", raw_body)  # strip any leftover merge tags
            body = raw_body + "\n\n[probe-token: " + token + "]"
            tsub = (tmpl["subject"] or "").strip()
            subject = (("Placement check " + token + " — ") + tsub)[:180]
    except Exception:
        pass
    try:
        client = mail_client(settings)
        send_email(client, settings, probe_inbox, subject, body, account=dict(account))
    except Exception as exc:
        print(f"PLACEMENT PROBE SEND ERROR: {exc}", flush=True)
        return False
    conn.execute(
        "INSERT INTO placement_probes(token,sender_account_id,sender_email,probe_inbox,sent_at) VALUES(?,?,?,?,?)",
        (token, account["id"], account["sender_email"], probe_inbox, now_iso()),
    )
    conn.commit()
    return True


def check_placement_probes(conn: sqlite3.Connection, settings: dict[str, str]) -> int:
    """IMAP-check the probe inbox for pending probes: INBOX vs Spam folder placement."""
    ensure_placement_schema(conn)
    pending = rows(conn, "SELECT * FROM placement_probes WHERE result='pending' AND sent_at < clockts('-10 minutes') AND sent_at > clockts('-2 days')")
    if not pending:
        # expire very old pending probes
        conn.execute("UPDATE placement_probes SET result='lost', checked_at=? WHERE result='pending' AND sent_at <= clockts('-2 days')", (now_iso(),))
        conn.commit()
        return 0
    # find the gmail account matching probe inbox
    inbox_addrs = {p["probe_inbox"].lower() for p in pending}
    account = None
    for acc in rows(conn, "SELECT * FROM sender_accounts WHERE provider != 'ses' ORDER BY id"):
        if (acc["sender_email"] or "").lower() in inbox_addrs and dec_password(acc["app_password"] or ""):
            account = acc
            break
    if not account:
        return 0
    password = dec_password(account["app_password"] or "").replace(" ", "")
    username = (account["smtp_username"] or account["sender_email"]).strip()
    imap_host = (account["imap_host"] or "").strip() or "imap.gmail.com"
    imap_port = int(account["imap_port"] or 993)
    found = 0
    rescued = 0
    try:
        mailbox = imaplib.IMAP4_SSL(imap_host, imap_port, timeout=45)
        mailbox.login(username, password)
        try:
            folders = {"inbox": "INBOX", "spam": "[Gmail]/Spam"}
            for p in pending:
                for label, folder in folders.items():
                    try:
                        # write mode — rescue actions need to mutate the mailbox
                        mailbox.select(f'"{folder}"', readonly=False)
                        _, data = mailbox.search(None, f'(SUBJECT "Placement check {p["token"]}")')
                        if data and data[0]:
                            conn.execute("UPDATE placement_probes SET result=?, folder=?, checked_at=? WHERE id=?", (label, folder, now_iso(), p["id"]))
                            conn.commit()
                            found += 1
                            msg_nums = data[0].split()
                            # engagement-rescue loop (what paid warmup services do, but free):
                            # gmail treats "not spam" moves, stars and reads as the strongest
                            # positive reputation signals available — and both ends are ours.
                            try:
                                if label == "spam":
                                    moved = False
                                    for num in msg_nums:
                                        try:
                                            typ, _ = mailbox.move(num, "INBOX")
                                            if typ == "OK":
                                                moved = True
                                        except Exception:
                                            break
                                    if not moved:
                                        # fallback for servers without MOVE: copy + delete
                                        for num in msg_nums:
                                            mailbox.copy(num, "INBOX")
                                            mailbox.store(num, "+FLAGS", r"(\Deleted)")
                                        mailbox.expunge()
                                        moved = True
                                    if moved:
                                        rescued += 1
                                        print(f"PLACEMENT RESCUE: probe from {p['sender_email']} pulled out of spam into inbox", flush=True)
                                # engagement signals on the inbox copy: star + read
                                try:
                                    mailbox.select("INBOX", readonly=False)
                                    _, data2 = mailbox.search(None, f'(SUBJECT "Placement check {p["token"]}")')
                                    if data2 and data2[0]:
                                        for num in data2[0].split():
                                            mailbox.store(num, "+FLAGS", r"(\Seen \Flagged)")
                                except Exception:
                                    pass
                            except Exception as rescue_exc:
                                print(f"PLACEMENT RESCUE ERROR: {rescue_exc}", flush=True)
                            if label == "spam":
                                print(f"PLACEMENT ALERT: probe from {p['sender_email']} landed in SPAM", flush=True)
                            break
                    except Exception:
                        continue
        finally:
            try:
                mailbox.logout()
            except Exception:
                pass
    except Exception as exc:
        print(f"PLACEMENT CHECK ERROR: {exc}", flush=True)
    return found


def nightly_sql_sanity(conn: sqlite3.Connection) -> list[str]:
    """Validate critical query paths against the live schema — catches silent breakage
    (like a malformed ORDER BY injection) the same day instead of after a dead week."""
    failures: list[str] = []
    checks = {
        "auto_queue_candidates": """
            SELECT l.dot_number FROM fmcsa.leads l
            WHERE l.has_email=1 AND l.power_units = 1
              AND l.fit_category IN ('high_confidence','qualified')
              AND NOT EXISTS (SELECT 1 FROM outreach_leads ol WHERE ol.dot_number=l.dot_number)
              AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=l.dot_number)
                  AND NOT EXISTS (SELECT 1 FROM sent_messages sme WHERE lower(sme.recipient)=lower(trim(l.email_address)))
            ORDER BY CASE upper(coalesce(l.phy_state,'')) WHEN 'TX' THEN 0.01 ELSE 0 END DESC, l.qualifying_date DESC LIMIT 1
        """,
        "funnel_due": """
            SELECT ol.dot_number FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            WHERE ol.sequence_id IS NOT NULL AND ol.status IN ('queued','follow_up','positive') LIMIT 1
        """,
        "analytics_attribution": """
            SELECT sm.template_id FROM (SELECT dot_number, min(created_at) first_at FROM sent_messages
            WHERE status='sent' AND coalesce(step_order,1)<=1 GROUP BY dot_number) ft
            JOIN sent_messages sm ON sm.dot_number=ft.dot_number AND sm.created_at=ft.first_at LIMIT 1
        """,
    }
    for name, q in checks.items():
        try:
            conn.execute(q).fetchall()
        except Exception as exc:
            failures.append(f"{name}: {exc}")
    return failures


def maybe_nightly_sanity() -> None:
    now = datetime.utcnow()
    if now.hour != 12:  # 4am PT — before the send day starts
        return
    conn = connect()
    try:
        today = date.today().isoformat()
        if (get_setting(conn, "last_sql_sanity_date") or "") == today:
            return
        try:
            ensure_fmcsa_attached(conn)
        except Exception:
            pass
        failures = nightly_sql_sanity(conn)
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('last_sql_sanity_date',?,clockts())", (today,))
        conn.commit()
        if failures:
            settings = ses_settings(conn)
            send_notification(conn, settings, "SQL SANITY FAILURE — critical query broken", "Nightly self-check found broken critical queries:\n\n" + "\n".join(failures) + "\n\nSending or analytics may be silently degraded.")
            print(f"SQL SANITY FAILURES: {failures}", flush=True)
    except Exception:
        pass
    finally:
        conn.close()


def escalate_unworked_positive_replies(conn: sqlite3.Connection, settings: dict[str, str]) -> int:
    """Speed-to-lead enforcement: if a positive reply sits unworked (lead still in positive/replied
    status, and no outbound response of any kind since the reply) for 2+ hours during PT business hours,
    send ONE escalated SMS nudge. Deduped via outreach_events so each reply nags exactly once."""
    try:
        from zoneinfo import ZoneInfo
        hour_pt = datetime.now(ZoneInfo("America/Los_Angeles")).hour
    except Exception:
        hour_pt = 12
    if hour_pt < 7 or hour_pt >= 19:
        return 0
    nudged = 0
    try:
        rows = conn.execute(
            """
            SELECT r.id rid, r.dot_number, r.sender, r.created_at
            FROM replies r JOIN outreach_leads ol ON ol.dot_number=r.dot_number
            WHERE (r.classification LIKE 'positive%')
              AND ol.status IN ('positive','replied')
              AND r.created_at < clockts('-2 hours') AND r.created_at > clockts('-7 days')
              AND NOT EXISTS (
                  SELECT 1 FROM sent_messages sm WHERE sm.dot_number=r.dot_number
                    AND sm.status='sent' AND sm.created_at > r.created_at
              )
            ORDER BY r.created_at DESC LIMIT 20
            """
        ).fetchall()
        for row in rows:
            dot = row["dot_number"]
            rid = row["rid"]
            already = conn.execute(
                "SELECT 1 FROM outreach_events WHERE dot_number=? AND event_type='positive_escalated' AND notes LIKE ? LIMIT 1",
                (dot, f"%reply {rid}%"),
            ).fetchone()
            if already:
                continue
            try:
                cname = dot
                try:
                    cr = conn.execute("SELECT legal_name FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
                    if cr and cr["legal_name"]:
                        cname = cr["legal_name"]
                except Exception:
                    pass
                from app.alerts import send_sms
                send_sms(conn, settings, f"UNWORKED HOT LEAD 2h+: {cname} replied positively and is still waiting. Every hour costs the deal — call now."[:300])
                conn.execute(
                    "INSERT INTO outreach_events(dot_number,event_type,notes,created_at) VALUES(?,?,?,?)",
                    (dot, "positive_escalated", f"2h+ unworked escalation for reply {rid}", now_iso()),
                )
                conn.commit()
                nudged += 1
            except Exception as exc:
                print(f"POSITIVE ESCALATION ERROR: {exc}", flush=True)
    except Exception as exc:
        print(f"POSITIVE ESCALATION SCAN ERROR: {exc}", flush=True)
    return nudged


def maybe_send_digest() -> None:
    now = datetime.utcnow()
    if now.hour != 13:
        return
    conn = connect()
    try:
        settings = ses_settings(conn)
        today = date.today().isoformat()
        if (get_setting(conn, "last_digest_date") or "") == today:
            return
        if send_morning_digest(conn, settings):
            try:
                conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('last_digest_date',?,clockts())", (today,))
                conn.commit()
            except Exception as exc:
                print(f"DIGEST GUARD WRITE FAILED: {exc}", flush=True)
    except Exception:
        pass
    finally:
        conn.close()


def send_notification(conn: sqlite3.Connection, settings: dict[str, str], subject: str, body: str) -> bool:
    target = (settings.get("notify_email") or "stan@truckprovider.com").strip()
    if not target or "@" not in target:
        return False
    try:
        account = conn.execute("SELECT * FROM sender_accounts WHERE enabled=1 AND provider='ses' ORDER BY id LIMIT 1").fetchone()
        account_dict = dict(account) if account else None
        client = mail_client(settings)
        send_email(client, settings, target, subject, body, account=account_dict)
        return True
    except Exception as exc:
        print(f"NOTIFICATION FAILURE — could not send '{subject}' to {target}: {type(exc).__name__}: {exc}", flush=True)
        return False


def send_morning_digest(conn: sqlite3.Connection, settings: dict[str, str]) -> bool:
    _reg_clock(conn)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    row = conn.execute(
        "SELECT count(*) sent, sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened, sum(case when replied_at is not null then 1 else 0 end) replied, sum(case when bounced_at is not null then 1 else 0 end) bounced FROM sent_messages WHERE status='sent' AND substr(created_at,1,10)=?",
        (yesterday,),
    ).fetchone()
    totals = conn.execute("SELECT count(*) c FROM sent_messages WHERE status='sent'").fetchone()["c"]
    queue = conn.execute("SELECT count(*) c FROM send_queue WHERE status='pending'").fetchone()["c"]
    inbound = conn.execute("SELECT count(*) c FROM inbound_leads WHERE substr(created_at,1,10)=?", (yesterday,)).fetchone()["c"]
    inbound_new = conn.execute("SELECT count(*) c FROM inbound_leads WHERE status='new'").fetchone()["c"]
    replies_y = conn.execute("SELECT count(*) c FROM replies WHERE substr(created_at,1,10)=?", (yesterday,)).fetchone()["c"]
    positive_y = conn.execute("SELECT count(*) c FROM replies WHERE classification LIKE 'positive%' AND substr(created_at,1,10)=?", (yesterday,)).fetchone()["c"]
    try:
        accts = rows(conn, "SELECT * FROM sender_accounts WHERE enabled=1")
        eff_cap = sum(effective_daily_cap(dict(a)) for a in accts)
    except Exception:
        eff_cap = 0
    try:
        min_ramp = conn.execute("SELECT min(ramp_start) mr, count(*) c FROM sender_accounts WHERE enabled=1 AND warmup_enabled=1 AND coalesce(ramp_start,'')!=''").fetchone()
        ramp_days = (date.today() - date.fromisoformat(min_ramp["mr"])).days if min_ramp and min_ramp["mr"] else 0
    except Exception:
        ramp_days = 0
    unclassified = conn.execute("SELECT count(*) c FROM replies WHERE coalesce(classification,'')=''").fetchone()["c"]
    complaints = conn.execute("SELECT count(*) c FROM sent_messages WHERE complained_at IS NOT NULL").fetchone()["c"]
    hot_leads_digest = rows(
        conn,
        """SELECT ol.dot_number, l.legal_name, l.phone, count(sm.id) opens
           FROM outreach_leads ol
           JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
           JOIN sent_messages sm ON sm.dot_number=ol.dot_number AND coalesce(sm.bot_open,0)=0 AND sm.opened_at IS NOT NULL
           WHERE ol.status NOT IN ('do_not_contact','signed','active','nurture') AND NOT EXISTS (SELECT 1 FROM replies rp WHERE rp.dot_number=ol.dot_number)
           GROUP BY ol.dot_number ORDER BY opens DESC LIMIT 5""",
    )
    tasks_due = rows(
        conn,
        """SELECT t.note, t.due_date, l.legal_name FROM tasks t
           LEFT JOIN fmcsa.leads l ON l.dot_number=t.dot_number
           WHERE t.done=0 AND coalesce(t.due_date,'')<=substr(clockts(),1,10) ORDER BY t.due_date LIMIT 8""",
    )
    # honest unworked count: responded_at is the durable record of operator action;
    # pipeline status is a lagging proxy that overcounts when leads are worked by phone.
    positive_waiting = conn.execute(
        "SELECT count(*) c FROM replies WHERE classification LIKE 'positive%' AND responded_at IS NULL"
    ).fetchone()["c"]

    domains = conn.execute(
        """
        SELECT lower(substr(sa.sender_email, instr(sa.sender_email,'@')+1)) d,
               count(sm.id) sent,
               sum(case when sm.bounced_at is not null then 1 else 0 end) bnc
        FROM sender_accounts sa LEFT JOIN sent_messages sm ON sm.sender_account_id=sa.id AND sm.status='sent' AND sm.created_at >= clockts('-3 days')
        WHERE sa.provider='ses' GROUP BY d
        """
    ).fetchall()
    sent = int(row["sent"] or 0)
    opened = int(row["opened"] or 0)
    lines = [
        f"Yesterday ({yesterday}):",
        f"  Sent: {sent}",
        f"  Opened: {opened} ({round(100.0*opened/sent,1) if sent else 0}%)",
        f"  Replies detected: {replies_y}" + (f"  ({positive_y} POSITIVE)" if positive_y else ""),
        f"  Bounced: {int(row['bounced'] or 0)}",
        "",
        f"Landing page applications yesterday: {inbound}  (total awaiting response: {inbound_new})",
        f"Replies awaiting classification: {unclassified}",
        f"Spam complaints (hard limit 0.3%): {complaints}",
        "",
        "Domain health (3 days):",
    ]
    for d in domains:
        dsent = int(d["sent"] or 0)
        rate = round(100.0 * int(d["bnc"] or 0) / dsent, 1) if dsent else 0.0
        lines.append(f"  {d['d']}: {dsent} sent, bounce {rate}%")
    if positive_waiting:
        lines += ["", f"!!! {positive_waiting} POSITIVE replies still waiting — call them today, speed wins these deals"]
    try:
        plc = conn.execute("SELECT sum(case when result='inbox' then 1 else 0 end) inbox_n, sum(case when result='spam' then 1 else 0 end) spam_n FROM placement_probes").fetchone()
        pin, psp = int(plc["inbox_n"] or 0), int(plc["spam_n"] or 0)
        if pin + psp > 0:
            rate = round(100.0 * pin / (pin + psp))
            lines += ["", f"Inbox placement (probes): {rate}% — {pin} inbox / {psp} spam" + ("  ⚠ CHECK ANALYTICS, an identity may be burning" if psp and rate < 90 else "")]
    except Exception:
        pass
    try:
        neg_ct = int(conn.execute("SELECT count(*) FROM outreach_leads WHERE status IN ('negotiating','interested')").fetchone()[0] or 0)
        sgn_ct = int(conn.execute("SELECT count(*) FROM outreach_leads WHERE status IN ('signed','active')").fetchone()[0] or 0)
        gross = float(conn.execute("SELECT coalesce(sum(weekly_gross),0) FROM signed_carriers").fetchone()[0] or 0)
        if neg_ct or sgn_ct:
            lines += [f"Pipeline: {neg_ct} negotiating · {sgn_ct} signed/active" + (f" · fleet weekly gross ${gross:,.0f} (your 12% ≈ ${gross*0.12:,.0f}/wk)" if gross else "")]
    except Exception:
        pass
    if tasks_due:
        lines += ["", "Tasks due/overdue:"]
        for t in tasks_due:
            lines.append(f"  • {t['note'][:60]} — {t['legal_name'] or ''} ({t['due_date']})")
    if hot_leads_digest:
        lines += ["", "Warm leads to call today (opened, no reply yet):"]
        for hl in hot_leads_digest:
            lines.append(f"  • {(hl['legal_name'] or '')[:40]} — {hl['phone'] or 'no phone'} — opened {hl['opens']}x")
    try:
        ss = state_engagement_scores(conn)
        if ss:
            top = sorted(ss.items(), key=lambda x: -x[1])[:5]
            lines += ["", "Top engagement states (auto-queue now prioritizes these): " + ", ".join(f"{st}" for st, _ in top)]
    except Exception:
        pass
    try:
        win_rows = conn.execute(
            """SELECT t.name, count(*) sent, sum(case when sm.replied_at is not null then 1 else 0 end) rep
               FROM sent_messages sm JOIN templates t ON t.id=sm.template_id
               WHERE sm.status='sent' GROUP BY sm.template_id HAVING sent >= 80 ORDER BY 1.0*rep/sent DESC LIMIT 2"""
        ).fetchall()
        best = [w for w in win_rows if int(w["rep"] or 0) > 0]
        if best:
            w = best[0]
            lines.append(f"Best template by replies: '{w['name']}' — {round(100.0*int(w['rep'])/int(w['sent']),1)}% reply rate over {w['sent']} sends")
    except Exception:
        pass
    # operations health (spec phase 7/15 in the digest): yesterday's enrollment run state
    # + anything currently restricting volume — the operator reads this before opening the portal.
    try:
        run = conn.execute("SELECT state, enrolled, error, started_at FROM enrollment_runs ORDER BY id DESC LIMIT 1").fetchone()
        if run:
            lines += ["", f"Last enrollment run: {run['state']} — {run['enrolled'] or 0} leads" + (f" — ERROR: {(run['error'] or '')[:80]}" if run['state'] == 'FAILED' else "")]
    except Exception:
        pass
    try:
        holds = rows(conn, "SELECT key, value FROM settings WHERE key LIKE 'status_hold_%' AND key NOT LIKE 'status_hold_cleared%' AND coalesce(value,'')!=''")
        if holds:
            lines.append("ACTIVE reputation holds: " + ", ".join(h["key"].replace("status_hold_", "") for h in holds) + " — intake restricted until cleared")
    except Exception:
        pass
    try:
        werr = int(conn.execute("SELECT count(*) FROM worker_errors WHERE created_at >= clockts('-1 day')").fetchone()[0] or 0)
        if werr:
            lines.append(f"Worker errors last 24h: {werr} — check the portal why-low panel")
    except Exception:
        pass
    lines += [
        "",
        f"All-time sent: {totals} · queue pending: {queue}",
        f"Capacity: {sent}/{eff_cap} used ({round(100.0*sent/eff_cap) if eff_cap else 0}%) · warmup day {ramp_days} — caps keep rising automatically",
        "",
        "Portal: https://portal.truck-provider.com",
    ]
    return send_notification(conn, settings, f"FMCSA daily digest — {yesterday}", "\n".join(lines))



def apply_behavior_tags(conn) -> int:
    """GHL-style smart lists: auto-tag leads by engagement so segments/broadcasts can target behavior."""
    changed = 0
    try:
        def merge_tag(dot: str, tag: str) -> bool:
            row = conn.execute("SELECT tags FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
            if not row:
                return False
            existing = (row["tags"] or "").strip()
            parts = [t.strip() for t in existing.split(",") if t.strip()]
            if tag in parts:
                return False
            parts.append(tag)
            conn.execute("UPDATE outreach_leads SET tags=?,updated_at=? WHERE dot_number=?", (",".join(parts), now_iso(), dot))
            return True

        for r in conn.execute(
            "SELECT dot_number, count(*) c FROM sent_messages WHERE opened_at IS NOT NULL AND coalesce(bot_open,0)=0 GROUP BY dot_number"
        ).fetchall():
            tag = "engaged" if int(r["c"]) >= 2 else "warm"
            if merge_tag(r["dot_number"], tag):
                changed += 1
        for r in conn.execute("SELECT DISTINCT dot_number FROM sent_messages WHERE clicked_at IS NOT NULL AND coalesce(bot_click,0)=0").fetchall():
            if merge_tag(r["dot_number"], "clicked"):
                changed += 1
        for r in conn.execute("SELECT DISTINCT dot_number FROM replies").fetchall():
            if merge_tag(r["dot_number"], "replied"):
                changed += 1
        if changed:
            conn.commit()
    except Exception:
        pass
    return changed




def generate_first_lines(conn, batch: int = 8) -> int:
    """Disabled: LLM first-lines produced flattery/fake-familiarity slop ("just checking in", "I'm impressed") that hurts cold-email trust. The deterministic status_aware_first_line fallback is factual and better. Returns 0 so the scheduler call is a no-op."""
    return 0
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    try:
        leads = conn.execute(
            """
            SELECT ol.dot_number, l.legal_name, l.company_officer, l.phy_state, l.power_units, l.qualifying_date
            FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            WHERE coalesce(ol.ai_first_line,'')='' AND ol.status IN ('queued','follow_up')
            ORDER BY ol.created_at LIMIT ?
            """,
            (batch,),
        ).fetchall()
    except Exception:
        return 0
    if not leads:
        return 0
    import urllib.request
    generated = 0
    for lead in leads:
        officer = (lead["company_officer"] or "").strip()
        first = officer.split()[0].capitalize() if officer else "there"
        company = (lead["legal_name"] or "your company").strip()
        state = (lead["phy_state"] or "").strip()
        def smart_case(s: str) -> str:
            s = (s or "").strip()
            if s.isupper() or s.islower():
                return " ".join(w.upper() if w.lower() in ("llc", "inc", "usa", "us") else w.capitalize() for w in s.split())
            return s
        company = smart_case(company)
        first = smart_case(first)
        prompt = (
            f"Write ONE short opening line (12-18 words max) for a cold email to {first}, who runs {company}, "
            f"a brand-new single-truck carrier in {state or 'the US'}. It should reference their fresh authority or state naturally, "
            f"sound like a real person noticing them — not congratulations, not flattery, no questions. "
            f"Examples of the right tone: 'Noticed {company} just went active in {state} — still early days.' "
            f"Output ONLY the line itself, nothing else."
        )
        try:
            line = llm_generate(conn, prompt, temperature=0.7, num_predict=60).strip().strip('"').strip()
            line = line.split(chr(10))[0].strip()
            bad_tells = ["great start", "keep it rolling", "congratul", "!", "what's the story", "as an ai", "checking in—"]
            if line and len(line) > 15 and len(line) < 160 and "{" not in line and not any(t in line.lower() for t in bad_tells):
                conn.execute("UPDATE outreach_leads SET ai_first_line=? WHERE dot_number=?", (line, lead["dot_number"]))
                generated += 1
        except Exception:
            continue
    if generated:
        conn.commit()
    return generated


_last_score_run = 0.0


def pregenerate_reply_drafts(conn, batch: int = 3) -> int:
    """Pre-generate AI drafts for fresh replies so the AI-draft button is instant."""
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(replies)").fetchall()]
        if "drafted_reply" not in cols:
            return 0
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    try:
        rows = conn.execute(
            "SELECT id, dot_number, coalesce(body,'') body, coalesce(snippet,'') snippet FROM replies WHERE coalesce(drafted_reply,'')='' AND coalesce(classification,'') NOT IN ('negative','negative-auto','not_interested') ORDER BY id DESC LIMIT ?",
            (batch,),
        ).fetchall()
    except Exception:
        return 0
    made = 0
    for rep in rows:
        try:
            lead = conn.execute("SELECT legal_name company_name, phy_state state FROM fmcsa.leads WHERE dot_number=?", (rep["dot_number"],)).fetchone()
            draft = llm_draft_reply(
                conn,
                rep["body"] or rep["snippet"],
                (lead["company_name"] if lead else "") or "",
                (lead["state"] if lead else "") or "",
                "",
            )
            if draft:
                conn.execute("UPDATE replies SET drafted_reply=? WHERE id=?", (draft, rep["id"]))
                made += 1
        except Exception:
            continue
    if made:
        conn.commit()
    return made


def compute_lead_scores(conn) -> int:
    """HubSpot-style lead scoring 0-100: engagement-weighted with fit bonus. Throttled to every 10 min."""
    global _last_score_run
    if time.time() - _last_score_run < 600:
        return 0
    _last_score_run = time.time()
    changed = 0
    try:
        ensure_fmcsa_attached(conn)
    except Exception:
        pass
    try:
        leads = conn.execute("SELECT dot_number, status, score FROM outreach_leads").fetchall()
        for lead in leads:
            dot = lead["dot_number"]
            eng = conn.execute(
                "SELECT count(*) human_opens, coalesce(sum(open_count),0) total_opens, coalesce(sum(click_count),0) clicks FROM sent_messages WHERE dot_number=? AND coalesce(bot_open,0)=0 AND opened_at IS NOT NULL",
                (dot,),
            ).fetchone()
            clicks_row = conn.execute(
                "SELECT coalesce(sum(click_count),0) c FROM sent_messages WHERE dot_number=? AND coalesce(bot_click,0)=0", (dot,)
            ).fetchone()
            replies = conn.execute("SELECT classification FROM replies WHERE dot_number=?", (dot,)).fetchall()
            fit = conn.execute("SELECT power_units, authority_status, authority_grant_date, email_address FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
            # approved weights: reply-driven; opens near-zero (bot noise); recency multiplier on engagement
            classifications = [r["classification"] for r in replies]
            engagement = 0
            if any(c.startswith("positive") for c in classifications):
                engagement += 50
            elif classifications:
                engagement += 25
            clicks = int((clicks_row["c"] if clicks_row else 0) or 0)
            engagement += min(clicks * 30, 30)
            opens = int(eng["human_opens"] or 0) if eng else 0
            engagement += min(opens * 2, 6)
            # recency of last engagement decays intent: <7d x1.0, <30d x0.5, older x0.2
            mult = 1.0
            if engagement > 0:
                last = conn.execute(
                    "SELECT max(coalesce(replied_at,''), coalesce(clicked_at,''), coalesce(opened_at,'')) latest FROM sent_messages WHERE dot_number=? AND coalesce(bot_open,0)=0 AND coalesce(bot_click,0)=0",
                    (dot,),
                ).fetchone()
                latest = (last["latest"] if last else "") or ""
                days = 999
                if latest:
                    try:
                        from datetime import datetime as _dt
                        ed = _dt.fromisoformat(str(latest).replace("Z", "").split(".")[0])
                        days = (_dt.utcnow() - ed).days
                    except Exception:
                        days = 999
                mult = 1.0 if days < 7 else (0.5 if days < 30 else 0.2)
            score = int(round(engagement * mult))
            if fit:
                try:
                    pu = int(fit["power_units"] or 0)
                    ast = ""
                    try:
                        ast = (fit["authority_status"] or "").lower()
                    except Exception:
                        ast = ""
                    has_email = bool((fit["email_address"] or "").strip())
                    if ast == "active" and 1 <= pu <= 5 and has_email:
                        score += 10
                    elif ast == "pending":
                        score += 5
                except Exception:
                    pass
            if any(c in ("not_interested", "negative") for c in classifications) or any("out_of_office" in c or c == "ooo" for c in classifications):
                score -= 10
            if lead["status"] in ("not_interested", "do_not_contact", "bounced", "unsubscribed"):
                score = 0
            score = min(100, max(0, score))
            if int(lead["score"] or 0) != score:
                conn.execute("UPDATE outreach_leads SET score=? WHERE dot_number=?", (score, dot))
                changed += 1
        if changed:
            conn.commit()
    except Exception as exc:
        print(f"lead scoring error: {exc}", flush=True)
    return changed


def check_send_stall(conn, settings: dict[str, str]) -> None:
    """Alert once per day if sends have stalled during the sending window while work is pending."""
    _reg_clock(conn)
    try:
        if not send_window_open(settings):
            return
        last_alert = get_setting(conn, "stall_alert_date") or ""
        today = now_iso()[:10]
        if last_alert == today:
            return
        row = conn.execute("SELECT max(created_at) last_sent FROM sent_messages WHERE status='sent'").fetchone()
        last_sent = row["last_sent"] if row else None
        due = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending' AND scheduled_at<=?", (now_iso(),)).fetchone()[0]
        if not due:
            return
        stalled = True
        if last_sent:
            try:
                from datetime import datetime as dt
                last_dt = dt.fromisoformat(str(last_sent).replace("Z", ""))
                age_h = (dt.utcnow() - last_dt).total_seconds() / 3600
                stalled = age_h > 2
            except Exception:
                stalled = True
        if stalled:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('stall_alert_date',?,clockts())", (today,)
            )
            conn.commit()
            send_notification(
                conn, settings,
                "ALERT: sending appears stalled",
                f"No emails sent in 2+ hours during the sending window, but {due} emails are due in the queue.\n\n"
                f"Last successful send: {last_sent or 'never'}\n\n"
                "Check the portal's Email sending tab for errors — common causes: SES throttle, sender account issues, or service crash.\n"
                "Portal: https://portal.truck-provider.com",
            )
    except Exception:
        pass


async def staggered_sender_loop() -> None:
    global _last_imap_poll, _last_auto_fill

    def _log_worker_error(task: str, exc: BaseException) -> None:
        try:
            conn = connect()
            try:
                record_worker_error(conn, task, exc)
            finally:
                conn.close()
        except Exception:
            pass
        print(f"WORKER ERROR [{task}]: {type(exc).__name__}: {str(exc)[:200]}", flush=True)

    while True:
        # operator directive (jan 1): missed hours redistribute into the remaining window —
        # scale enqueue + dispatch batches by the intraday pace deficit so the full daily
        # capacity goes out even when the morning stalls. scale is 1.0 on-pace, up to 4x.
        try:
            def _pace():
                c = connect()
                try:
                    return intraday_pace_state(c, ses_settings(c))
                finally:
                    c.close()
            _pace_state = await asyncio.to_thread(_pace)
        except Exception as exc:
            _log_worker_error("intraday_pace_state", exc)
            _pace_state = {"scale": 1.0}
        _pscale = max(1.0, min(4.0, float((_pace_state or {}).get("scale") or 1.0)))
        try:
            await asyncio.to_thread(enqueue_due_funnel_steps, int(round(12 * _pscale)))
        except Exception as exc:
            _log_worker_error("enqueue_due_funnel_steps", exc)
        try:
            await asyncio.to_thread(enqueue_due_enrollment_steps, int(round(40 * _pscale)))
        except Exception as exc:
            _log_worker_error("enqueue_due_enrollment_steps", exc)
        try:
            def _consult_sweep():
                conn = connect()
                try:
                    from app.consultations import sweep_consultation_reminders
                    return sweep_consultation_reminders(conn)
                finally:
                    conn.close()
            await asyncio.to_thread(_consult_sweep)
        except Exception as exc:
            _log_worker_error("consultation_reminder_sweep", exc)
        try:
            await asyncio.to_thread(recover_orphaned_processing)
        except Exception as exc:
            _log_worker_error("recover_orphaned_processing", exc)
        try:
            await asyncio.to_thread(process_send_queue, int(round(12 * _pscale)))
        except Exception as exc:
            _log_worker_error("process_send_queue", exc)
        if time.time() - _last_imap_poll > 60:
            _last_imap_poll = time.time()
            try:
                await asyncio.to_thread(imap_poll_once)
            except Exception as exc:
                _log_worker_error("imap_poll_once", exc)
            try:
                await asyncio.to_thread(poll_sqs_background)
            except Exception as exc:
                _log_worker_error("poll_sqs_background", exc)
            try:
                try:
                    def _sim_stale():
                        c2 = connect()
                        try:
                            r = c2.execute("SELECT value FROM settings WHERE key='allocation_simulator_cache'").fetchone()
                            if not r or not r["value"]:
                                return True
                            return (time.time() - float(json.loads(r["value"]).get("computed_epoch", 0))) > 1500
                        except Exception:
                            return False
                        finally:
                            c2.close()
                    if _sim_stale():
                        await asyncio.to_thread(refresh_simulator_cache)
                except Exception as exc:
                    _log_worker_error("simulator_cache_warm", exc)
                await asyncio.to_thread(poll_s3_inbound_background)
            except Exception as exc:
                _log_worker_error("poll_s3_inbound_background", exc)
            try:
                await asyncio.to_thread(maybe_send_digest)
            except Exception as exc:
                _log_worker_error("maybe_send_digest", exc)
            try:
                await asyncio.to_thread(maybe_nightly_sanity)
            except Exception as exc:
                _log_worker_error("maybe_nightly_sanity", exc)
            try:
                def _deliv():
                    c = connect()
                    try:
                        maybe_deliverability_checks(c)
                    finally:
                        c.close()
                await asyncio.to_thread(_deliv)
            except Exception as exc:
                _log_worker_error("maybe_deliverability_checks", exc)
            try:
                def _probes():
                    c = connect()
                    try:
                        s = ses_settings(c)
                        send_placement_probe(c, s)
                        check_placement_probes(c, s)
                    finally:
                        c.close()
                await asyncio.to_thread(_probes)
            except Exception:
                pass
            if time.time() - _last_auto_fill > 3600:
                _last_auto_fill = time.time()
                try:
                    # stan's spec: pipelines auto-fill based on sending capability — the manual
                    # button exists for immediacy, but no human should have to remember it.
                    def _auto_fill():
                        from app.workspace_api import auto_fill_due_campaigns
                        return auto_fill_due_campaigns()
                    await asyncio.to_thread(_auto_fill)
                except Exception as exc:
                    _log_worker_error("auto_fill_campaigns", exc)
            try:
                def _escalate():
                    c = connect()
                    try:
                        escalate_unworked_positive_replies(c, ses_settings(c))
                    finally:
                        c.close()
                await asyncio.to_thread(_escalate)
            except Exception:
                pass
            try:
                def _obs():
                    c = connect()
                    try:
                        observability_sweep(c)
                    finally:
                        c.close()
                await asyncio.to_thread(_obs)
            except Exception as exc:
                _log_worker_error("observability_sweep", exc)
            try:
                await asyncio.to_thread(maybe_check_blacklists)
            except Exception:
                pass
            try:
                await asyncio.to_thread(maybe_auto_queue)
            except Exception:
                pass
            try:
                await asyncio.to_thread(maybe_scan_opportunities)
            except Exception:
                pass
            try:
                await asyncio.to_thread(maybe_status_sweep)
            except Exception:
                pass
            try:
                await asyncio.to_thread(maybe_evaluate_alerts)
            except Exception:
                pass
            try:
                def _stall():
                    c = connect()
                    try:
                        check_send_stall(c, ses_settings(c))
                    finally:
                        c.close()
                await asyncio.to_thread(_stall)
            except Exception:
                pass
            try:
                def _tags():
                    c = connect()
                    try:
                        apply_behavior_tags(c)
                        compute_lead_scores(c)
                        generate_first_lines(c)
                        pregenerate_reply_drafts(c)
                    finally:
                        c.close()
                await asyncio.to_thread(_tags)
            except Exception:
                pass
        await asyncio.sleep(15)


_last_status_sweep = 0.0


def maybe_status_sweep() -> None:
    global _last_status_sweep
    if time.time() - _last_status_sweep < 3600:
        return
    _last_status_sweep = time.time()
    status_change_funnel_sweep()


def status_change_funnel_sweep() -> int:
    """If switch_funnel_on_status_change is on, move enrolled leads whose authority status changed
    into the funnel mapped for their new status (from step 1). Always records the change event."""
    conn = connect()
    moved = 0
    try:
        if not os.path.exists(_fmcsa_path_str()):
            return 0
        ensure_fmcsa_attached(conn)
        tbl = conn.execute("SELECT name FROM fmcsa.sqlite_master WHERE type='table' AND name='status_history'").fetchone()
        if not tbl:
            return 0
        switch_on = get_setting(conn, "switch_funnel_on_status_change", "0") in ("1", "true", "yes", "on")
        rows_out = conn.execute(
            """SELECT sh.dot_number, sh.new_value, sh.changed_at, ol.sequence_id FROM fmcsa.status_history sh
               JOIN outreach_leads ol ON ol.dot_number = sh.dot_number
               WHERE sh.field='authority_status' AND sh.changed_at >= clockts('-2 days')
                 AND ol.status NOT IN ('signed','active','not_interested','do_not_contact','closed')
               ORDER BY sh.changed_at DESC LIMIT 500"""
        ).fetchall()
        ts = now_iso()
        seen = set()
        for r in rows_out:
            dot = r["dot_number"]
            if dot in seen:
                continue
            seen.add(dot)
            new_key = _status_key(r["new_value"])
            note_val = f"authority status -> {r['new_value'] or '(blank)'}"
            already = conn.execute(
                "SELECT 1 FROM outreach_events WHERE dot_number=? AND event_type='authority_status_changed' AND notes=? LIMIT 1",
                (dot, note_val),
            ).fetchone()
            if already:
                continue
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                (dot, "authority_status_changed", "email", note_val, ts),
            )
            if not switch_on:
                continue
            mapped = (get_setting(conn, "seq_for_status_" + new_key) or "").strip()
            if not mapped.isdigit():
                continue
            sid = int(mapped)
            if int(r["sequence_id"] or 0) == sid:
                continue
            seq = conn.execute("SELECT id FROM sequences WHERE id=? AND active=1", (sid,)).fetchone()
            if not seq:
                continue
            # restart the clock: step-1 delay is relative to the SWITCH moment — keeping a
            # nurture-parked next_follow_up (45d out) would defer a restart funnel's first
            # touch by weeks after the authority event that triggered it.
            conn.execute("UPDATE outreach_leads SET sequence_id=?, current_step=0, next_follow_up=?, updated_at=? WHERE dot_number=?", (sid, ts[:10], ts, dot))
            conn.execute("UPDATE send_queue SET status='cancelled',error='funnel switch on status change',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,channel,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?)",
                (dot, "funnel_switched", "email", sid, f"moved to funnel {sid} after status -> {new_key}", ts),
            )
            moved += 1
        conn.commit()
    except Exception as exc:
        print(f"STATUS CHANGE SWEEP ERROR: {exc}", flush=True)
    finally:
        conn.close()
    return moved


def start_staggered_sender(app) -> None:
    if os.environ.get("ENABLE_STAGGERED_SENDER") != "1":
        return
    if getattr(app.state, "staggered_sender_task", None):
        return
    conn = connect()
    try:
        # release audit 1: startup recovery uses the SAME policy as lease-expiry recovery —
        # rows with unfinished attempt evidence quarantine as uncertain instead of requeueing
        # into a possible duplicate handoff.
        recover_orphaned_processing(conn)
    finally:
        conn.close()
    app.state.staggered_sender_task = asyncio.create_task(staggered_sender_loop())


@router.post("/api/ses/process-queue")
def process_send_queue_endpoint(payload: dict[str, Any] | None = None):
    return process_send_queue(int((payload or {}).get("limit") or 1))


@router.post("/api/ses/poll-inbox")
def poll_inbox_endpoint():
    return imap_poll_once()


def perform_unsubscribe(token: str, kind: str = "confirmed") -> str:
    """Retry wrapper: an opt-out is a compliance-critical write and must survive transient
    database lock contention. Production incident Dec 29: during morning send-batch write
    pressure, unsubscribe POSTs failed with 'database is locked' after the 15s busy timeout
    and nothing was recorded. The whole transaction is atomic and idempotent (INSERT OR
    IGNORE throughout), so retrying the unit of work on a fresh connection is safe; a
    mid-transaction lock failure leaves no partial state behind."""
    delay = 0.5
    for attempt in range(4):
        try:
            return _perform_unsubscribe_once(token, kind)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == 3:
                raise
            print(f"UNSUB RETRY: database locked on attempt {attempt + 1}, retrying in {delay}s", flush=True)
            time.sleep(delay)
            delay *= 3
    return ""  # unreachable — loop either returns or raises


def _perform_unsubscribe_once(token: str, kind: str = "confirmed") -> str:
    """Suppress the individual recipient only. Stan's Dec 22 decision point 10: an individual
    unsubscribe ordinarily suppresses the individual recipient — never the whole domain.
    Intentional organization-wide opt-outs are preserved as existing records; nothing here
    removes or adds domain rows. Idempotent by INSERT OR IGNORE inside suppress_email.
    kind: confirmed (human button) | mailbox_provider (RFC 8058 one-click) | internal.
    The token is never written to any event or log record."""
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        match = conn.execute("SELECT * FROM sent_messages WHERE tracking_token=? ORDER BY id DESC LIMIT 1", (token,)).fetchone()
        if not match:
            return ""
        email = match["recipient"]
        ts = now_iso()
        # round-5 A4: record the unsubscribe as an idempotent, attributed event BEFORE any
        # other mutation — linked to the original message, the sending identity, mailbox and
        # domain as they were at send time (sender_account_id is immutable on sent_messages;
        # the mailbox/domain strings are resolved from the still-existing account row — see
        # the matrix for the documented approximation when an account is later deleted).
        # UNIQUE(sent_message_id) makes repeat POSTs / repeated provider posts count once.
        # a hard bounce, a complaint or a bare link visit never creates this record.
        try:
            _ensure_unsubscribe_events(conn)
            _sacct = None
            try:
                if match["sender_account_id"]:
                    _sacct = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (match["sender_account_id"],)).fetchone()
            except Exception:
                _sacct = None
            _semail = ((_sacct["sender_email"] if _sacct else "") or "")
            _sdom = _semail.split("@")[-1].lower() if "@" in _semail else ""
            _camp = None
            try:
                _camp = match["campaign_id"]
            except Exception:
                _camp = None
            conn.execute(
                """INSERT OR IGNORE INTO unsubscribe_events
                   (sent_message_id,recipient,dot_number,sender_account_id,sender_email,sender_domain,campaign_id,kind,source,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (match["id"], email, match["dot_number"] or "", match["sender_account_id"],
                 _semail, _sdom, _camp, kind, "human_link" if kind == "confirmed" else kind, ts),
            )
        except Exception as _ue_exc:
            print("UNSUB EVENT RECORD ERROR: %s" % _ue_exc, flush=True)
        suppress_email(conn, email, "unsubscribed")
        permission_withdraw(conn, email, "email", "unsubscribe " + kind)
        conn.execute("UPDATE send_queue SET status='cancelled',error='unsubscribed',updated_at=? WHERE lower(recipient)=lower(?) AND status='pending'", (ts, email))
        conn.execute(
            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
            (match["dot_number"] or "", "unsub_" + kind, "email", email + " suppressed (" + kind + ")", ts),
        )
        conn.commit()
        return email
    finally:
        conn.close()


def record_unsub_link_visit(token: str) -> None:
    """Point 9: a GET/HEAD on the link is tracked as a link visit — never as an unsubscribe,
    never with the token. Used to measure scanner-vs-human behavior without mutating state."""
    conn = connect()
    try:
        match = conn.execute("SELECT recipient, dot_number FROM sent_messages WHERE tracking_token=? ORDER BY id DESC LIMIT 1", (token,)).fetchone()
        if match:
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                (match["dot_number"] or "", "unsub_link_visit", "email", (match["recipient"] or "") + " visited unsubscribe page", now_iso()),
            )
            conn.commit()
    finally:
        conn.close()


def workspace_brand_for_token(conn, token: str) -> dict:
    """B3: resolve the brand that owns an unsubscribe link from the ORIGINAL MESSAGE's
    sending identity — sender account -> workspace -> brand config. legacy rows without
    workspace attribution belong to Truck Provider (legacy content ownership is explicit
    in the master prompt). never guesses a foreign brand for an unresolvable token."""
    brand = {"name": "Truck Provider", "logo_top": "Truck", "logo_bottom": "Provider", "color": "#4f46e5"}
    try:
        row = conn.execute(
            """SELECT sa.workspace_id FROM sent_messages sm
               JOIN sender_accounts sa ON sa.id = sm.sender_account_id
               WHERE sm.tracking_token=? ORDER BY sm.id DESC LIMIT 1""",
            (token,),
        ).fetchone()
        if row and row["workspace_id"]:
            ws_row = conn.execute("SELECT brand_label, name, visual_color, settings_json FROM workspaces WHERE id=?", (row["workspace_id"],)).fetchone()
            if ws_row:
                label = (ws_row["brand_label"] or ws_row["name"] or "").strip()
                if label:
                    parts = label.split(" ", 1)
                    brand = {"name": label,
                             "logo_top": parts[0],
                             "logo_bottom": parts[1] if len(parts) > 1 else "",
                             "color": ws_row["visual_color"] or "#4f46e5"}
    except Exception:
        pass
    return brand


LEGACY_BRAND = {"name": "Truck Provider", "logo_top": "Truck", "logo_bottom": "Provider", "color": "#4f46e5"}


def render_unsub_pages(brand: dict) -> tuple:
    name = brand.get("name") or "Truck Provider"
    top = brand.get("logo_top") or name
    bottom = brand.get("logo_bottom") or ""
    color = brand.get("color") or "#4f46e5"
    confirm = UNSUB_CONFIRM_PAGE_TEMPLATE.replace("{brand_name}", name).replace("{logo_top}", top).replace("{logo_bottom}", bottom).replace("{brand_color}", color)
    done = UNSUB_PAGE_TEMPLATE.replace("{brand_name}", name).replace("{logo_top}", top).replace("{logo_bottom}", bottom).replace("{brand_color}", color)
    return confirm, done



UNSUB_CONFIRM_PAGE_TEMPLATE = """<!doctype html><html><head><title>Unsubscribe — {brand_name}</title><meta name="viewport" content="width=device-width,initial-scale=1"><style>
body{font-family:Inter,-apple-system,'Segoe UI',sans-serif;display:flex;align-items:center;justify-content:center;min-height:90vh;margin:0;background:linear-gradient(135deg,#0f1c2e,#1e293b);}
.card{background:#fff;padding:40px 44px;border-radius:16px;box-shadow:0 24px 60px rgba(0,0,0,.3);max-width:440px;text-align:center;}
.logo{font-weight:900;font-size:20px;letter-spacing:-.02em;color:#0f1c2e;margin-bottom:6px;}
.logo span{color:{brand_color};}
h2{margin:18px 0 8px;color:#0f1c2e;font-size:22px;letter-spacing:-.02em;}
p{color:#64748b;font-size:14px;line-height:1.6;margin:0 0 18px;}
.btn{display:inline-block;background:#dc2626;color:#fff;border:0;border-radius:10px;padding:13px 34px;font-size:16px;font-weight:700;cursor:pointer;text-decoration:none;}
.btn:hover{background:#b91c1c;}
.foot{margin-top:22px;font-size:11.5px;color:#94a3b8;}
</style></head><body><div class="card"><div class="logo">{logo_top}<span>{logo_bottom}</span></div><h2>Unsubscribe?</h2><p>Confirm below and this address will immediately stop receiving our emails. One click, no login, nothing else.</p><form method="post" action="/api/unsub/{token}"><button class="btn" type="submit">Unsubscribe</button></form><div class="foot">Mailbox-provider one-click unsubscribe keeps working automatically without this page.</div></div></body></html>"""


UNSUB_PAGE_TEMPLATE = """<!doctype html><html><head><title>Unsubscribed — {brand_name}</title><meta name="viewport" content="width=device-width,initial-scale=1"><style>
body{font-family:Inter,-apple-system,'Segoe UI',sans-serif;display:flex;align-items:center;justify-content:center;min-height:90vh;margin:0;background:linear-gradient(135deg,#0f1c2e,#1e293b);}
.card{background:#fff;padding:40px 44px;border-radius:16px;box-shadow:0 24px 60px rgba(0,0,0,.3);max-width:440px;text-align:center;}
.logo{font-weight:900;font-size:20px;letter-spacing:-.02em;color:#0f1c2e;margin-bottom:6px;}
.logo span{color:{brand_color};}
h2{margin:18px 0 8px;color:#0f1c2e;font-size:22px;letter-spacing:-.02em;}
p{color:#64748b;font-size:14px;line-height:1.6;margin:0;}
.check{width:52px;height:52px;border-radius:50%;background:#ecfdf5;display:flex;align-items:center;justify-content:center;margin:0 auto;font-size:26px;color:#059669;}
.foot{margin-top:22px;font-size:11.5px;color:#94a3b8;}
</style></head><body><div class="card"><div class="logo">{logo_top}<span>{logo_bottom}</span></div><div class="check">&#10003;</div><h2>You've been unsubscribed</h2><p>{message}</p><div class="foot">You won't receive further emails from us. If this was a mistake, just reply to any previous email.</div></div></body></html>"""


# legacy pre-rendered pages — the fallback when brand resolution itself is unavailable,
# and the canonical Truck Provider rendering for legacy-owned content.
UNSUB_CONFIRM_PAGE = UNSUB_CONFIRM_PAGE_TEMPLATE.replace("{brand_name}", "Truck Provider").replace("{logo_top}", "Truck").replace("{logo_bottom}", "Provider").replace("{brand_color}", "#4f46e5")
UNSUB_PAGE = UNSUB_PAGE_TEMPLATE.replace("{brand_name}", "Truck Provider").replace("{logo_top}", "Truck").replace("{logo_bottom}", "Provider").replace("{brand_color}", "#4f46e5")


@router.get("/api/unsub/{token}", response_class=HTMLResponse)
def unsubscribe_get(token: str):
    # Stan's Dec 22 decision (supersedes Dec 11): GET/HEAD never change subscription state —
    # scanner bots must not unsubscribe real carriers. The human sees one button; the POST
    # below (human confirm or RFC 8058 one-click) is the only mutation path.
    conn = connect()
    try:
        valid = conn.execute("SELECT 1 FROM sent_messages WHERE tracking_token=? LIMIT 1", (token,)).fetchone()
    finally:
        conn.close()
    if valid:
        record_unsub_link_visit(token)
        conn2 = connect()
        try:
            brand = workspace_brand_for_token(conn2, token)
        finally:
            conn2.close()
        try:
            confirm_page, _done = render_unsub_pages(brand)
        except Exception:
            confirm_page = UNSUB_CONFIRM_PAGE  # brand rendering failed — legacy page still renders
        return HTMLResponse(confirm_page.replace("{token}", token))
    return HTMLResponse(UNSUB_PAGE.replace("{message}", "This unsubscribe link is invalid or has already been used."))


def _unsub_kind_from_body(raw: bytes) -> str:
    try:
        body = raw.decode("utf-8", "ignore")
        if "List-Unsubscribe=One-Click" in body or "List-Unsubscribe%3DOne-Click" in body:
            return "mailbox_provider"
    except Exception:
        pass
    return "confirmed"


@router.post("/api/unsub/{token}", response_class=HTMLResponse)
def unsubscribe_post(token: str, list_unsubscribe: str = Form(default="", alias="List-Unsubscribe")):
    # RFC 8058: mailbox providers post form field "List-Unsubscribe=One-Click" — processed
    # directly, no confirmation or redirect, tracked separately from human confirmations.
    # sync by design: direct handler-level invocation (tests, internal callers) must work.
    lu = list_unsubscribe if isinstance(list_unsubscribe, str) else ""
    kind = "mailbox_provider" if "One-Click" in lu else "confirmed"
    email = perform_unsubscribe(token, kind=kind)
    conn3 = connect()
    try:
        brand = workspace_brand_for_token(conn3, token) if email else LEGACY_BRAND
    finally:
        conn3.close()
    try:
        _c, done_page = render_unsub_pages(brand)
    except Exception:
        done_page = UNSUB_PAGE
    if email:
        return HTMLResponse(done_page.replace("{message}", "The address associated with this link will no longer receive emails from us."))
    return HTMLResponse(done_page.replace("{message}", "This unsubscribe link is invalid or has already been used."))


@router.get("/api/ses/sender-accounts")
def list_sender_accounts(workspace: str = ""):
    conn = connect()
    try:
        settings = ses_settings(conn)
        ensure_sender_accounts(conn, settings)
        wp = (workspace or "").strip()
        if wp and wp != "all":
            try:
                accounts = rows(conn, "SELECT * FROM sender_accounts WHERE workspace_id=? ORDER BY id", (int(wp),))
            except Exception:
                accounts = rows(conn, "SELECT * FROM sender_accounts ORDER BY id")
        else:
            accounts = rows(conn, "SELECT * FROM sender_accounts ORDER BY id")
        return {"accounts": [{**{k: v for k, v in dict(a).items() if k not in ("app_password", "smtp_username")}, "has_password": bool(dict(a).get("app_password")), "sent_today": account_sent_today(conn, int(a["id"])), "effective_cap": effective_daily_cap(a)} for a in accounts]}
    finally:
        conn.close()


@router.post("/api/ses/sender-accounts")
def upsert_sender_account(request: Request, payload: dict[str, Any]):
    require_primary_admin(request)
    email = (payload.get("sender_email") or "").strip()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="sender_email is required")
    conn = connect()
    try:
        ts = now_iso()
        account_id = payload.get("id")
        warmup = 1 if payload.get("warmup_enabled", True) else 0
        if account_id:
            conn.execute(
                "UPDATE sender_accounts SET label=?,sender_email=?,sender_name=?,smtp_username=?,reply_to=?,daily_limit=?,enabled=?,warmup_enabled=?,smtp_host=?,smtp_port=?,imap_host=?,imap_port=?,provider=coalesce(?,provider) WHERE id=?",
                (payload.get("label") or "", email, payload.get("sender_name") or "", payload.get("smtp_username") or email, payload.get("reply_to") or "", int(payload.get("daily_limit") or 40), 1 if payload.get("enabled", True) else 0, warmup, (payload.get("smtp_host") or "").strip(), int(payload.get("smtp_port") or 0), (payload.get("imap_host") or "").strip(), int(payload.get("imap_port") or 0), (payload.get("provider") or "").strip().lower() or None, int(account_id)),
            )
            if warmup:
                conn.execute("UPDATE sender_accounts SET ramp_start=? WHERE id=? AND (ramp_start IS NULL OR ramp_start='')", (ts[:10], int(account_id)))
            if (payload.get("app_password") or "").strip():
                conn.execute("UPDATE sender_accounts SET app_password=? WHERE id=?", (enc_password((payload["app_password"]).replace(" ", "")), int(account_id)))
        else:
            conn.execute(
                "INSERT INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (payload.get("label") or "", email, payload.get("sender_name") or "", payload.get("smtp_username") or email, enc_password((payload.get("app_password") or "").replace(" ", "")), payload.get("reply_to") or "", int(payload.get("daily_limit") or 40), 1, warmup, ts[:10], (payload.get("smtp_host") or "").strip(), int(payload.get("smtp_port") or 0), (payload.get("imap_host") or "").strip(), int(payload.get("imap_port") or 0), (payload.get("provider") or "smtp").strip().lower(), ts),
            )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.get("/api/ses/postmaster-stats")
def postmaster_stats_api(request: Request):
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT domain, date, spam_rate, reputation, spf, dkim, dmarc, encryption FROM postmaster_stats ORDER BY date DESC, domain LIMIT 200"
        ).fetchall()
        linked = bool(conn.execute("SELECT 1 FROM settings WHERE key='postmaster_refresh_token'").fetchone())
        # honest link state: a stored token that fails to refresh is NOT a link — it's a dead
        # credential. probe once per 6h (cached in settings) so the panel can offer re-consent
        # instead of a false "Linked" badge (production jan 1: token present since dec 12,
        # refresh returning 400 the whole time, panel showing linked).
        link_state = "none"
        if linked:
            link_state = "linked"
            try:
                import time as _time
                probed = conn.execute("SELECT value FROM settings WHERE key='postmaster_probe'").fetchone()
                probe_data = {}
                if probed:
                    try:
                        import json as _json
                        probe_data = _json.loads(probed[0] or "{}")
                    except Exception:
                        probe_data = {}
                if _time.time() - float(probe_data.get("ts") or 0) > 21600:
                    from app.postmaster import get_refresh_token, _access_token
                    # any failure anywhere in the probe — decrypt error, empty token,
                    # missing env, HTTP 400 — means we cannot prove the link is alive,
                    # so the honest verdict is invalid and the panel must offer re-consent
                    # (production jan 1: dead token decrypt-raise escaped the inner try,
                    # the outer swallow kept link_state "linked" forever — false badge).
                    try:
                        tok = get_refresh_token(conn)
                        if not tok:
                            verdict = "invalid"
                        else:
                            _access_token(tok)
                            verdict = "linked"
                    except Exception:
                        verdict = "invalid"
                    probe_data = {"ts": _time.time(), "verdict": verdict}
                    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('postmaster_probe',?,?)", (json.dumps(probe_data), now_iso()))
                    conn.commit()
                if probe_data.get("verdict") == "invalid":
                    link_state = "invalid"
            except Exception:
                pass
        out = {"linked": linked and link_state == "linked", "link_state": link_state, "rows": [dict(r) for r in rows]}
        if link_state in ("none", "invalid"):
            out["consent_url"] = "/auth/postmaster/start"
        return out
    except Exception as exc:
        return {"linked": False, "rows": [], "error": str(exc)[:100]}
    finally:
        conn.close()


@router.delete("/api/ses/sender-accounts/{account_id}")
def delete_sender_account(account_id: int, request: Request):
    require_primary_admin(request)
    conn = connect()
    try:
        conn.execute("DELETE FROM sender_accounts WHERE id=?", (account_id,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


_last_alert_eval = 0.0


_last_deliverability_check = 0.0

def maybe_deliverability_checks(conn):
    """Daily SPF/DKIM/DMARC check for all sending domains + weekly seed sends."""
    global _last_deliverability_check
    now = time.time()
    # db-backed gate: in-memory globals don't survive multi-process/multi-worker setups,
    # which made a dead postmaster token spam a failure + alert every worker cycle
    try:
        last_db = float(get_setting(conn, "deliv_check_last_ts") or 0)
    except Exception:
        last_db = 0.0
    if now - max(_last_deliverability_check, last_db) < 23 * 3600:
        return
    _last_deliverability_check = now
    try:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('deliv_check_last_ts',?,?)", (str(now), now_iso()))
        conn.commit()
    except Exception:
        pass
    try:
        from app import deliverability
        from app.alerts import fire_alert
        report = deliverability.daily_auth_check(conn, fire_alert=fire_alert)
        for r in report:
            print(f"AUTH CHECK {r['domain']}: spf={r['spf']} dkim={r['dkim']} dmarc={r['dmarc']}", flush=True)
        try:
            from app import postmaster as _pm
            pmres = _pm.pull_daily(conn, fire_alert=fire_alert)
            print(f"POSTMASTER pull: {pmres}", flush=True)
        except Exception as pm_exc:
            print(f"POSTMASTER pull error: {pm_exc}", flush=True)
    except Exception as exc:
        print(f"DELIVERABILITY CHECK ERROR: {exc}", flush=True)
    try:
        maybe_seed_test(conn)
    except Exception as exc:
        print(f"SEED TEST ERROR: {exc}", flush=True)


def maybe_seed_test(conn):
    """Weekly inbox placement test: send one canary per active sender domain to seed mailboxes."""
    from app import deliverability
    deliverability.ensure_tables(conn)
    seeds = [s.strip() for s in get_setting(conn, "seed_emails", "").split(",") if s.strip()]
    if not seeds:
        return
    today = datetime.now(timezone.utc)
    week = today.strftime("%Y-W%W")
    already = conn.execute("SELECT COUNT(*) FROM seed_results WHERE week=?", (week,)).fetchone()[0]
    if already:
        return
    rows_acct = conn.execute("SELECT * FROM sender_accounts WHERE active=1").fetchall()
    import secrets as _sec
    for acct in rows_acct:
        domain = (acct["from_email"].split("@")[-1] if "@" in (acct["from_email"] or "") else "")
        for seed in seeds:
            token = _sec.token_hex(8)
            subject = f"Weekly placement test {token}"
            body = f"Inbox placement seed test. Token: {token}. Please ignore."
            ts = now_iso()
            try:
                conn.execute(
                    "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,sender_account_id) VALUES(?,?,?,?,?,?,?,?,?)",
                    ("SEED-" + token, seed, subject, body, "pending", ts, ts, ts, acct["id"] if "id" in acct.keys() else None))
                conn.execute("INSERT INTO seed_results(seed_email,domain,sent_at,placement,week) VALUES(?,?,?,?,?)",
                             (seed, domain, ts, "pending", week))
                conn.commit()
            except Exception as exc:
                print(f"SEED QUEUE ERROR: {exc}", flush=True)


def maybe_evaluate_alerts() -> None:
    global _last_alert_eval
    if time.time() - _last_alert_eval < 300:
        return
    _last_alert_eval = time.time()
    try:
        from app import alerts as _alerts
        conn = connect()
        try:
            out = _alerts.evaluate(conn, ses_settings(conn), _fmcsa_path_str())
            if out["fired"] or out["cleared"]:
                print(f"ALERTS: fired={out['fired']} cleared={out['cleared']}", flush=True)
        finally:
            conn.close()
    except Exception as exc:
        print(f"ALERT EVAL ERROR: {exc}", flush=True)


def enforce_domain_health(conn: sqlite3.Connection) -> list[str]:
    _reg_clock(conn)
    paused = []
    try:
        accounts = rows(conn, "SELECT id,sender_email,enabled FROM sender_accounts WHERE provider='ses'")
    except Exception:
        return paused
    domains: dict[str, list[int]] = {}
    for acct in accounts:
        dom = (acct["sender_email"].split("@")[-1] or "").lower()
        if dom:
            domains.setdefault(dom, []).append(int(acct["id"]))
    for dom, ids in domains.items():
        placeholders = ",".join("?" for _ in ids)
        stat = conn.execute(
            f"""SELECT count(*) total, sum(case when bounced_at is not null then 1 else 0 end) bnc
                FROM sent_messages WHERE status='sent' AND sender_account_id IN ({placeholders})
                AND created_at >= clockts('-3 days')""",
            ids,
        ).fetchone()
        total = int(stat["total"] or 0) if stat else 0
        bnc = int(stat["bnc"] or 0) if stat else 0
        if total >= 20 and bnc / total > 0.03:
            cur = conn.execute(
                f"UPDATE sender_accounts SET enabled=0 WHERE provider='ses' AND enabled=1 AND lower(sender_email) LIKE ?",
                ("%@" + dom,),
            )
            if cur.rowcount:
                conn.execute(
                    "INSERT INTO ses_events(event_type,payload,created_at) VALUES(?,?,?)",
                    ("domain_auto_pause", json.dumps({"domain": dom, "sends": total, "bounces": bnc, "rate": round(bnc / total, 4)}), now_iso()),
                )
                conn.commit()
                paused.append(dom)
                try:
                    from app import alerts as _alerts
                    _alerts.fire_alert(conn, ses_settings(conn), "auto_pause", "domain:" + dom, f"Domain {dom} auto-paused: {bnc}/{total} bounces ({round(100*bnc/total,1)}%) over 3 days.")
                except Exception:
                    pass
    return paused




AUTHORITY_STATUSES = ["active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                      "discontinued", "cancelled", "none", "unknown", "other"]


def canonical_authority_status(raw) -> str:
    """Single canonical mapping for ingest, selectors, allocation, holds, dispatch and analytics
    (spec 03). Raw registry values are preserved in storage; this normalizes for decision-making.
    Blank/literal-none → none; unrecognized → other (never silently widening a custom audience:
    'other' is its own explicit selectable category)."""
    v = (raw or "").strip().lower()
    if v in ("", "none", "null"):
        return "none"
    if v in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
             "discontinued", "cancelled", "unknown"):
        return v
    return "other"


def status_targeting_enabled(conn, key: str) -> bool:
    """Effective authority-status eligibility = operator preference AND no reputation hold.
    send_status_<key> is the operator's intent (automation never writes it);
    status_hold_<key> is an automated reputation restriction (visible, clearable)."""
    if get_setting(conn, "send_status_" + key, "1") not in ("1", "true", "yes", "on"):
        return False
    hold = (get_setting(conn, "status_hold_" + key) or "").strip()
    return not hold

def enforce_status_health(conn: sqlite3.Connection) -> list[str]:
    """Per-authority-status bounce auto-pause: flips send_status_<key> off when that status's
    3-day bounce rate exceeds the same 3% threshold used for domains. Alerts via ses_events."""
    _reg_clock(conn)
    paused: list[str] = []
    try:
        if not ensure_fmcsa_attached(conn):
            return paused
        stats = conn.execute(
            """SELECT lower(coalesce(l.authority_status,'')) st, count(*) total,
                      sum(case when sm.bounced_at is not null then 1 else 0 end) bnc,
                      sum(case when sm.complained_at is not null then 1 else 0 end) cmp
               FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number = sm.dot_number
               WHERE sm.status='sent' AND sm.created_at >= clockts('-3 days')
               GROUP BY lower(coalesce(l.authority_status,''))"""
        ).fetchall()
        for row in stats:
            total = int(row["total"] or 0)
            bnc = int(row["bnc"] or 0)
            cmp_ = int(row["cmp"] or 0)
            key = _status_key(row["st"])
            # regime floor: only count sends newer than the operator's last hold-clear for this status
            cleared_at = (get_setting(conn, "status_hold_cleared_" + key) or "").strip()
            if cleared_at:
                try:
                    fresh = conn.execute(
                        """SELECT count(*) total,
                                  sum(case when sm.bounced_at is not null then 1 else 0 end) bnc,
                                  sum(case when sm.complained_at is not null then 1 else 0 end) cmp
                           FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number = sm.dot_number
                           WHERE sm.status='sent' AND sm.created_at >= clockts('-3 days') AND sm.created_at >= ?
                           AND lower(coalesce(l.authority_status,'')) = ?""",
                        (cleared_at, row["st"]),
                    ).fetchone()
                    total = int(fresh["total"] or 0)
                    bnc = int(fresh["bnc"] or 0)
                    cmp_ = int(fresh["cmp"] or 0)
                except Exception:
                    pass
            brate = bnc / total if total else 0.0
            crate = cmp_ / total if total else 0.0
            if total < 20:
                continue
            if brate > 0.03 or crate > 0.001:
                # reputation hold (auto) — separate from the operator's targeting preference.
                # automation must never overwrite send_status_<key> (operator intent); it writes
                # a hold that blocks eligibility independently and is visible/clearable in the UI.
                hold_payload = json.dumps({"since": now_iso(), "bounce_rate": round(brate, 4), "complaint_rate": round(crate, 5), "sends": total, "bounces": bnc, "complaints": cmp_, "auto": True})
                cur = conn.execute(
                    "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    ("status_hold_" + key, hold_payload, now_iso()),
                )
                conn.execute(
                    "INSERT INTO ses_events(event_type,payload,created_at) VALUES(?,?,?)",
                    ("status_auto_pause", json.dumps({"status": key, "sends": total, "bounces": bnc, "complaints": cmp_, "bounce_rate": round(brate, 4), "complaint_rate": round(crate, 5)}), now_iso()),
                )
                conn.commit()
                paused.append(key)
                try:
                    from app import alerts as _alerts
                    _alerts.fire_alert(conn, ses_settings(conn), "auto_pause", "status:" + key, f"Authority status '{key}' auto-paused: bounce rate {round(100*brate,1)}% ({bnc}/{total}). Flip it back on in Settings when fixed.")
                except Exception:
                    pass
    except Exception as exc:
        print(f"STATUS HEALTH ERROR: {exc}", flush=True)
    return paused


def process_ses_payload(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    event_type = payload.get("Type") or payload.get("notificationType") or payload.get("eventType") or "unknown"
    conn.execute("INSERT INTO ses_events(event_type,payload,created_at) VALUES(?,?,?)", (event_type, json.dumps(payload)[:20000], now_iso()))
    if payload.get("Type") == "SubscriptionConfirmation":
        return {"event_type": event_type, "subscribe_url": payload.get("SubscribeURL"), "suppressed": 0}
    message = payload
    if payload.get("Type") == "Notification":
        try:
            message = json.loads(payload.get("Message") or "{}")
        except Exception:
            message = {}
    notification_type = message.get("notificationType") or message.get("eventType")
    recipients: list[str] = []
    permanent = False
    bounce_details: dict[str, str] = {}
    if notification_type == "Bounce":
        bounce = message.get("bounce", {})
        permanent = bounce.get("bounceType") == "Permanent"
        subtype = bounce.get("bounceSubType") or ""
        recipients = [r.get("emailAddress", "") for r in (bounce.get("bouncedRecipients") or bounce.get("recipients") or [])]
        for r in (bounce.get("bouncedRecipients") or []):
            if r.get("emailAddress"):
                bounce_details[r["emailAddress"].lower()] = (subtype + "|" + (r.get("diagnosticCode") or ""))[:400]
    elif notification_type == "Complaint":
        recipients = [r.get("emailAddress", "") for r in message.get("complaint", {}).get("complainedRecipients", [])]
        permanent = True
    suppressed = 0
    if permanent:
        for email in recipients:
            if email:
                suppressed += suppress_email(conn, email, f"SES {notification_type} suppression")
                if notification_type == "Complaint":
                    permission_withdraw(conn, email, "email", "spam complaint", source="recipient_complaint")
                ts_evt = now_iso()
                conn.execute("UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE lower(recipient)=lower(?) AND status='pending'", (f"SES {notification_type}", ts_evt, email))
                # independent-audit P0.2 feedback truth: attribute the event to the EXACT
                # provider message id when present (SES includes it in mail.messageId) —
                # the old recipient-only update rewrote EVERY prior send to that recipient,
                # fabricating bounce history. and complaints must hit complained_at, not
                # bounced_at — the old statement mixed both counters into bounced_at.
                _mid = ""
                try:
                    _mid = str((payload.get("mail") or {}).get("messageId") or "")
                except Exception:
                    _mid = ""
                _col = "complained_at" if notification_type == "Complaint" else "bounced_at"
                _other = "bounced_at" if notification_type == "Complaint" else "complained_at"
                if _col == "bounced_at":
                    _set = "bounced_at=?, bounce_detail=?"
                    _vals = (ts_evt, bounce_details.get(email.lower(), ""))
                else:
                    _set = "complained_at=?"
                    _vals = (ts_evt,)
                if _mid:
                    _cur = conn.execute(
                        f"UPDATE sent_messages SET {_set} WHERE provider_message_id=? AND status='sent' AND {_col} IS NULL",
                        _vals + (_mid,),
                    )
                    if (_cur.rowcount or 0) == 0:
                        # provider id not persisted on the send row (legacy/untracked sends):
                        # fall back to the most recent unmatched send to this recipient rather
                        # than dropping the feedback entirely.
                        conn.execute(
                            f"UPDATE sent_messages SET {_set} WHERE id IN (SELECT id FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' AND {_col} IS NULL ORDER BY id DESC LIMIT 1)",
                            _vals + (email,),
                        )
                else:
                    # no message id: fall back to the single MOST RECENT unmatched send to this
                    # recipient — never rewrite history wholesale.
                    conn.execute(
                        f"UPDATE sent_messages SET {_set} WHERE id IN (SELECT id FROM sent_messages WHERE lower(recipient)=lower(?) AND status='sent' AND {_col} IS NULL ORDER BY id DESC LIMIT 1)",
                        _vals + (email,),
                    )
    paused_domains = enforce_domain_health(conn)
    paused_statuses = enforce_status_health(conn) if permanent else []
    return {
        "event_type": event_type,
        "notification_type": notification_type,
        "recipients": recipients,
        "permanent": permanent,
        "suppressed": suppressed,
        "paused_domains": paused_domains,
    }



def observability_sweep(conn: sqlite3.Connection) -> dict:
    """Spec phase 15: proactive operational alerts — fires BEFORE damage is done.
    1. queue-stuck: pending items 2h+ past due while the window is open and sends flowing slowly
    2. early bounce warning at 2% trailing-1d (the hold fires at 3% trailing-3d — this is the
       heads-up that lets the operator act before automation does).
    Dedupes via outreach_events so each condition alerts at most once per 6h."""
    out = {"alerts": 0}
    try:
        from app import alerts as _al
    except Exception:
        return out
    settings = ses_settings(conn)

    def _recently_alerted(kind: str, hours: int = 6) -> bool:
        try:
            row = conn.execute(
                "SELECT 1 FROM outreach_events WHERE event_type='obs_alert' AND notes LIKE ? AND created_at >= ? LIMIT 1",
                (kind + "%", iso_z(datetime.utcnow() - timedelta(hours=hours))),
            ).fetchone()
            return bool(row)
        except Exception:
            return False

    def _mark(kind: str, detail: str):
        try:
            conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES('','obs_alert','system',?,?)", (kind + ": " + detail[:180], now_iso()))
            conn.commit()
        except Exception:
            pass

    # 1. queue stuck detector
    try:
        if send_window_open(settings):
            stuck = conn.execute(
                "SELECT count(*) FROM send_queue WHERE status='pending' AND scheduled_at <= ?",
                (iso_z(datetime.utcnow() - timedelta(hours=2)),),
            ).fetchone()[0] or 0
            recent_sent = conn.execute(
                "SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at >= ?",
                (iso_z(datetime.utcnow() - timedelta(hours=2)),),
            ).fetchone()[0] or 0
            if stuck >= 20 and recent_sent == 0 and not _recently_alerted("queue_stuck"):
                _al.fire_alert(conn, settings, "queue_stuck", "send_queue",
                               f"{stuck} queue items 2h+ past due, zero sends in 2h while window open — investigate worker/capacity")
                _mark("queue_stuck", f"{stuck} stuck, 0 sent in 2h")
                out["alerts"] += 1
    except Exception:
        pass

    # 2. early bounce warning — trailing 1 day at 2%+ (before the 3%/3d hold can fire)
    try:
        day_ago = iso_z(datetime.utcnow() - timedelta(days=1))
        row = conn.execute(
            "SELECT count(*) t, sum(CASE WHEN bounced_at IS NOT NULL THEN 1 ELSE 0 END) b FROM sent_messages WHERE status='sent' AND created_at >= ?",
            (day_ago,),
        ).fetchone()
        total, bnc = int(row["t"] or 0), int(row["b"] or 0)
        if total >= 50 and bnc / total >= 0.02 and bnc / total < 0.05 and not _recently_alerted("bounce_early_warning", hours=12):
            _al.fire_alert(conn, settings, "bounce_early_warning", "deliverability",
                           f"Trailing-1d bounce rate {round(100*bnc/total,1)}% ({bnc}/{total}) — approaching the 3% auto-hold threshold. Check recipient quality before automation pauses statuses.")
            _mark("bounce_early_warning", f"{round(100*bnc/total,1)}% ({bnc}/{total})")
            out["alerts"] += 1
    except Exception:
        pass

    # 3. registry ingest staleness — the daily cron crashed silently for 16 days once
    # (wrong python binary, no module httpx). intake quality degrades invisibly as
    # carrier data ages, so staleness is a critical operational alert.
    try:
        import os as _os
        db_path = str(globals().get("FMCSA_DB_PATH") or "")
        if db_path and _os.path.exists(db_path):
            age_h = (time.time() - _os.path.getmtime(db_path)) / 3600
            if age_h > 48 and not _recently_alerted("ingest_stale", hours=24):
                _al.fire_alert(conn, settings, "ingest_stale", "registry",
                               f"FMCSA registry data is {round(age_h/24,1)} days stale — nightly ingest is failing. New carriers are not entering the intake pool.")
                _mark("ingest_stale", f"{round(age_h/24,1)}d stale")
                out["alerts"] += 1
    except Exception:
        pass
    return out


def aws_client(service: str, settings: dict[str, str]):
    if boto3 is None:
        raise HTTPException(status_code=503, detail="boto3 is not installed")
    kwargs = {"region_name": settings.get("region") or "us-east-1"}
    if Config is not None:
        kwargs["config"] = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
    return boto3.client(service, **kwargs)


def parse_auth_results(payload_text: str) -> dict[str, str]:
    """Extract spf/dkim results from Authentication-Results headers in raw mail text."""
    out = {"spf": "", "dkim": ""}
    head = (payload_text or "")[:8000].lower()
    import re as _re
    for m in _re.finditer(r"spf=(pass|fail|softfail|none|neutral|temperror|permerror)", head):
        out["spf"] = m.group(1)
        break
    for m in _re.finditer(r"dkim=(pass|fail|none|neutral|temperror|permerror)", head):
        out["dkim"] = m.group(1)
        break
    return out


PHONE_IN_TEXT_RE = re.compile(r"(?<!\d)(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)")


def extract_phone_from_text(text: str) -> str:
    m = PHONE_IN_TEXT_RE.search(text or "")
    return m.group(0).strip() if m else ""


def ensure_sms_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS lead_sms(
            id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT NOT NULL, phone TEXT NOT NULL,
            direction TEXT NOT NULL DEFAULT 'out', body TEXT NOT NULL, trigger_kind TEXT NOT NULL DEFAULT 'manual',
            status TEXT NOT NULL DEFAULT 'sent', created_at TEXT NOT NULL
        )"""
    )


def extract_first_name_from_text(text: str) -> str:
    """Best-effort first name from a reply's sign-off (lines like 'Thanks, John' or trailing 'John')."""
    t = (text or "").strip()
    if not t:
        return ""
    for m in re.finditer(r"(?:thanks|thank you|best|regards|sincerely)[,\s]+([A-Z][a-z]{1,20})", t, re.IGNORECASE):
        return m.group(1).title()
    tail = t[-200:].strip().split()
    if tail and re.fullmatch(r"[A-Z][a-z]{1,20}", tail[-1]):
        return tail[-1]
    return ""


def normalize_us_phone(raw: str) -> str:
    """US E.164 or ''. Rejects anything that isn't a plausible US mobile/landline."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return ""
    if digits[0] in "01" or digits[3] in "01":
        return ""  # invalid NPA/NXX
    return "+1" + digits


LEAD_SMS_DAILY_CAP = 100


def send_lead_sms(conn: sqlite3.Connection, settings: dict[str, str], dot: str, phone: str, body: str, trigger_kind: str = "manual") -> bool:
    """Text a warm lead via SNS. Guards: valid US number, one auto-text per trigger per lead,
    global daily cost cap. Only ever used for leads with an established relationship
    (they replied or applied) — never cold."""
    ensure_sms_schema(conn)
    e164 = normalize_us_phone(phone)
    if not e164:
        return False
    try:
        if trigger_kind != "manual":
            dup = conn.execute("SELECT 1 FROM lead_sms WHERE dot_number=? AND trigger_kind=? AND direction='out' LIMIT 1", (dot, trigger_kind)).fetchone()
            if dup:
                return False
        today = date.today().isoformat()
        used = int(conn.execute("SELECT count(*) FROM lead_sms WHERE direction='out' AND substr(created_at,1,10)=?", (today,)).fetchone()[0] or 0)
        if used >= LEAD_SMS_DAILY_CAP:
            print("LEAD SMS daily cap reached — skipping", flush=True)
            return False
        # audit P0: affirmative SMS permission enforced AT THE FINAL PROVIDER BOUNDARY —
        # missing, unknown or withdrawn consent means no submission regardless of trigger.
        # TCPA: text messages require affirmative documented consent; never inferred.
        ok_perm, why_perm = recipient_eligible(conn, e164, "sms")
        if not ok_perm:
            print(f"LEAD SMS BLOCKED at provider boundary: {why_perm}", flush=True)
            conn.execute(
                "INSERT INTO lead_sms(dot_number,phone,direction,body,trigger_kind,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (dot, e164, "out", body[:320], trigger_kind, "blocked_no_permission", now_iso()),
            )
            conn.commit()
            return False
        import boto3, os as _os
        client = boto3.client(
            "sns",
            region_name=settings.get("region") or "us-east-2",
            aws_access_key_id=_os.environ.get("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=_os.environ.get("AWS_SECRET_ACCESS_KEY"),
        )
        client.publish(PhoneNumber=e164, Message=body[:320], MessageAttributes={'AWS.SNS.SMS.SMSType': {'DataType': 'String', 'StringValue': 'Transactional'}})
        conn.execute(
            "INSERT INTO lead_sms(dot_number,phone,direction,body,trigger_kind,status,created_at) VALUES(?,?,?,?,?,?,?)",
            (dot, e164, "out", body[:320], trigger_kind, "sent", now_iso()),
        )
        conn.commit()
        return True
    except Exception as exc:
        print(f"LEAD SMS FAILURE: {type(exc).__name__}: {exc}", flush=True)
        return False


def lead_sms_warm_text(kind: str, first: str) -> str:
    if kind == "positive_reply":
        return (f"Hi {first}, this is Stan with Truck Provider — thanks for your reply! "
                f"I just sent the full details to your email. Happy to answer questions here or there. "
                f"Reply STOP to opt out.")[:300]
    return (f"Hi {first}, thanks for your application to Truck Provider — we received it "
            f"and will be in touch very shortly. Reply STOP to opt out.")[:300]


def handle_positive_reply(conn: sqlite3.Connection, settings: dict[str, str], reply_dot: str, sender: str, snippet: str) -> None:
    """Shared hot-lead automation for positive replies, regardless of ingest path:
    instant operator notification + positive-branch enrollment + call task."""
    try:
        comp_row = conn.execute("SELECT legal_name, phone, cell_phone FROM fmcsa.leads WHERE dot_number=?", (reply_dot,)).fetchone()
    except Exception:
        comp_row = None
    cname = (comp_row["legal_name"] or reply_dot) if comp_row else reply_dot
    cphone = ""
    if comp_row:
        cphone = (comp_row["cell_phone"] or comp_row["phone"]) or ""
    sig_phone = extract_phone_from_text(snippet)
    if sig_phone:
        cphone = sig_phone  # a phone typed in the reply is fresher than registry data
        try:
            conn.execute("UPDATE outreach_leads SET updated_at=? WHERE dot_number=? AND coalesce(phone,'')=''", (now_iso(), reply_dot))
        except Exception:
            pass
    try:
        send_notification(
            conn, settings,
            f"HOT REPLY: {cname}",
            f"Positive reply just arrived — respond fast while hot.\n\nCompany: {cname}\nPhone: {cphone}\nFrom: {sender}\n\nThey wrote:\n{snippet[:600]}\n\nOpen the inbox to reply.",
        )
    except Exception as _ne:
        print(f"HOT REPLY NOTIFY ERROR: {_ne}", flush=True)
    try:
        from app.alerts import send_sms
        send_sms(conn, settings, f"HOT REPLY: {cname} {cphone} — positive reply just in, call now. Portal inbox has details."[:300])
    except Exception as _se:
        print(f"HOT REPLY SMS ERROR: {_se}", flush=True)
    try:
        lead_phone = normalize_us_phone(cphone)
        if lead_phone:
            first = extract_first_name_from_text(snippet) or "there"
            if send_lead_sms(conn, settings, reply_dot, lead_phone, lead_sms_warm_text("positive_reply", first), "positive_reply"):
                record_event(conn, reply_dot, "lead_sms_sent", "sms", None, None, "auto-texted warm lead after positive reply")
    except Exception as _le:
        print(f"LEAD SMS AUTO ERROR: {_le}", flush=True)
    try:
        lead_row = conn.execute("SELECT sequence_id FROM outreach_leads WHERE dot_number=?", (reply_dot,)).fetchone()
        pos_branch = None
        if lead_row and lead_row["sequence_id"]:
            seq_row = conn.execute("SELECT positive_sequence_id FROM sequences WHERE id=?", (lead_row["sequence_id"],)).fetchone()
            pos_branch = seq_row["positive_sequence_id"] if seq_row else None
        ts_pos = now_iso()
        if pos_branch:
            conn.execute("UPDATE outreach_leads SET status='positive',sequence_id=?,current_step=0,next_follow_up=substr(clockts(),1,10),updated_at=? WHERE dot_number=?", (pos_branch, ts_pos, reply_dot))
        else:
            conn.execute("UPDATE outreach_leads SET status='positive',updated_at=? WHERE dot_number=?", (ts_pos, reply_dot))
        record_event(conn, reply_dot, "positive_reply_auto", "email", None, None, f"Positive keywords in reply from {sender}")
        try:
            conn.execute("INSERT INTO tasks(dot_number,due_date,note,done,created_at) VALUES(?,?,?,0,?)", (reply_dot, date.today().isoformat(), f"CALL hot lead: {cname} {cphone} — replied positively, strike while hot", now_iso()))
        except Exception:
            pass
        conn.commit()
    except Exception:
        pass


def record_inbound_message(conn: sqlite3.Connection, sender: str, subject: str, payload_text: str, mid: str, account_email: str, auth_header: str = "") -> bool:
    """Shared reply-recording logic for S3 inbound mail. Returns True if recorded as a reply."""
    if not sender:
        return False
    settings = ses_settings(conn)
    # scan the FULL decoded text for intent — compliance-first: an opt-out past any
    # scan cap is a missed legal obligation (n5-06 OC-19 huge-body pin). storage is
    # still capped at the INSERT below; scanning costs nothing extra because the
    # decoded bytes are already in memory and the regexes are linear.
    payload_text = payload_text or ""
    fresh_text_early = strip_quoted_reply(payload_text)
    ooo_early = bool(OOO_REPLY_RE.search(fresh_text_early or "") or OOO_REPLY_RE.search(subject or ""))
    reply_dot = mark_reply_ooo(conn, sender, fresh_text_early) if ooo_early else mark_reply(conn, sender)
    if not reply_dot:
        return False
    snippet = re.sub(r"\s+", " ", payload_text).strip()[:400]
    fresh_text = strip_quoted_reply(payload_text)
    ooo = bool(OOO_REPLY_RE.search(fresh_text or "") or OOO_REPLY_RE.search(subject or ""))
    ambiguous_chain = _ambiguous_quoted_chain(fresh_text)
    # compliance-first (round n4 OC-5): see ingest path — opt-out language always suppresses;
    # ambiguity routes to suppress+review instead of terminal auto-negative.
    negative_present = _neg_search_combined(fresh_text, subject)
    auto_negative = negative_present and not ambiguous_chain
    review_negative = negative_present and ambiguous_chain
    auto_positive = (not negative_present) and not ambiguous_chain and _pos_search(fresh_text)
    # anti-spoofing (n5-06 OC-18): verdicts from the REAL Authentication-Results header only;
    # an opt-out whose SPF/DKIM both fail demotes to review BEFORE classification — never auto-suppressed
    auth = parse_auth_results(auth_header or "")
    auth_failed = auth["spf"] not in ("pass",) and auth["dkim"] not in ("pass",) and bool(auth["spf"] or auth["dkim"])
    auth_suspect = False
    if auto_negative and auth_failed:
        auto_negative = False
        review_negative = True
        auth_suspect = True  # untrusted negative — no suppression at all, review only
    cls = "out_of_office" if ooo else ("negative-auto" if auto_negative else ("negative-review" if review_negative else ("positive-auto" if auto_positive else "")))
    if not cls and len((fresh_text or "").split()) >= 8:
        try:
            llm_cls = llm_classify_reply(conn, decode_mime_header(subject or ""), fresh_text or "")
            if llm_cls and llm_cls != "other":
                cls = llm_cls + "-llm"
        except Exception:
            pass
    conn.execute(
        "INSERT INTO replies(dot_number,sender,subject,snippet,account_email,classification,body,inbound_msg_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (reply_dot, sender, decode_mime_header(subject or "")[:200], snippet, account_email, cls, (payload_text or "")[:20000], (mid or "")[:200], now_iso()),
    )
    try:
        conn.execute("ALTER TABLE replies ADD COLUMN auth_results TEXT")
    except Exception:
        pass
    try:
        conn.execute("UPDATE replies SET auth_results=? WHERE inbound_msg_id=?", (f"spf={auth['spf'] or 'na'} dkim={auth['dkim'] or 'na'}" + (" REVIEW" if auth_failed else ""), (mid or "")[:200]))
    except Exception:
        pass
    if auto_negative and "@" in (sender or ""):
        try:
            suppress_email(conn, sender, "negative reply auto-suppressed")
            record_event(conn, reply_dot, "negative_reply_suppressed", "email", None, None, f"Auto-suppressed {sender} — negative reply")
        except Exception:
            pass
        try:
            conn.execute("UPDATE outreach_leads SET status='do_not_contact',updated_at=? WHERE dot_number=?", (now_iso(), reply_dot))
        except Exception:
            pass
    elif review_negative and "@" in (sender or ""):
        if auth_suspect:
            # auth-failed negative: the mail may be forged — suppressing would let an attacker
            # opt-out a victim carrier. review only, no suppression (n5-06 OC-18 pin).
            try:
                record_event(conn, reply_dot, "negative_reply_review", "email", None, None, f"Negative-looking reply from {sender} held for review — SPF/DKIM both failed; NOT suppressed")
            except Exception:
                pass
        else:
            # compliance-first (n4 OC-5): suppress immediately, flag for operator review
            try:
                suppress_email(conn, sender, "ambiguous opt-out language — suppressed compliance-first, held for operator review")
                record_event(conn, reply_dot, "negative_reply_review", "email", None, None, f"Ambiguous negative reply from {sender} — suppressed compliance-first; un-suppress if quoted junk")
            except Exception:
                pass
            try:
                conn.execute("UPDATE outreach_leads SET status='do_not_contact',updated_at=? WHERE dot_number=?", (now_iso(), reply_dot))
            except Exception:
                pass
    try:
        fire_webhook(settings, "reply_received", {"dot_number": reply_dot, "sender": sender, "classification": cls, "snippet": snippet[:200]})
    except Exception:
        pass
    if cls and cls.startswith("positive"):
        handle_positive_reply(conn, settings, reply_dot, sender, snippet)
    return True


def poll_s3_inbound(settings: dict[str, str], conn: sqlite3.Connection, max_objects: int = 25) -> dict[str, Any]:
    """Read inbound mail SES deposited in S3 for the auxiliary domains and record replies."""
    from email import message_from_bytes
    from email.utils import parseaddr
    result: dict[str, Any] = {"scanned": 0, "replies": 0, "errors": []}
    try:
        s3 = aws_client("s3", settings)
    except Exception as exc:
        result["errors"].append(f"s3 client: {exc}")
        return result
    try:
        resp = s3.list_objects_v2(Bucket="fmcsa-inbound-mail", Prefix="inbound/", MaxKeys=100)
    except Exception as exc:
        result["errors"].append(f"list: {str(exc)[:120]}")
        return result
    # the dedupe table is created by the IMAP poll historically — on a fresh DB the
    # S3 poll crashed before processing anything (n5-06 OC-19 B6). create-if-missing here.
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS imap_processed(message_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)")
    except Exception:
        pass
    objects = sorted(resp.get("Contents", []), key=lambda o: o.get("LastModified"))
    processed_keys = {r["message_id"] for r in conn.execute("SELECT message_id FROM imap_processed WHERE message_id LIKE 's3:%'").fetchall()}
    for obj in objects[-max_objects:]:
        key = obj.get("Key") or ""
        if not key or ("s3:" + key) in processed_keys:
            continue
        result["scanned"] += 1
        try:
            raw = s3.get_object(Bucket="fmcsa-inbound-mail", Key=key)["Body"].read()
            msg = message_from_bytes(raw)
            sender = parseaddr(decode_mime_header(msg.get("From") or ""))[1].lower()
            subject = decode_mime_header(msg.get("Subject") or "")
            body_text = _extract_reply_text(msg)
            mid = (msg.get("Message-ID") or "").strip()[:200]
            # skip bounce noise (SES events already cover those) and empty senders
            if sender and "mailer-daemon" not in sender and "postmaster" not in sender:
                if record_inbound_message(conn, sender, subject, body_text, mid, key.split("/")[1] if "/" in key else "s3-inbound", auth_header=(msg.get("Authentication-Results") or "")[:2000]):
                    result["replies"] += 1
            conn.commit()
            # mark processed only AFTER success — a transient read/parse failure must
            # leave the key unmarked so the next poll retries it (n5-06 OC-19 pin)
            conn.execute("INSERT OR IGNORE INTO imap_processed(message_id,processed_at) VALUES(?,?)", ("s3:" + key, now_iso()))
            conn.commit()
        except Exception as exc:
            result["errors"].append(f"{key}: {str(exc)[:100]}")
    return result


def poll_sqs_messages(settings: dict[str, str], conn: sqlite3.Connection, max_batches: int = 2) -> dict[str, Any]:
    queue_url = settings.get("sqs_queue_url")
    if not queue_url:
        return {"polled": 0, "processed": 0, "suppressed": 0, "skipped": "no SQS queue configured"}
    sqs = aws_client("sqs", settings)
    processed = 0
    suppressed = 0
    errors: list[str] = []
    for _ in range(max(1, min(max_batches, 5))):
        response = sqs.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=10,
            WaitTimeSeconds=1,
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        )
        messages = response.get("Messages", [])
        if not messages:
            break
        for msg in messages:
            try:
                try:
                    payload = json.loads(msg.get("Body") or "{}")
                except Exception:
                    payload = {"eventType": "unparsed", "raw": msg.get("Body", "")[:1000]}
                outcome = process_ses_payload(conn, payload)
                processed += 1
                suppressed += int(outcome.get("suppressed") or 0)
                # independent-audit: commit BEFORE the sqs ack — deleting the message while the
                # suppression write is still inside an open transaction means a crash after the
                # ack permanently loses feedback truth (the event is gone AND unrecorded).
                conn.commit()
                sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
            except Exception as exc:
                errors.append(clean_aws_error(exc))
    return {"polled": 1, "processed": processed, "suppressed": suppressed, "errors": errors[:5]}


def suppress_email(conn: sqlite3.Connection, email: str, reason: str) -> int:
    conn.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
    conn.execute(
        "INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
        ((email or "").strip().lower(), "email", reason, now_iso()),
    )
    matches = rows(conn, "SELECT dot_number FROM fmcsa.leads WHERE lower(email_address)=lower(?)", (email,))
    ts = now_iso()
    changed = 0
    for match in matches:
        dot = match["dot_number"]
        existing = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        if existing:
            conn.execute("UPDATE outreach_leads SET status='do_not_contact',notes=?,updated_at=? WHERE dot_number=?", (reason, ts, dot))
        else:
            conn.execute(
                "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (dot, "do_not_contact", "suppression", reason, ts, ts),
            )
        record_event(conn, dot, "ses_suppression", "email", None, None, f"{email}: {reason}")
        changed += 1
    return changed


FREE_MAILERS = {
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "aol.com", "icloud.com", "msn.com",
    "live.com", "comcast.net", "att.net", "verizon.net", "me.com", "mac.com", "protonmail.com",
    "proton.me", "ymail.com", "googlemail.com", "mail.com", "zoho.com", "sbcglobal.net",
}


def suppress_domain(conn: sqlite3.Connection, domain: str, reason: str) -> int:
    domain = (domain or "").strip().lower()
    if not domain or domain in FREE_MAILERS:
        return 0
    matches = rows(conn, "SELECT dot_number,email_address FROM fmcsa.leads WHERE lower(email_address) LIKE ?", ("%@" + domain,))
    ts = now_iso()
    changed = 0
    for match in matches:
        dot = match["dot_number"]
        existing = conn.execute("SELECT dot_number,status FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        if existing and existing["status"] == "do_not_contact":
            continue
        if existing:
            conn.execute("UPDATE outreach_leads SET status='do_not_contact',notes=?,updated_at=? WHERE dot_number=?", (reason, ts, dot))
        else:
            conn.execute(
                "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (dot, "do_not_contact", "suppression", reason, ts, ts),
            )
        record_event(conn, dot, "ses_suppression", "email", None, None, f"domain opt-out {domain}: {reason}")
        changed += 1
    conn.execute(
        "UPDATE send_queue SET status='cancelled',error=?,updated_at=? WHERE lower(recipient) LIKE ? AND status='pending'",
        ("domain opt-out", ts, "%@" + domain),
    )
    return changed


@router.post("/api/ses/poll-events")
def poll_ses_events(payload: dict[str, Any] | None = None):
    if not os.path.exists(_fmcsa_path_str()):
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        result = poll_sqs_messages(settings, conn, int((payload or {}).get("max_batches") or 2))
        conn.commit()
        return result
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(status_code=502, detail=clean_aws_error(exc))
    finally:
        conn.close()



_SNS_SIGN_FIELDS_NOTIF = ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type")
_SNS_SIGN_FIELDS_SUB = ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type")
_SNS_CERT_CACHE: dict[str, tuple[float, bytes]] = {}


def _sns_expected_topic() -> str:
    return os.environ.get("SNS_TOPIC_ARN") or "arn:aws:sns:us-east-2:536980719411:fmcsa-lead-engine-events"


def _sns_fetch_cert(cert_url: str) -> bytes | None:
    import urllib.request
    from urllib.parse import urlparse
    pu = urlparse(cert_url)
    host = pu.hostname or ""
    # exact host shape: sns.<region>.amazonaws.com — nothing else; reject userinfo, non-default port, non-https
    if pu.scheme != "https" or not re.fullmatch(r"sns\.[a-z0-9-]+\.amazonaws\.com", host):
        return None
    if pu.username or pu.password or (pu.port not in (None, 443)):
        return None
    if "@" in pu.netloc or pu.netloc.endswith(".") or host != pu.netloc.split(":")[0]:
        return None
    now = time.time()
    cached = _SNS_CERT_CACHE.get(cert_url)
    if cached and cached[0] > now:
        return cached[1]
    try:
        req = urllib.request.Request(cert_url, headers={"User-Agent": "fmcsa-lead-engine/1.0"})
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req2, fp, code, msg, headers, newurl):
                return None
        _opener = urllib.request.build_opener(_NoRedirect())
        with _opener.open(req, timeout=10) as resp:
            pem = resp.read(20000)
        _SNS_CERT_CACHE[cert_url] = (now + 86400, pem)
        return pem
    except Exception:
        return None


def verify_sns_signature(payload: dict) -> bool:
    """Verify an SNS message: signature (v1 SHA1 / v2 SHA256), cert host, topic, freshness. Fail closed."""
    try:
        import base64
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        if payload.get("TopicArn") != _sns_expected_topic():
            return False
        cert_url = payload.get("SigningCertURL") or ""
        sig_b64 = payload.get("Signature") or ""
        if not sig_b64:
            return False
        # freshness: reject messages older than 1 hour
        ts_raw = payload.get("Timestamp") or ""
        try:
            msg_ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            import datetime as _dt
            now_utc = datetime.now(_dt.timezone.utc)
            if abs((now_utc - msg_ts).total_seconds()) > 3600:
                return False
        except Exception:
            return False
        pem = _sns_fetch_cert(cert_url)
        if not pem:
            return False
        sig = base64.b64decode(sig_b64)
        cert = x509.load_pem_x509_certificate(pem)
        fields = _SNS_SIGN_FIELDS_SUB if payload.get("Type") in ("SubscriptionConfirmation", "UnsubscribeConfirmation") else _SNS_SIGN_FIELDS_NOTIF
        parts = []
        for f in fields:
            v = payload.get(f)
            if v is not None and v != "":
                parts.append(f + "\n" + str(v) + "\n")
        string_to_sign = "".join(parts).encode()
        version = str(payload.get("SignatureVersion") or "1")
        hash_alg = hashes.SHA256() if version == "2" else hashes.SHA1()
        cert.public_key().verify(sig, string_to_sign, padding.PKCS1v15(), hash_alg)
        return True
    except Exception:
        return False

@router.post("/api/ses/events")
async def receive_ses_events(request: Request):
    expected = os.environ.get("SES_WEBHOOK_TOKEN") or ses_settings().get("webhook_token")
    if not expected or request.query_params.get("token") != expected:
        raise HTTPException(status_code=401, detail="Invalid SES webhook token")
    payload = await request.json()
    if not verify_sns_signature(payload):
        raise HTTPException(status_code=401, detail="Invalid SNS signature")
    msg_id = (payload.get("MessageId") or "")[:200]
    conn = connect()
    suppressed = 0
    event_type = payload.get("Type") or "unknown"
    detail: dict[str, Any] = {}
    try:
        ensure_fmcsa_attached(conn)
        conn.execute("CREATE TABLE IF NOT EXISTS sns_dedupe (message_id TEXT PRIMARY KEY, created_at TEXT)")
        if msg_id:
            if conn.execute("SELECT 1 FROM sns_dedupe WHERE message_id=?", (msg_id,)).fetchone():
                conn.commit()
                return {"ok": True, "event_type": event_type, "suppressed": 0, "deduplicated": True}
            conn.execute("INSERT INTO sns_dedupe(message_id,created_at) VALUES(?,?)", (msg_id, now_iso()))
            conn.execute("DELETE FROM sns_dedupe WHERE created_at < clockts('-7 days')")
        # single implementation: the webhook delegates all notification processing to
        # process_ses_payload — a second inline copy here diverged once already (NameError
        # on live bounces) because tests exercise only the helper. dedupe stays here.
        detail = process_ses_payload(conn, payload)
        suppressed = int(detail.get("suppressed", 0) or 0)
        conn.commit()
        return {"ok": True, "event_type": event_type, "suppressed": suppressed,
                "notification_type": detail.get("notification_type"),
                "recipients": detail.get("recipients", []), "permanent": detail.get("permanent", False),
                "subscribe_url": detail.get("subscribe_url")}
    finally:
        conn.close()


BOT_UA_RE = re.compile(r"(bot|crawler|spider|scan|barracuda|proofpoint|mimecast|sophos|forcepoint|trendmicro|defender|zscaler|bitdefender|avast|kaspersky|sucuri|curl/|wget|python-requests|java/|chrome/42\.0\.2311\.135|edge/12\.246|^mozilla/5\.0$|^$)", re.IGNORECASE)


@router.get("/api/track/open/{token}.gif")
def track_open(token: str, request: Request):
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM sent_messages WHERE tracking_token=?", (token,)).fetchone()
        if row:
            ts = now_iso()
            first_open = not row["opened_at"]
            ua = (request.headers.get("user-agent") or "").strip()
            is_bot = bool(BOT_UA_RE.search(ua))
            if not is_bot and row["created_at"]:
                try:
                    sent_ts = datetime.fromisoformat(str(row["created_at"]).replace("Z", ""))
                    if (datetime.utcnow() - sent_ts).total_seconds() < 90:
                        is_bot = True
                except Exception:
                    pass
            prev_bot = int(row["bot_open"] or 0)
            if not is_bot:
                new_bot = 0  # any human open clears the flag permanently
            elif prev_bot == 0 and row["opened_at"]:
                new_bot = 0  # human opened before; later scanner noise must not re-flag
            else:
                new_bot = 1
            def _write_open():
                conn.execute(
                    "UPDATE sent_messages SET opened_at=coalesce(opened_at,?),open_count=coalesce(open_count,0)+1,last_opened_at=?,bot_open=?,user_agent=case when coalesce(user_agent,'')='' then ? else user_agent end WHERE id=?",
                    (ts, ts, new_bot, ua[:500], row["id"]),
                )
                if first_open and not is_bot:
                    record_event(conn, row["dot_number"], "email_opened", "email", row["template_id"], row["sequence_id"], row["recipient"])
                conn.commit()
            db_write_retry(_write_open)
    finally:
        conn.close()
    pixel = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
    return Response(
        content=pixel,
        media_type="image/gif",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
    )


def _ensure_click_events(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS click_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_message_id INTEGER,
            dot_number TEXT,
            token TEXT,
            url TEXT,
            user_agent TEXT,
            bot INTEGER NOT NULL DEFAULT 0,
            created_at TEXT
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_click_events_dot ON click_events(dot_number)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_click_events_msg ON click_events(sent_message_id)")


@router.get("/api/click/{token}")
def track_click(token: str, request: Request, u: str = ""):
    from fastapi.responses import RedirectResponse
    conn = connect()
    valid_token = False
    # decode the intended target up front so the click record captures WHICH link —
    # operator requirement: per-link analytics, not just click counts
    decoded_url = ""
    try:
        decoded_url = base64.urlsafe_b64decode((u + "==").encode()).decode()[:1000]
    except Exception:
        decoded_url = ""
    try:
        _ensure_click_events(conn)
        row = conn.execute("SELECT * FROM sent_messages WHERE tracking_token=?", (token,)).fetchone()
        if row:
            valid_token = True
            ts = now_iso()
            first_click = not row["clicked_at"]
            ua = (request.headers.get("user-agent") or "").strip()
            is_bot = bool(BOT_UA_RE.search(ua))
            if not is_bot and row["created_at"]:
                try:
                    sent_ts = datetime.fromisoformat(str(row["created_at"]).replace("Z", ""))
                    if (datetime.utcnow() - sent_ts).total_seconds() < 90:
                        is_bot = True
                except Exception:
                    pass
            prev_bot = int(row["bot_click"] or 0) if "bot_click" in row.keys() else 0
            if not is_bot:
                new_bot = 0  # human click clears the flag permanently
            elif prev_bot == 0 and row["clicked_at"]:
                new_bot = 0  # human clicked before; later scanner noise must not re-flag
            else:
                new_bot = 1
            def _write_click():
                try:
                    conn.execute(
                        "UPDATE sent_messages SET clicked_at=coalesce(clicked_at,?),click_count=coalesce(click_count,0)+1,bot_click=?,click_user_agent=case when coalesce(click_user_agent,'')='' then ? else click_user_agent end WHERE id=?",
                        (ts, new_bot, ua[:500], row["id"]),
                    )
                except Exception:
                    conn.execute(
                        "UPDATE sent_messages SET clicked_at=coalesce(clicked_at,?),click_count=coalesce(click_count,0)+1 WHERE id=?",
                        (ts, row["id"]),
                    )
                if first_click and not is_bot:
                    record_event(conn, row["dot_number"], "email_clicked", "email", row["template_id"], row["sequence_id"], row["recipient"])
                elif first_click:
                    record_event(conn, row["dot_number"], "email_clicked_bot", "email", row["template_id"], row["sequence_id"], row["recipient"])
                try:
                    conn.execute(
                        "INSERT INTO click_events(sent_message_id,dot_number,token,url,user_agent,bot,created_at) VALUES(?,?,?,?,?,?,?)",
                        (row["id"], row["dot_number"], token, decoded_url, ua[:500], 1 if is_bot else 0, ts),
                    )
                except Exception:
                    pass  # click detail is additive — never lose the count over it
                conn.commit()
            db_write_retry(_write_click)
    finally:
        conn.close()
    if not valid_token:
        return RedirectResponse("https://truck-provider.com", status_code=302)
    target = ""
    try:
        target = base64.urlsafe_b64decode((u + "==").encode()).decode()
    except Exception:
        target = ""
    from urllib.parse import urlparse
    allowed_hosts = {"truck-provider.com", "www.truck-provider.com", "truckprovider.com", "www.truckprovider.com", "portal.truck-provider.com"}
    host = ""
    try:
        if "@" in target or "\\" in target:
            host = ""
        else:
            host = (urlparse(target).hostname or "").lower().rstrip(".")
    except Exception:
        host = ""
    if not target.startswith("https://") or host not in allowed_hosts:
        target = "https://truck-provider.com"
    return RedirectResponse(target, status_code=302)


@router.get("/api/ses/replies/{reply_id}/conversation")
def reply_conversation(reply_id: int, workspace: str = ""):
    conn = connect()
    try:
        reply = conn.execute("SELECT * FROM replies WHERE id=?", (reply_id,)).fetchone()
        if not reply:
            raise HTTPException(404, "reply not found")
        # tenant boundary: the conversation is visible only if the anchor reply belongs
        # to this workspace's mailboxes — same standard as list_replies (OC-7 QWEN-039 proof).
        rws_sql, rws_params = workspace_replies_scope(conn, workspace, "account_email")
        if rws_sql:
            visible = conn.execute("SELECT 1 FROM replies WHERE id=?" + rws_sql, (reply_id, *rws_params)).fetchone()
            if not visible:
                raise HTTPException(404, "reply not found")
        # the CONTENT must be scoped too, not just the anchor: a shared dot_number across
        # workspaces would otherwise expose the other tenant's thread (OC-5 adversarial
        # finding). outbound content scopes through the workspace's sender accounts —
        # workspace 1 also owns legacy unpinned rows (sender_account_id NULL).
        scoped = bool(rws_sql)
        wp_clean = (workspace or "").strip()
        if scoped:
            try:
                wid_c = int(wp_clean)
            except Exception:
                wid_c = -1
            try:
                sa_rows = conn.execute("SELECT id FROM sender_accounts WHERE workspace_id=?", (wid_c,)).fetchall()
                sa_ids = [int(r[0]) for r in sa_rows]
            except Exception:
                sa_ids = []
            if wid_c == 1:
                null_sql = " OR sender_account_id IS NULL"
            else:
                null_sql = ""
            if sa_ids:
                sa_ph = ",".join(["?"] * len(sa_ids))
                sent_scope_sql = f" AND (sender_account_id IN ({sa_ph}){null_sql})"
                sent_scope_params = sa_ids
            else:
                sent_scope_sql = " AND 1=0" if not null_sql else " AND (sender_account_id IS NULL)"
                sent_scope_params = []
        else:
            sent_scope_sql, sent_scope_params = "", []
        sent = rows(
            conn,
            "SELECT id, subject, body, created_at, step_order FROM sent_messages WHERE dot_number=? AND status='sent'" + sent_scope_sql + " ORDER BY created_at ASC LIMIT 100",
            (reply["dot_number"], *sent_scope_params),
        )
        inbound = rows(
            conn,
            "SELECT id, sender, subject, body, snippet, created_at FROM replies WHERE dot_number=? AND id>=0" + rws_sql + " ORDER BY created_at ASC LIMIT 100",
            (reply["dot_number"], *rws_params),
        )
        messages: list[dict[str, Any]] = []
        for sm in sent:
            messages.append({"direction": "out", "subject": sm["subject"], "body": sm["body"], "created_at": sm["created_at"], "step_order": sm["step_order"], "sender": "you"})
        for rp in inbound:
            messages.append({"direction": "in", "subject": rp["subject"], "body": rp["body"] or rp["snippet"], "created_at": rp["created_at"], "sender": rp["sender"]})
        # SMS rows carry no workspace attribution in the schema (lead_sms links by phone only);
        # until lead-level attribution lands they are shown ONLY in the aggregate/legacy view —
        # never in a tenant-scoped view where they could belong to another business.
        if not scoped:
            try:
                ensure_sms_schema(conn)
                for sms in rows(conn, "SELECT direction, body, created_at FROM lead_sms WHERE dot_number=? ORDER BY created_at ASC LIMIT 100", (reply["dot_number"],)):
                    messages.append({"direction": sms["direction"], "subject": "SMS", "body": sms["body"], "created_at": sms["created_at"], "sender": "you (sms)" if sms["direction"] == "out" else reply["sender"], "channel": "sms"})
            except Exception:
                pass
        messages.sort(key=lambda m: m.get("created_at") or "")
        return {"messages": messages, "reply": {"subject": reply["subject"], "body": reply["body"], "created_at": reply["created_at"], "from_email": reply["sender"]}}
    finally:
        conn.close()


@router.post("/api/ses/replies/classify")
def classify_reply(request: Request, payload: dict[str, Any]):
    reply_id = int(payload.get("reply_id") or 0)
    classification = (payload.get("classification") or "").strip().lower()
    if classification not in {"positive", "negative", "not_interested", "wrong_person"}:
        raise HTTPException(status_code=400, detail="classification must be positive, negative, not_interested, or wrong_person")
    email = _resolve_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        _ensure_schema(conn)
        ensure_fmcsa_attached(conn)
        reply = conn.execute("SELECT * FROM replies WHERE id=?", (reply_id,)).fetchone()
        if not reply:
            raise HTTPException(status_code=404, detail="Reply not found")
        _enforce_reply_mutation(conn, reply, email)
        dot = reply["dot_number"]
        ts = now_iso()
        # classification flip invalidates any existing AI draft — a draft written for
        # 'not interested' is wrong-and-dangerous prefilled under 'positive' (nancy dec 23).
        conn.execute("UPDATE replies SET classification=?, drafted_reply=NULL WHERE id=?", (classification, reply_id))
        # narrow auto-resolve: terminal disinterest classifications close the thread
        # (first-resolution-wins — never overwrite an existing resolution timestamp)
        if classification in ("not_interested", "wrong_person"):
            conn.execute(
                "UPDATE replies SET resolved_at=coalesce(resolved_at,?), resolved_by=CASE WHEN resolved_at IS NULL THEN ? ELSE resolved_by END, resolution_type=CASE WHEN resolved_at IS NULL THEN ? ELSE resolution_type END WHERE id=?",
                (ts, email, classification, reply_id),
            )
        lead = conn.execute("SELECT * FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        enrolled = None
        branch_name = ""
        if lead:
            seq = conn.execute("SELECT * FROM sequences WHERE id=?", (lead["sequence_id"],)).fetchone() if lead["sequence_id"] else None
            if classification == "positive":
                # compliance-first (n5-05 OC-16 pin): a positive classification NEVER reactivates
                # a compliance-terminal lead — suppression statuses survive mis-clicks; only an
                # explicit operator un-suppress can reverse them. Enrollment already refuses too.
                if (lead["status"] or "") in ("unsubscribed", "do_not_contact", "suppressed"):
                    record_event(conn, dot, "positive_classify_suppressed_keep", "email", None, None,
                                 f"positive classification recorded but lead stays {lead['status']} — explicit un-suppress required")
                else:
                    conn.execute("UPDATE outreach_leads SET status='positive',updated_at=? WHERE dot_number=?", (ts, dot))
                    branch = seq["positive_sequence_id"] if seq else None
                    if branch:
                        enroll_in_sequence(conn, dot, int(branch), keep_status="positive")
                        enrolled = int(branch)
            elif classification == "negative":
                branch = seq["negative_sequence_id"] if seq else None
                if branch:
                    enroll_in_sequence(conn, dot, int(branch), keep_status="follow_up")
                    enrolled = int(branch)
                else:
                    conn.execute("UPDATE outreach_leads SET status='not_interested',updated_at=? WHERE dot_number=?", (ts, dot))
                    conn.execute("UPDATE send_queue SET status='cancelled',error='negative reply',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
            elif classification == "wrong_person":
                conn.execute("UPDATE outreach_leads SET status='wrong_person',updated_at=? WHERE dot_number=?", (ts, dot))
                conn.execute("UPDATE send_queue SET status='cancelled',error='wrong person',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
            else:
                conn.execute("UPDATE outreach_leads SET status='not_interested',updated_at=? WHERE dot_number=?", (ts, dot))
                conn.execute("UPDATE send_queue SET status='cancelled',error='not interested',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
            if enrolled:
                branch_row = conn.execute("SELECT name FROM sequences WHERE id=?", (enrolled,)).fetchone()
                branch_name = branch_row["name"] if branch_row else ""
        if classification in ("negative", "wrong_person") and "@" in (reply["sender"] or ""):
            try:
                suppress_email(conn, reply["sender"], f"manual {classification} classification")
                record_event(conn, dot, "manual_classify_suppressed", "email", None, None, f"Suppressed {reply['sender']} — manual {classification}")
            except Exception:
                pass
        record_event(conn, dot, f"reply_classified_{classification}", "email", None, None, f"Reply from {reply['sender']} classified {classification}" + (f", enrolled in {branch_name}" if branch_name else ""))
        if classification == "positive":
            import threading

            def _bg_draft(rid: int) -> None:
                try:
                    c2 = connect()
                    try:
                        c2.execute("ATTACH DATABASE ? AS fmcsa", (_fmcsa_path_str(),))
                        rep2 = c2.execute("SELECT * FROM replies WHERE id=?", (rid,)).fetchone()
                        if not rep2:
                            return
                        cols2 = [r[1] for r in c2.execute("PRAGMA table_info(replies)").fetchall()]
                        if "drafted_reply" not in cols2:
                            c2.execute("ALTER TABLE replies ADD COLUMN drafted_reply TEXT")
                            c2.commit()
                        if "drafted_reply" in rep2.keys() and rep2["drafted_reply"]:
                            return
                        ld2 = c2.execute("SELECT legal_name company_name, phy_state state FROM fmcsa.leads WHERE dot_number=?", (rep2["dot_number"],)).fetchone()
                        draft2 = llm_draft_reply(c2, rep2["body"] or rep2["snippet"] or "", (ld2["company_name"] if ld2 else "") or "", (ld2["state"] if ld2 else "") or "", "They replied positively to our outreach.")
                        if draft2:
                            c2.execute("UPDATE replies SET drafted_reply=? WHERE id=?", (draft2, rid))
                            c2.commit()
                    finally:
                        c2.close()
                except Exception:
                    pass

            threading.Thread(target=_bg_draft, args=(reply_id,), daemon=True).start()
        if classification == "positive":
            try:
                comp_row = conn.execute("SELECT legal_name, phone FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
                cname = (comp_row["legal_name"] or dot) if comp_row else dot
                cphone = (comp_row["phone"] or "") if comp_row else ""
                conn.execute("INSERT INTO tasks(dot_number,due_date,note,done,created_at) VALUES(?,?,?,0,?)", (dot, date.today().isoformat(), f"CALL hot lead: {cname} {cphone} — replied positively, strike while hot", now_iso()))
                conn.commit()
            except Exception:
                pass
        conn.commit()
        return {"ok": True, "classification": classification, "enrolled_sequence_id": enrolled, "enrolled_sequence_name": branch_name}
    finally:
        conn.close()


def _reply_workspace_id(conn: sqlite3.Connection, reply) -> int | None:
    """Owning workspace of a reply, attributed by the mailbox it arrived at.
    Legacy rows (empty account_email) predate mailbox attribution and belong to
    workspace 1. A non-empty mailbox with no matching sender account fails CLOSED
    (None) — an unattributable row is never silently treated as legacy."""
    acct = (reply["account_email"] or "").strip().lower()
    if not acct:
        return 1
    row = conn.execute("SELECT workspace_id FROM sender_accounts WHERE lower(sender_email)=?", (acct,)).fetchone()
    if not row:
        return None
    return int(row[0] or 1)


def _enforce_reply_mutation(conn: sqlite3.Connection, reply, email: str) -> None:
    """Tenant boundary for reply state mutations: the actor must hold at least
    analyst role in the workspace that owns the reply's mailbox."""
    from app.workspaces import require_workspace_role
    wid = _reply_workspace_id(conn, reply)
    if wid is None:
        raise HTTPException(status_code=403, detail="reply mailbox is not attributable to any workspace")
    try:
        require_workspace_role(conn, wid, email, "analyst")
    except PermissionError:
        raise HTTPException(status_code=403, detail="not authorized for this workspace")


_RESOLUTION_TYPES = {"resolved", "no_action", "dnc", "not_interested", "wrong_person"}


def _resolve_actor(request) -> str:
    try:
        from app.google_auth import current_email
        return (current_email(request) or "").lower()
    except Exception:
        return ""


@router.post("/api/ses/replies/{reply_id}/resolve")
def resolve_reply(reply_id: int, request: Request, payload: dict[str, Any]):
    """Explicit operator resolution — the thread-closing event. First resolution
    wins: repeated resolves never move the original timestamp (SLA truth)."""
    email = _resolve_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    resolution = (payload.get("resolution") or "resolved").strip().lower()
    if resolution not in _RESOLUTION_TYPES:
        raise HTTPException(status_code=400, detail=f"resolution must be one of {sorted(_RESOLUTION_TYPES)}")
    note = (payload.get("note") or "").strip()[:500]
    def _unit():
        conn = connect()
        _ensure_schema(conn)
        try:
            reply = conn.execute("SELECT id, resolved_at, account_email FROM replies WHERE id=?", (reply_id,)).fetchone()
            if not reply:
                raise HTTPException(status_code=404, detail="Reply not found")
            _enforce_reply_mutation(conn, reply, email)
            ts = now_iso()
            conn.execute(
                """UPDATE replies SET
                   resolved_at=coalesce(resolved_at,?),
                   resolved_by=CASE WHEN resolved_at IS NULL THEN ? ELSE resolved_by END,
                   resolution_type=CASE WHEN resolved_at IS NULL THEN ? ELSE resolution_type END,
                   resolution_note=CASE WHEN resolved_at IS NULL THEN ? ELSE resolution_note END
                   WHERE id=?""",
                (ts, email, resolution, note, reply_id),
            )
            conn.commit()
            row = conn.execute("SELECT id, resolved_at, resolved_by, resolution_type, resolution_note FROM replies WHERE id=?", (reply_id,)).fetchone()
            return dict(row)
        finally:
            conn.close()

    # concurrent resolves race on the sqlite write lock — retry the unit of work
    # (idempotent: first-resolution-wins coalesce) instead of surfacing a 500 (OC-6)
    try:
        return db_write_retry(_unit, attempts=5)
    except sqlite3.OperationalError:
        # retries exhausted: if the winning resolve has landed, the correct answer for
        # the loser is the current first-wins state — it never would have changed anything
        conn2 = connect()
        try:
            row = conn2.execute(
                "SELECT id, resolved_at, resolved_by, resolution_type, resolution_note FROM replies WHERE id=?",
                (reply_id,)).fetchone()
        finally:
            conn2.close()
        if row and row["resolved_at"]:
            return dict(row)
        raise HTTPException(status_code=409, detail="resolution conflict — retry")


@router.post("/api/ses/replies/{reply_id}/reopen")
def reopen_reply(reply_id: int, request: Request):
    """Reopen a resolved thread — clears the resolution markers. The original
    resolved_at is not preserved per design (reopen means the resolution was wrong)."""
    email = _resolve_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    def _unit():
        conn = connect()
        _ensure_schema(conn)
        try:
            reply = conn.execute("SELECT id, resolved_at, account_email FROM replies WHERE id=?", (reply_id,)).fetchone()
            if not reply:
                raise HTTPException(status_code=404, detail="Reply not found")
            _enforce_reply_mutation(conn, reply, email)
            conn.execute(
                "UPDATE replies SET resolved_at=NULL, resolved_by='', resolution_type='', resolution_note='' WHERE id=?",
                (reply_id,),
            )
            conn.commit()
            return {"ok": True, "id": reply_id, "resolved_at": None}
        finally:
            conn.close()

    # same lock-contention class as resolve (n4 OC-3) — retry instead of surfacing 500
    return db_write_retry(_unit, attempts=5)




def thread_sla_map(conn: sqlite3.Connection, workspace_param: str, senders, now=None) -> dict:
    """Response SLA state per thread contact email measured from the LATEST inbound, workspace-scoped on BOTH sides:
    inbound minutes count only replies visible to this workspace, and a response counts
    only when it left through one of this workspace's own sender identities — another
    tenant's mail must never satisfy or age this workspace's threads."""
    from app.sla import sla_state
    senders = sorted({(s or "").strip().lower() for s in senders if (s or "").strip()})
    if not senders:
        return {}
    ph = ",".join(["?"] * len(senders))
    rws_sql, rws_params = workspace_replies_scope(conn, workspace_param, "account_email")
    inbounds = {}
    try:
        # LATEST inbound per sender: the SLA window always tracks the most recent
        # reply awaiting response — a follow-up reopens the window even if an older
        # one was answered (repeat-contact correctness, OC-5 review finding 1)
        for r in conn.execute(
            f"SELECT lower(sender) s, max(created_at) first_in FROM replies WHERE lower(sender) IN ({ph})" + rws_sql + " GROUP BY lower(sender)",
            (*senders, *rws_params),
        ).fetchall():
            inbounds[r[0]] = r[1]
    except Exception:
        return {}
    ows_sql, ows_params = workspace_replies_scope(conn, workspace_param, "sa.sender_email")
    outbound = {}
    try:
        # one batched query instead of per-sender N+1: pull all sends to these
        # recipients at/after the earliest inbound, then pick per-sender in python
        earliest = min(inbounds.values())
        rows = conn.execute(
            f"SELECT lower(sm.recipient) r, sm.created_at c FROM sent_messages sm JOIN sender_accounts sa ON sa.id=sm.sender_account_id "
            f"WHERE lower(sm.recipient) IN ({ph}) AND sm.status='sent' AND sm.created_at>=?" + ows_sql + " ORDER BY sm.created_at",
            (*senders, earliest, *ows_params),
        ).fetchall()
        outbound = {s: None for s in inbounds}
        for recip, cwhen in rows:
            if outbound.get(recip) is None and recip in inbounds and cwhen >= inbounds[recip]:
                outbound[recip] = cwhen
    except Exception:
        outbound = {s: None for s in inbounds}
    out = {}
    for s, first_in in inbounds.items():
        try:
            out[s] = sla_state(first_in, outbound.get(s), now=now)
        except Exception:
            continue
    return out

@router.get("/api/ses/replies")
def list_replies(limit: int = 50, workspace: str = ""):
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        limit = max(1, min(limit, 200))
        rws_sql, rws_params = workspace_replies_scope(conn, workspace, "r.account_email")
        data = rows(
            conn,
            """
            SELECT r.*, l.legal_name company_name, l.company_officer, l.phone lead_phone, l.cell_phone lead_cell,
                   l.power_units lead_trucks, l.phy_state lead_state, l.authority_grant_date,
                   (SELECT count(*) FROM sent_messages sm WHERE sm.dot_number=r.dot_number AND sm.opened_at IS NOT NULL) opens,
                   (SELECT count(*) FROM sent_messages sm WHERE sm.dot_number=r.dot_number AND sm.status='sent') sends,
                   (CASE WHEN r.classification IN ('positive','positive-auto','positive-llm','interested','negotiating')
                         AND NOT EXISTS (SELECT 1 FROM sent_messages sm99 WHERE sm99.dot_number=r.dot_number AND sm99.step_order=99 AND sm99.created_at > r.created_at)
                         THEN 1 ELSE 0 END) positive_unworked
            FROM replies r LEFT JOIN fmcsa.leads l ON l.dot_number=r.dot_number
            WHERE 1=1""" + rws_sql + """
            ORDER BY positive_unworked DESC, r.id DESC LIMIT ?
            """,
            (*rws_params, limit),
        )
        sla = thread_sla_map(conn, workspace, [r.get("sender") for r in data])
        for r in data:
            state = sla.get((r.get("sender") or "").strip().lower())
            if state:
                r["sla"] = state
        rws_sql2, rws_params2 = workspace_replies_scope(conn, workspace, "account_email")
        unread = conn.execute("SELECT count(*) FROM replies WHERE created_at >= clockts('-2 days')" + rws_sql2, rws_params2).fetchone()[0]
        return {"rows": data, "recent_count": int(unread)}
    finally:
        conn.close()


def _period_since(period: str) -> str:
    if period == "today":
        return date.today().isoformat() + "T00:00:00Z"
    if period == "yesterday":
        return (date.today() - timedelta(days=1)).isoformat() + "T00:00:00Z"
    if period == "last7":
        return (date.today() - timedelta(days=7)).isoformat() + "T00:00:00Z"
    if period == "last30":
        return (date.today() - timedelta(days=30)).isoformat() + "T00:00:00Z"
    if period == "week":
        return (date.today() - timedelta(days=date.today().weekday())).isoformat() + "T00:00:00Z"
    if period == "month":
        return date.today().replace(day=1).isoformat() + "T00:00:00Z"
    return "2000-01-01"


def _landing_visits_30d(conn) -> int:
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS landing_visits(day TEXT PRIMARY KEY, visits INTEGER NOT NULL DEFAULT 0)")
        cutoff = (date.today() - timedelta(days=30)).isoformat()
        return int(conn.execute("SELECT coalesce(sum(visits),0) FROM landing_visits WHERE day>=?", (cutoff,)).fetchone()[0] or 0)
    except Exception:
        return 0


def _placement_workspace_filter(conn: sqlite3.Connection, workspace_param: str) -> tuple[str, list]:
    """Probes carry only a sender_email string — scope them through the workspace's sender accounts."""
    wp = (workspace_param or "").strip()
    if not wp or wp == "all":
        return "", []
    try:
        wid = int(wp)
    except Exception:
        return "", []
    if wid == 1:
        return (" AND sender_email IN (SELECT sender_email FROM sender_accounts WHERE workspace_id=1 OR workspace_id IS NULL)", [])
    return (" AND sender_email IN (SELECT sender_email FROM sender_accounts WHERE workspace_id=?)", [wid])


def placement_summary(conn: sqlite3.Connection, workspace_param: str = "") -> dict[str, Any]:
    try:
        ensure_placement_schema(conn)
        pws_sql, pws_params = _placement_workspace_filter(conn, workspace_param)
        rows_ = conn.execute(
            "SELECT result, count(*) n FROM placement_probes WHERE 1=1" + pws_sql + " GROUP BY result",
            (*pws_params,),
        ).fetchall()
        out = {r["result"]: r["n"] for r in rows_}
        recent = rows(conn, "SELECT sender_email, result, folder, substr(sent_at,1,10) day FROM placement_probes WHERE 1=1" + pws_sql + " ORDER BY id DESC LIMIT 14", (*pws_params,))
        by_domain = rows(conn, """
            SELECT substr(sender_email, instr(sender_email,'@')+1) domain,
                   sum(case when result='inbox' then 1 else 0 end) inbox_n,
                   sum(case when result='spam' then 1 else 0 end) spam_n,
                   sum(case when result='pending' then 1 else 0 end) pending_n
            FROM placement_probes WHERE 1=1""" + pws_sql + """ GROUP BY domain ORDER BY domain""", (*pws_params,))
        return {"counts": out, "recent": recent, "by_domain": by_domain}
    except Exception:
        return {"counts": {}, "recent": []}


@router.get("/api/ses/placement-probes")
def placement_probes_history(page: int = 1, page_size: int = 25, workspace: str = ""):
    """Full paginated probe history — ground-truth placement per sender identity."""
    conn = connect()
    try:
        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or 25), 100))
        pws, pwp = workspace_replies_scope(conn, workspace, "sender_email")
        total = conn.execute("SELECT count(*) FROM placement_probes WHERE 1=1" + pws, pwp).fetchone()[0] or 0
        rows_ = rows(
            conn,
            "SELECT sender_email, result, folder, substr(sent_at,1,10) day, substr(sent_at,12,5) time, substr(coalesce(checked_at,''),12,5) checked_time FROM placement_probes WHERE 1=1" + pws + " ORDER BY id DESC LIMIT ? OFFSET ?",
            (*pwp, page_size, (page - 1) * page_size),
        )
        return {"rows": rows_, "total": total, "page": page, "page_size": page_size, "pages": max(1, (total + page_size - 1) // page_size)}
    finally:
        conn.close()


@router.get("/api/ses/analytics")
def ses_analytics(period: str = "all", workspace: str = "", campaign: str = ""):
    since = _period_since(period)
    conn = connect()
    try:
        # every sent_messages surface in this endpoint is sender-attributed and scoped below —
        # each workspace sees its own analytics. (the legacy honest-empty gate predates
        # row-level attribution on these surfaces.)
        aws_sql, aws_params = workspace_scope(conn, workspace)
        _csql, _cparams = _campaign_scope(campaign)
        aws_sql, aws_params = aws_sql + _csql, aws_params + _cparams
        sas_sql, sas_params = _sender_account_scope(workspace)
        per_template = rows(
            conn,
            """
            SELECT coalesce(t.name,'(no template)') template_name, sm.template_id,
                   count(*) sent,
                   sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opened,
                   sum(coalesce(sm.open_count,0)) total_opens,
                   sum(case when sm.clicked_at is not null and coalesce(sm.bot_click,0)=0 then 1 else 0 end) clicked,
                   sum(case when sm.replied_at is not null then 1 else 0 end) replied,
                   sum(case when sm.bounced_at is not null then 1 else 0 end) bounced
            FROM sent_messages sm LEFT JOIN templates t ON t.id=sm.template_id
            WHERE sm.status='sent' AND sm.created_at >= ?""" + aws_sql + """
            GROUP BY sm.template_id ORDER BY sent DESC
            """,
            (since, *aws_params),
        )
        for row in per_template:
            total = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
            row["bounce_rate"] = round(100.0 * int(row["bounced"] or 0) / total, 1) if total else 0.0
            row["click_rate"] = round(100.0 * int(row["clicked"] or 0) / total, 1) if total else 0.0
        try:
            attr_rows = conn.execute(
                """
                SELECT sm.template_id tid,
                       sum(case when ol.status in ('positive','interested') then 1 else 0 end) positives,
                       sum(case when ol.status in ('negotiating','signed','active') then 1 else 0 end) conversions
                FROM (SELECT dot_number, min(created_at) first_at FROM sent_messages
                      WHERE status='sent' AND coalesce(step_order,1)<=1 GROUP BY dot_number) ft
                JOIN sent_messages sm ON sm.dot_number=ft.dot_number AND sm.created_at=ft.first_at AND coalesce(sm.step_order,1)<=1
                LEFT JOIN outreach_leads ol ON ol.dot_number=ft.dot_number
                GROUP BY sm.template_id
                """
            ).fetchall()
            attr = {r["tid"]: (int(r["positives"] or 0), int(r["conversions"] or 0)) for r in attr_rows}
            for row in per_template:
                p, c = attr.get(row.get("template_id"), (0, 0))
                row["positives"] = p
                row["conversions"] = c
        except Exception as _attr_exc:
            print(f"ATTRIBUTION QUERY ERROR: {_attr_exc}", flush=True)
        # two-proportion z-test between the best-reply-rate template and each other (100+ sends each):
        # annotate statistically significant winners instead of letting small-sample noise mislead.
        try:
            import math as _math
            def _zsig(x1: int, n1: int, x2: int, n2: int) -> float:
                if n1 < 30 or n2 < 30:
                    return 0.0
                p1, p2 = x1 / n1, x2 / n2
                pooled = (x1 + x2) / (n1 + n2)
                se = _math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2)) if 0 < pooled < 1 else 0
                if not se:
                    return 0.0
                return (p1 - p2) / se
            eligible = [r for r in per_template if int(r["sent"] or 0) >= 100 and r.get("template_id")]
            if len(eligible) >= 2:
                best = max(eligible, key=lambda r: r["reply_rate"])
                b_rep = int(best["replied"] or 0)
                for r in eligible:
                    if r is best:
                        continue
                    r_rep = int(r["replied"] or 0)
                    z = _zsig(b_rep, int(best["sent"]), r_rep, int(r["sent"]))
                    if z > 1.96:
                        best["significant_winner"] = True
                        r["significantly_worse"] = True
        except Exception as _sig_exc:
            print(f"SIGNIFICANCE TEST ERROR: {_sig_exc}", flush=True)
        per_subject = rows(
            conn,
            """
            SELECT subject, count(*) sent,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when replied_at is not null then 1 else 0 end) replied
            FROM sent_messages WHERE status='sent' AND subject IS NOT NULL AND subject != '' AND created_at >= ?""" + aws_sql + """
            GROUP BY subject ORDER BY sent DESC LIMIT 25
            """,
            (since, *aws_params),
        )
        for row in per_subject:
            total = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
        per_domain_type = rows(
            conn,
            """
            SELECT domtype, count(*) sent, sum(ho) opened, sum(rep) replied FROM (
                SELECT CASE WHEN lower(recipient) LIKE '%@gmail.com' THEN 'gmail'
                            WHEN lower(recipient) LIKE '%@yahoo%' THEN 'yahoo'
                            WHEN lower(recipient) LIKE '%@outlook%' OR lower(recipient) LIKE '%@hotmail%' OR lower(recipient) LIKE '%@live.com' THEN 'outlook'
                            ELSE 'corporate domain' END domtype,
                       case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end ho,
                       case when replied_at is not null then 1 else 0 end rep
                FROM sent_messages WHERE status='sent' AND created_at >= ?""" + aws_sql + """
            ) GROUP BY domtype ORDER BY sent DESC
            """,
            (since, *aws_params),
        )
        for row in per_domain_type:
            total = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
        per_variant = rows(
            conn,
            """
            SELECT v.template_id, v.body_hash, v.sent, v.opened, v.replied,
                   (SELECT substr(body, 1, 90) FROM sent_messages WHERE body_hash=v.body_hash AND template_id=v.template_id AND body IS NOT NULL LIMIT 1) sample
            FROM (
                SELECT template_id, body_hash, count(*) sent,
                       sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                       sum(case when replied_at is not null then 1 else 0 end) replied
                FROM sent_messages
                WHERE status='sent' AND body_hash IS NOT NULL AND body_hash != ''
                  AND created_at >= ?""" + aws_sql + """
                GROUP BY template_id, body_hash HAVING count(*) >= 5
            ) v ORDER BY v.template_id, v.sent DESC
            """,
            (since, *aws_params),
        )
        for row in per_variant:
            total = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
        per_identity = rows(
            conn,
            """
            SELECT sa.sender_email, count(sm.id) sent,
                   sum(case when sm.bounced_at is not null then 1 else 0 end) bounced,
                   sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when sm.replied_at is not null then 1 else 0 end) replied,
                   max(sa.enabled) enabled, max(sa.daily_limit) daily_limit
            FROM sender_accounts sa
            LEFT JOIN sent_messages sm ON sm.sender_account_id=sa.id AND sm.status='sent' AND sm.created_at >= ?
            WHERE sa.provider='ses'""" + sas_sql + """
            GROUP BY sa.id ORDER BY sent DESC
            """,
            (since, *sas_params),
        )
        for row in per_identity:
            total = int(row["sent"] or 0)
            br = 100.0 * int(row["bounced"] or 0) / total if total else 0.0
            orate = 100.0 * int(row["opened"] or 0) / total if total else 0.0
            row["bounce_rate"] = round(br, 1)
            row["open_rate"] = round(orate, 1)
            score = 100
            if total >= 20:
                score -= min(60, br * 20)
                if orate < 2: score -= 20
                elif orate < 5: score -= 10
            row["health_score"] = max(0, round(score))
            row["health"] = "good" if score >= 80 else ("watch" if score >= 55 else "risk")
        totals = conn.execute(
            """
            SELECT count(*) sent,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(coalesce(open_count,0)) total_opens,
                   sum(case when clicked_at is not null and coalesce(bot_click,0)=0 then 1 else 0 end) clicked,
                   sum(case when replied_at is not null then 1 else 0 end) replied,
                   sum(case when bounced_at is not null then 1 else 0 end) bounced,
                   sum(case when complained_at is not null then 1 else 0 end) complained
            FROM sent_messages WHERE status='sent' AND created_at >= ?""" + aws_sql + """
            """,
            (since, *aws_params),
        ).fetchone()
        per_day = rows(
            conn,
            """
            SELECT substr(created_at,1,10) day, count(*) sent,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when replied_at is not null then 1 else 0 end) replied,
                   sum(case when bounced_at is not null then 1 else 0 end) bounced
            FROM sent_messages WHERE status='sent' AND created_at >= clockts('-14 days')""" + aws_sql + """
            GROUP BY day ORDER BY day DESC
            """,
            (*aws_params,),
        )
        queue_stat = dict(conn.execute(
            "SELECT sum(case when sq.status='pending' then 1 else 0 end) pending, sum(case when sq.status='sent' then 1 else 0 end) sent, sum(case when sq.status='failed' then 1 else 0 end) failed, sum(case when sq.status='cancelled' then 1 else 0 end) cancelled FROM send_queue sq LEFT JOIN sender_accounts sa ON sa.id=sq.sender_account_id WHERE 1=1" + sas_sql,
            (*sas_params,),
        ).fetchone())
        per_domain = rows(
            conn,
            """
            SELECT lower(substr(sa.sender_email, instr(sa.sender_email,'@')+1)) domain,
                   count(DISTINCT sa.id) identities,
                   max(sa.enabled) any_enabled,
                   count(sm.id) sent,
                   sum(case when sm.bounced_at is not null then 1 else 0 end) bounced,
                   sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opened
            FROM sender_accounts sa
            LEFT JOIN sent_messages sm ON sm.sender_account_id=sa.id AND sm.status='sent' AND sm.created_at >= ?
            WHERE sa.provider='ses'""" + sas_sql + """
            GROUP BY domain ORDER BY sent DESC
            """,
            (since, *sas_params),
        )
        for row in per_domain:
            total = int(row["sent"] or 0)
            row["bounce_rate"] = round(100.0 * int(row["bounced"] or 0) / total, 1) if total else 0.0
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["status"] = "active" if row["any_enabled"] else "paused"
            try:
                bl_rows = conn.execute("SELECT list_name FROM blacklist_checks WHERE domain=? AND listed=1", (row["domain"],)).fetchall()
                row["blacklisted_on"] = [r["list_name"] for r in bl_rows]
            except Exception:
                row["blacklisted_on"] = []
        step1_sent = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND coalesce(step_order,1)<=1 AND created_at >= ?" + aws_sql, (since, *aws_params)).fetchone()[0]
        rws_sql, rws_params = workspace_replies_scope(conn, workspace, "account_email")
        cls = {(r["classification"] or "unclassified"): r["n"] for r in conn.execute("SELECT classification, count(*) n FROM replies WHERE created_at >= ?" + rws_sql + " GROUP BY classification", (since, *rws_params))}
        dnc = conn.execute("SELECT count(*) FROM outreach_leads WHERE status='do_not_contact'").fetchone()[0]
        inbound_new = conn.execute("SELECT count(*) FROM inbound_leads WHERE status='new'").fetchone()[0]
        inbound_total = conn.execute("SELECT count(*) FROM inbound_leads").fetchone()[0]
        pipe_counts = {(r["status"] or ""): r["n"] for r in conn.execute("SELECT status, count(*) n FROM outreach_leads GROUP BY status")}
        try:
            weekly_gross_total = float(conn.execute("SELECT coalesce(sum(weekly_gross),0) FROM signed_carriers").fetchone()[0] or 0)
        except Exception:
            weekly_gross_total = 0.0
        funnel = {
            "step1_sent": step1_sent,
            "replies": sum(cls.values()),
            "positive": int(cls.get("positive", 0)),
            "negative": int(cls.get("negative", 0)),
            "not_interested": int(cls.get("not_interested", 0)),
            "unclassified": int(cls.get("unclassified", 0)),
            "do_not_contact": dnc,
            "inbound_new": inbound_new,
            "inbound_total": inbound_total,
            "visits_30d": _landing_visits_30d(conn),
            "inbound_30d": int(conn.execute("SELECT count(*) FROM inbound_leads WHERE created_at>=?", ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),)).fetchone()[0] or 0),
            "negotiating": int(pipe_counts.get("negotiating", 0)) + int(pipe_counts.get("interested", 0)),
            "signed": int(pipe_counts.get("signed", 0)) + int(pipe_counts.get("active", 0)),
            "weekly_gross": weekly_gross_total,
        }
        per_week = rows(
            conn,
            """
            SELECT strftime('%Y-W%W', created_at) week, count(*) sent,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when replied_at is not null then 1 else 0 end) replied,
                   sum(case when bounced_at is not null then 1 else 0 end) bounced
            FROM sent_messages WHERE status='sent'""" + aws_sql + """
            GROUP BY week ORDER BY week DESC LIMIT 8
            """,
            (*aws_params,),
        )
        for row in per_week:
            total = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
        per_state: list[dict[str, Any]] = []
        if os.path.exists(_fmcsa_path_str()):
            try:
                ensure_fmcsa_attached(conn)
                per_state = rows(
                    conn,
                    """
                    SELECT coalesce(nullif(l.phy_state,''),'(unknown)') state, count(*) sent,
                           sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opened,
                           sum(case when sm.replied_at is not null then 1 else 0 end) replied,
                           sum(case when sm.bounced_at is not null then 1 else 0 end) bounced
                    FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number = sm.dot_number
                    WHERE sm.status='sent'""" + aws_sql + """
                    GROUP BY state ORDER BY sent DESC LIMIT 12
                    """,
                    (*aws_params,),
                )
                for row in per_state:
                    total = int(row["sent"] or 0)
                    row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
                    row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
            except Exception:
                per_state = []
        per_step = rows(
            conn,
            """
            SELECT coalesce(step_order,0) step_order, count(*) sent,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when replied_at is not null then 1 else 0 end) replied,
                   sum(case when bounced_at is not null then 1 else 0 end) bounced
            FROM sent_messages WHERE status='sent' AND coalesce(step_order,0) < 90""" + aws_sql + """
            GROUP BY step_order ORDER BY step_order
            """,
            (*aws_params,),
        )
        step_names = {0: "Manual/direct", 1: "Step 1 — cold open", 2: "Step 2 — bump", 3: "Step 3 — close-out"}
        for row in per_step:
            total = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / total, 1) if total else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / total, 1) if total else 0.0
            row["label"] = step_names.get(int(row["step_order"]), f"Step {row['step_order']}")
        per_hour = rows(
            conn,
            """
            SELECT substr(created_at,12,2) hour, count(*) sent,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when replied_at is not null then 1 else 0 end) replied
            FROM sent_messages WHERE status='sent'""" + aws_sql + """ GROUP BY hour ORDER BY hour
            """,
            (*aws_params,),
        )
        for row in per_hour:
            t = int(row["sent"] or 0)
            row["open_rate"] = round(100.0 * int(row["opened"] or 0) / t, 1) if t else 0.0
            row["reply_rate"] = round(100.0 * int(row["replied"] or 0) / t, 1) if t else 0.0
        payload = {"period": period, "since": since, "per_template": per_template, "per_subject": per_subject, "per_domain_type": per_domain_type, "per_variant": per_variant, "per_identity": per_identity, "totals": dict(totals) if totals else {}, "per_day": per_day, "queue": queue_stat, "per_domain": per_domain, "funnel": funnel, "placement": placement_summary(conn, workspace), "per_week": per_week, "per_state": per_state, "per_step": per_step, "per_hour": per_hour}
        # tenant-isolation defense in depth (OC-5 adversarial review of the scoping fix):
        # non-legacy workspaces receive ONLY the surfaces whose queries are verifiably
        # workspace-scoped. subsidiary surfaces still on global aggregates are stripped
        # entirely rather than leaked — each returns for a workspace only after its query
        # is migrated and regression-proven. legacy/aggregate viewers (the operator) keep
        # the full payload.
        if not legacy_workspace_view(workspace):
            scoped_keys = {"period", "since", "per_template", "per_subject", "totals", "per_day", "per_step", "per_domain_type", "per_variant", "per_week", "per_state", "per_hour", "per_identity", "per_domain", "queue", "placement"}
            payload = {k: v for k, v in payload.items() if k in scoped_keys}
            payload["detail"] = "workspace-scoped view: subsidiary aggregate surfaces are hidden until their queries are migrated"
        return payload
    finally:
        conn.close()


@router.get("/api/ses/domains")
def list_domain_identities():
    conn = connect()
    try:
        settings = ses_settings(conn)
    finally:
        conn.close()
    try:
        client = ses_client(settings)
        identities = client.list_email_identities(PageSize=100).get("EmailIdentities", [])
        result = []
        for identity in identities:
            name = identity.get("IdentityName")
            entry = {"domain": name, "type": identity.get("IdentityType"), "status": identity.get("VerificationStatus") or identity.get("Status") or "unknown", "verified_for_sending": bool(identity.get("VerifiedForSendingStatus")), "records": []}
            try:
                info = client.get_email_identity(EmailIdentity=name)
                tokens = (info.get("DkimAttributes") or {}).get("Tokens") or []
                entry["dkim_status"] = (info.get("DkimAttributes") or {}).get("Status") or ""
                entry["records"] = [
                    {"type": "CNAME", "name": f"{token}._domainkey.{name}", "value": f"{token}.dkim.amazonses.com"} for token in tokens
                ]
                entry["records"].append({"type": "TXT", "name": f"_dmarc.{name}", "value": "v=DMARC1; p=quarantine; pct=100; adkim=s; aspf=s"})
                entry["records"].append({"type": "TXT", "name": name, "value": "v=spf1 include:amazonses.com ~all"})
            except Exception:
                pass
            result.append(entry)
        return {"identities": result, "region": settings.get("region") or "us-east-2"}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=clean_aws_error(exc))


@router.post("/api/ses/domains")
def create_domain_identity(request: Request, payload: dict[str, Any]):
    require_primary_admin(request)
    domain = (payload.get("domain") or "").strip().lower().rstrip(".")
    if not domain or "." not in domain or "@" in domain:
        raise HTTPException(status_code=400, detail="A bare domain like truckprovider.net is required")
    conn = connect()
    try:
        settings = ses_settings(conn)
    finally:
        conn.close()
    try:
        client = ses_client(settings)
        try:
            client.create_email_identity(EmailIdentity=domain)
        except Exception as exc:
            if "AlreadyExists" not in str(exc):
                raise
        if settings.get("configuration_set"):
            try:
                client.put_email_identity_configuration_set_attributes(EmailIdentity=domain, ConfigurationSetName=settings["configuration_set"])
            except Exception:
                pass
        return list_domain_identities()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=clean_aws_error(exc))


@router.get("/api/ses/messages")
def list_sent_messages(limit: int = 50, workspace: str = ""):
    conn = connect()
    try:
        limit = max(1, min(limit, 200))
        mws, mp = workspace_scope(conn, workspace, "sm.sender_account_id")
        return {"rows": rows(conn, "SELECT sm.*, sa.sender_email sender_email FROM sent_messages sm LEFT JOIN sender_accounts sa ON sa.id=sm.sender_account_id WHERE 1=1" + mws + " ORDER BY sm.id DESC LIMIT ?", (*mp, limit))}
    finally:
        conn.close()


DRAFT_PROMPT = """You are writing a reply for Truck Provider, a flatbed/step-deck dispatch company, to a carrier who replied to a cold outreach email.

Facts you must use accurately (never invent other numbers):
- Carrier keeps 88% of gross; Truck Provider's cut is 12%
- Run under Truck Provider's MC/DOT, active 15 years; flatbed and step-deck only
- Trucks target $12,000-$15,000 weekly gross
- Weekly deductions: trailer rental $275 (maintenance included), insurance (auto+cargo) $375, ELD $50, occupational accident $50, IFTA $25-50, IRP registration $65 (one-time $150 setup). No escrow required.
- Physical damage additional, charged monthly by declared value (~$100/month trailer, ~$200/month tractor)
- Pre-negotiated fuel discounts at a very good rate
- Fleet and safety managers included; discounted tractor/trailer repair shop in Gardner IL plus over-the-road mechanic support
- Contact: Stan, (708) 607-2742, https://truck-provider.com

Their reply:
---
{their_reply}
---

Context: the original outreach offered dispatch services to their company {company_name} in {state}. {extra_context}

Write a short, warm, plain-text reply (3-6 sentences max) in Stan's voice. If they asked a question, answer it using the facts above. If they showed interest, give the deduction breakdown briefly and push toward a phone call. If they said they're not interested or asked to be removed, write exactly: "Thanks for letting me know — I've removed you from the list. Safe miles." Never use emojis, bullet-point overload, or sales hype. Sign off as Stan with the phone number. Output ONLY the reply body, no subject line, no commentary."""


def llm_draft_reply(conn, their_reply: str, company_name: str = "", state: str = "", extra_context: str = "", temperature: float = 0.3) -> str:
    """Draft a reply with the local Ollama model. Returns '' on failure."""
    body_text = re.sub(r"\s+", " ", (their_reply or "")[:2000]).strip()
    if len(body_text) < 3:
        return ""
    prompt = DRAFT_PROMPT.format(
        their_reply=body_text,
        company_name=company_name or "the carrier",
        state=state or "their state",
        extra_context=extra_context or "",
    )
    out = llm_generate(conn, prompt, temperature=temperature, num_predict=300).strip()
    # small local models ignore "no emojis" instructions — enforce deterministically
    out = re.sub(r"[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\u2702-\u27B0\u24C2-\U0001F251]+\s*", "", out).strip()
    if len(out) > 40:
        return out[:4000]
    return ""


@router.post("/api/ses/replies/{reply_id}/draft")
def draft_reply_ai(reply_id: int, request: Request, payload: dict | None = None):
    from app.google_auth import current_email
    email = current_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        rep = conn.execute("SELECT * FROM replies WHERE id=?", (int(reply_id),)).fetchone()
        if not rep:
            raise HTTPException(status_code=404, detail="reply not found")
        _enforce_reply_mutation(conn, rep, email)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(replies)").fetchall()]
        if "drafted_reply" not in cols:
            conn.execute("ALTER TABLE replies ADD COLUMN drafted_reply TEXT")
            conn.commit()
        lead = conn.execute("SELECT legal_name company_name, phy_state state FROM fmcsa.leads WHERE dot_number=?", (rep["dot_number"],)).fetchone()
        opens = conn.execute("SELECT count(*) FROM sent_messages WHERE dot_number=? AND opened_at IS NOT NULL", (rep["dot_number"],)).fetchone()[0]
        extra = f"They opened our emails {opens} time(s)." if opens else ""
        if payload and payload.get("regenerate"):
            extra += " Write a noticeably different variation from a standard reply — different opening line and structure, same facts and offer."
        draft = llm_draft_reply(
            conn,
            rep["body"] or rep["snippet"] or "",
            (lead["company_name"] if lead else "") or "",
            (lead["state"] if lead else "") or "",
            extra,
            temperature=0.85 if (payload and payload.get("regenerate")) else 0.3,
        )
        if not draft:
            raise HTTPException(status_code=503, detail="AI drafting unavailable (local model not responding)")
        conn.execute("UPDATE replies SET drafted_reply=? WHERE id=?", (draft, int(reply_id)))
        conn.commit()
        return {"ok": True, "draft": draft}
    finally:
        conn.close()


@router.post("/api/ses/reply")
def reply_to_carrier(payload: dict[str, Any], request: Request):
    reply_id = int(payload.get("reply_id") or 0)
    body = (payload.get("body") or "").strip()
    if not reply_id or not body:
        raise HTTPException(status_code=422, detail="reply_id and body required")
    from app.google_auth import current_email
    email = current_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        rep = conn.execute("SELECT * FROM replies WHERE id=?", (reply_id,)).fetchone()
        if not rep:
            raise HTTPException(status_code=404, detail="reply not found")
        _enforce_reply_mutation(conn, rep, email)
        dot = rep["dot_number"]
        recipient = rep["sender"]
        settings = ses_settings(conn)
        require_sender(settings)
        last_out = conn.execute(
            "SELECT * FROM sent_messages WHERE dot_number=? AND status='sent' AND coalesce(rfc_message_id,'')!='' ORDER BY id DESC LIMIT 1",
            (dot,),
        ).fetchone()
        account_dict = None
        if last_out and last_out["sender_account_id"]:
            acc = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (last_out["sender_account_id"],)).fetchone()
            if acc:
                account_dict = dict(acc)
        if not account_dict:
            acc = conn.execute("SELECT * FROM sender_accounts WHERE sender_email=?", (rep["account_email"],)).fetchone()
            if acc:
                account_dict = dict(acc)
        if not account_dict:
            fallback = pick_sender_account(conn, settings)
            account_dict = dict(fallback) if fallback else None
        acct_email = (account_dict or {}).get("sender_email") or settings.get("sender_email") or ""
        dom = acct_email.split("@")[-1] if "@" in acct_email else "localhost"
        rfc_id = f"<{secrets.token_urlsafe(18)}@{dom}>"
        headers: dict[str, str] = {"Message-ID": rfc_id}
        refs: list[str] = []
        prior_ids = conn.execute(
            "SELECT rfc_message_id FROM sent_messages WHERE dot_number=? AND status='sent' AND coalesce(rfc_message_id,'')!='' ORDER BY id LIMIT 5",
            (dot,),
        ).fetchall()
        refs.extend(r["rfc_message_id"] for r in prior_ids)
        inbound_id = (rep["inbound_msg_id"] or "").strip() if "inbound_msg_id" in rep.keys() else ""
        if inbound_id:
            headers["In-Reply-To"] = inbound_id
            refs.append(inbound_id)
        elif last_out:
            headers["In-Reply-To"] = last_out["rfc_message_id"]
        if refs:
            headers["References"] = " ".join(refs)
        base_subject = (rep["subject"] or "").strip()
        if not base_subject.lower().startswith("re:"):
            base_subject = "Re: " + (base_subject or "Your flatbed/step-deck question")
        suppressed_reason = recipient_is_suppressed(conn, recipient)
        override = bool(rep.get("admin_override_confirmed"))
        if suppressed_reason and not override:
            raise HTTPException(status_code=400, detail=f"recipient is suppressed ({suppressed_reason}) — reply not sent. Admin may override with explicit confirmation.")
        if suppressed_reason and override:
            user_email = ""
            try:
                user_email = (request.state.user_email if hasattr(request.state, "user_email") else "") or ""
            except Exception:
                user_email = ""
            primary = (get_setting(conn, "primary_admin", "") or "").strip().lower()
            if not primary or (user_email or "").lower() != primary:
                raise HTTPException(status_code=403, detail="only the primary admin can override suppression")
            try:
                from app import authx
                authx.audit(conn, user_email, "suppression_override_reply", f"to {recipient} despite: {suppressed_reason}", "")
                conn.commit()
            except Exception as exc:
                print(f"AUDIT ERROR override: {exc}", file=sys.stderr)
        client = mail_client(settings)
        message_id = send_email(client, settings, recipient, base_subject, body, "", "", account_dict, "", first_send=False, extra_headers=headers, enforce_suppression=not (suppressed_reason and override))
        ts = now_iso()
        conn.execute(
            "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,sender_account_id,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dot, None, None, 99, recipient, base_subject, body, message_id, "", "sent", "", ts, (account_dict or {}).get("id"), rfc_id),
        )
        conn.execute("UPDATE outreach_leads SET last_contacted_at=?,updated_at=? WHERE dot_number=?", (ts, ts, dot))
        # SLA tracking (spec phase 13): durable record of operator response time per reply
        try:
            conn.execute("UPDATE replies SET responded_at=coalesce(responded_at,?), worked_at=? WHERE id=?", (ts, ts, reply_id))
        except Exception:
            pass
        record_event(conn, dot, "manual_reply_sent", "email", None, None, f"Replied to {recipient} from portal")
        conn.commit()
        return {"ok": True, "message_id": message_id, "from": acct_email, "threaded": bool(headers.get("In-Reply-To"))}
    finally:
        conn.close()






@router.get("/api/ses/messages/{message_id}/body")
def sent_message_body(message_id: int):
    conn = connect()
    try:
        row = conn.execute("SELECT subject, body, recipient, created_at FROM sent_messages WHERE id=?", (message_id,)).fetchone()
        if not row:
            raise HTTPException(404, "message not found")
        return {"subject": row["subject"], "body_text": row["body"], "recipient": row["recipient"], "created_at": row["created_at"]}
    finally:
        conn.close()


@router.get("/api/ses/send-progress")
def send_progress(workspace: str = ""):
    conn = connect()
    try:
        spws, spp = workspace_scope(conn, workspace)
        sent = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at>=?" + spws, (ct_midnight_utc(), *spp)).fetchone()[0]
        legacy = legacy_workspace_view(workspace)
        pending_today = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0] if legacy else 0
        cap = 0
        try:
            wp = (workspace or "").strip()
            if wp and wp != "all":
                rows_cap = conn.execute("SELECT * FROM sender_accounts WHERE enabled=1 AND workspace_id=?", (int(wp),)).fetchall()
            else:
                rows_cap = conn.execute("SELECT * FROM sender_accounts WHERE enabled=1").fetchall()
            for r in rows_cap:
                cap += effective_daily_cap(dict(r))
        except Exception:
            pass
        window_open = send_window_open(ses_settings(conn))
        # backlog composition: followups waiting vs first-touches ready — makes the
        # monday compression wave (and its digestion) visible instead of surprising.
        fup_backlog = ft_ready = 0
        if not legacy:
            return {"sent_today": sent, "pending_in_queue": pending_today, "combined_cap": cap, "window_open": bool(send_window_open(ses_settings(conn))),
                    "followup_backlog": 0, "first_touches_ready": 0, "projected_today": None}
        try:
            ensure_fmcsa_attached(conn)
            today_d = date.today().isoformat()
            fup_backlog = conn.execute(
                "SELECT count(*) FROM outreach_leads ol WHERE ol.sequence_id IS NOT NULL AND ol.status IN ('queued','follow_up','positive') AND coalesce(ol.current_step,0) >= 1 AND coalesce(ol.next_follow_up, ?) <= ?",
                (today_d, today_d)).fetchone()[0]
            ft_ready = conn.execute(
                "SELECT count(*) FROM outreach_leads ol WHERE ol.sequence_id IS NOT NULL AND ol.status IN ('queued','follow_up','positive') AND coalesce(ol.current_step,0) = 0 AND coalesce(ol.next_follow_up, ?) <= ?",
                (today_d, today_d)).fetchone()[0]
        except Exception:
            pass
        # pace projection: at the current send rate, where does today end vs capacity?
        # exposes utilization silently wasted by pacing — capacity is the warmup-approved
        # ceiling, and leaving it unspent is pure lost recruiting pipeline.
        projected = None
        try:
            from zoneinfo import ZoneInfo
            now_ct = datetime.now(ZoneInfo("America/Chicago"))
            def _hour(val, default):
                try:
                    return int(str(val or "").split(":")[0])
                except Exception:
                    return default
            sh = _hour(get_setting(conn, "send_window_start"), 5)
            eh = _hour(get_setting(conn, "send_window_end"), 19)
            window_len = max(1, eh - sh)
            elapsed = (now_ct.hour + now_ct.minute / 60.0) - sh
            if window_open and elapsed > 0.5 and sent > 20:
                projected = round(sent * window_len / min(elapsed, window_len))
        except Exception:
            pass
        return {"sent_today": sent, "pending_in_queue": pending_today, "combined_cap": cap, "window_open": bool(window_open),
                "followup_backlog": fup_backlog, "first_touches_ready": ft_ready, "projected_today": projected}
    finally:
        conn.close()

@router.get("/api/ses/operations")
def operations_overview(workspace: str = ""):
    """Spec phase 7: reconciliation waterfall — every funnel stage with mathematically
    consistent counts. No disappearing leads: each stage is a strict subset of the previous."""
    conn = connect()
    try:
        if not legacy_workspace_view(workspace):
            return {"waterfall": [], "kpi": {}, "generated_at": now_iso(), "workspace_empty": True}
        try:
            ensure_fmcsa_attached(conn)
        except Exception:
            pass
        stages = []
        def stage(name, sql, note=""):
            try:
                stages.append({"stage": name, "count": int(conn.execute(sql).fetchone()[0] or 0), "note": note})
            except Exception as exc:
                stages.append({"stage": name, "count": None, "note": "error: " + str(exc)[:80]})
        stage("registry_records", "SELECT count(*) FROM fmcsa.leads")
        stage("single_truck", "SELECT count(*) FROM fmcsa.leads WHERE power_units=1")
        stage("business_qualified", "SELECT count(*) FROM fmcsa.leads WHERE power_units=1 AND fit_category IN ('high_confidence','qualified')")
        stage("with_email", "SELECT count(*) FROM fmcsa.leads WHERE power_units=1 AND fit_category IN ('high_confidence','qualified') AND has_email=1")
        stage("enrolled_ever", "SELECT count(*) FROM outreach_leads")
        stage("unique_carriers_emailed", "SELECT count(DISTINCT dot_number) FROM sent_messages WHERE status='sent'")
        stage("messages_sent", "SELECT count(*) FROM sent_messages WHERE status='sent'")
        stage("delivered_no_bounce", "SELECT count(*) FROM sent_messages WHERE status='sent' AND (bounced_at IS NULL OR bounced_at='')")
        stage("human_opens", "SELECT count(*) FROM sent_messages WHERE status='sent' AND opened_at IS NOT NULL AND coalesce(bot_open,0)=0")
        stage("replies", "SELECT count(*) FROM replies")
        stage("positive_replies", "SELECT count(*) FROM replies WHERE classification LIKE 'positive%'")
        stage("applications", "SELECT count(*) FROM outreach_leads WHERE status IN ('application','negotiating','signed','active')")
        stage("signed", "SELECT count(*) FROM outreach_leads WHERE status IN ('signed','active')")
        # operational kpis
        kpi = {}
        try:
            kpi["sent_today"] = int(conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at>=?", (ct_midnight_utc(),)).fetchone()[0] or 0)
            kpi["pending_queue"] = int(conn.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0] or 0)
            kpi["processing"] = int(conn.execute("SELECT count(*) FROM send_queue WHERE status='processing'").fetchone()[0] or 0)
            kpi["failed_today"] = int(conn.execute("SELECT count(*) FROM send_queue WHERE status='failed' AND updated_at>=?", (ct_midnight_utc(),)).fetchone()[0] or 0)
            kpi["capacity"] = sum(effective_daily_cap(dict(r)) for r in conn.execute("SELECT * FROM sender_accounts WHERE enabled=1").fetchall())
        except Exception:
            pass
        # SLA / speed-to-lead (spec phase 13): positive replies are revenue — time-to-response
        # is the operational metric that decides whether they convert.
        try:
            pos_unworked = conn.execute(
                "SELECT count(*) c, min(created_at) oldest FROM replies WHERE classification LIKE 'positive%' AND responded_at IS NULL"
            ).fetchone()
            kpi["positive_unworked"] = int(pos_unworked["c"] or 0)
            try:
                reasons: dict[str, int] = {}
                cutoff30 = (datetime.utcnow() - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
                for br in conn.execute("SELECT bounce_detail FROM sent_messages WHERE bounced_at IS NOT NULL AND bounced_at >= ? AND coalesce(bounce_detail,'') != ''", (cutoff30,)).fetchall():
                    key = (br["bounce_detail"].split("|", 1)[0] or "unknown").strip() or "unknown"
                    reasons[key] = reasons.get(key, 0) + 1
                kpi["bounce_reasons_30d"] = reasons
            except Exception:
                kpi["bounce_reasons_30d"] = {}
            if pos_unworked["oldest"]:
                try:
                    from datetime import datetime as _dt
                    oldest_dt = _dt.fromisoformat(pos_unworked["oldest"].replace("Z", "+00:00").replace("+00:00", ""))
                    kpi["positive_oldest_wait_hours"] = round((datetime.utcnow() - oldest_dt).total_seconds() / 3600, 1)
                except Exception:
                    pass
            rows_sla = conn.execute(
                "SELECT created_at, responded_at FROM replies WHERE classification LIKE 'positive%' AND responded_at IS NOT NULL"
            ).fetchall()
            if rows_sla:
                deltas = []
                for r in rows_sla:
                    try:
                        from datetime import datetime as _dt
                        c = _dt.fromisoformat((r["created_at"] or "").replace("Z", "").split("+")[0])
                        w = _dt.fromisoformat((r["responded_at"] or "").replace("Z", "").split("+")[0])
                        deltas.append((w - c).total_seconds() / 3600)
                    except Exception:
                        pass
                if deltas:
                    deltas.sort()
                    kpi["positive_median_response_hours"] = round(deltas[len(deltas) // 2], 1)
        except Exception:
            pass
        # resolution SLA (P22): resolution is the thread-closing event, distinct from
        # first response. unresolved = no resolved_at; aging measured from inbound created_at.
        try:
            unresolved = conn.execute(
                "SELECT count(*) c, min(created_at) oldest FROM replies WHERE resolved_at IS NULL OR resolved_at=''"
            ).fetchone()
            kpi["unresolved_replies"] = int(unresolved["c"] or 0)
            pos_unresolved = conn.execute(
                "SELECT count(*) c FROM replies WHERE classification LIKE 'positive%' AND (resolved_at IS NULL OR resolved_at='')"
            ).fetchone()
            kpi["positive_unresolved"] = int(pos_unresolved["c"] or 0)
            if unresolved["oldest"]:
                try:
                    from datetime import datetime as _dt
                    oldest_dt = _dt.fromisoformat(unresolved["oldest"].replace("Z", "").split("+")[0])
                    kpi["oldest_unresolved_hours"] = round((datetime.utcnow() - oldest_dt).total_seconds() / 3600, 1)
                except Exception:
                    pass
            rows_res = conn.execute(
                "SELECT created_at, resolved_at FROM replies WHERE resolved_at IS NOT NULL AND resolved_at != ''"
            ).fetchall()
            if rows_res:
                deltas = []
                for r in rows_res:
                    try:
                        from datetime import datetime as _dt
                        c = _dt.fromisoformat((r["created_at"] or "").replace("Z", "").split("+")[0])
                        w = _dt.fromisoformat((r["resolved_at"] or "").replace("Z", "").split("+")[0])
                        deltas.append((w - c).total_seconds() / 3600)
                    except Exception:
                        pass
                if deltas:
                    deltas.sort()
                    kpi["median_resolution_hours"] = round(deltas[len(deltas) // 2], 1)
        except Exception:
            pass
        # unit economics (spec phase 14): cost per funnel outcome. cost basis is operator-editable
        # (infra_monthly_cost, default ~$75: lightsail + ses + probes); amortized over days since
        # first send. zero-outcome stages report None — never fabricated precision.
        try:
            monthly = float(get_setting(conn, "infra_monthly_cost") or 75)
            first = conn.execute("SELECT min(created_at) f FROM sent_messages WHERE status='sent'").fetchone()["f"]
            if first:
                from datetime import datetime as _dt
                first_dt = _dt.fromisoformat(first.replace("Z", "").split("+")[0])
                days_live = max(1, (datetime.utcnow() - first_dt).days)
                total_cost = monthly * days_live / 30.0
                kpi["cost_total_usd"] = round(total_cost)
                kpi["cost_basis_note"] = f"${monthly}/mo over {days_live}d — edit infra_monthly_cost in settings"
                sent_n = int(conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0] or 0)
                pos_n = int(conn.execute("SELECT count(*) FROM replies WHERE classification LIKE 'positive%'").fetchone()[0] or 0)
                app_n = int(conn.execute("SELECT count(*) FROM outreach_leads WHERE status IN ('application','negotiating','signed','active')").fetchone()[0] or 0)
                sgn_n = int(conn.execute("SELECT count(*) FROM outreach_leads WHERE status IN ('signed','active')").fetchone()[0] or 0)
                kpi["cost_per_send"] = round(total_cost / sent_n, 3) if sent_n else None
                kpi["cost_per_positive"] = round(total_cost / pos_n, 2) if pos_n else None
                kpi["cost_per_application"] = round(total_cost / app_n, 2) if app_n else None
                kpi["cost_per_signed"] = round(total_cost / sgn_n, 2) if sgn_n else None
                # recruiting-funnel economics depth (spec phase 14): onboarding chain,
                # retention cohorts, revenue, ROI and payback. every stage honestly None
                # when it has no data — zero signed carriers is the truthful state today.
                try:
                    docs_n = int(conn.execute("SELECT count(DISTINCT dot_number) FROM lead_documents").fetchone()[0] or 0)
                except Exception:
                    docs_n = 0
                try:
                    ob = conn.execute(
                        """SELECT count(*) total,
                                  sum(CASE WHEN agreement_signed IS NOT NULL AND agreement_signed != '' THEN 1 ELSE 0 END) signed_agreements,
                                  sum(CASE WHEN authority_verified IS NOT NULL AND authority_verified != '' THEN 1 ELSE 0 END) approved,
                                  sum(CASE WHEN first_load IS NOT NULL AND first_load != '' THEN 1 ELSE 0 END) first_loads,
                                  sum(coalesce(revenue,0)) revenue
                           FROM onboarding""").fetchone()
                    ob_total = int(ob["total"] or 0)
                    ob_signed = int(ob["signed_agreements"] or 0)
                    ob_approved = int(ob["approved"] or 0)
                    ob_loads = int(ob["first_loads"] or 0)
                    revenue = float(ob["revenue"] or 0)
                except Exception:
                    ob_total = ob_signed = ob_approved = ob_loads = 0
                    revenue = 0.0
                kpi["applications_started"] = ob_total
                kpi["documents_received"] = docs_n
                kpi["approved_carriers"] = ob_approved
                kpi["first_loads"] = ob_loads
                kpi["revenue_usd"] = round(revenue, 2) if revenue else None
                kpi["cost_per_documented"] = round(total_cost / docs_n, 2) if docs_n else None
                kpi["cost_per_approved"] = round(total_cost / ob_approved, 2) if ob_approved else None
                kpi["cost_per_first_load"] = round(total_cost / ob_loads, 2) if ob_loads else None
                # ROI: contribution margin is operator-configured as a fraction of revenue
                # (lease-purchase margin ~15-25% typical; default conservative 0.20). payback
                # period = total cost / weekly contribution, None until revenue exists.
                try:
                    margin_pct = float(get_setting(conn, "contribution_margin_pct") or 20) / 100.0
                except Exception:
                    margin_pct = 0.20
                if revenue:
                    contribution = revenue * margin_pct
                    kpi["contribution_margin_usd"] = round(contribution, 2)
                    kpi["recruiting_roi_pct"] = round(100.0 * (contribution - total_cost) / total_cost, 1) if total_cost else None
                    first_rev = conn.execute("SELECT min(updated_at) f FROM onboarding WHERE coalesce(revenue,0) > 0").fetchone()
                    if first_rev and first_rev["f"]:
                        from datetime import datetime as _dt2
                        rev_dt = _dt2.fromisoformat(first_rev["f"].replace("Z", "").split("+")[0])
                        rev_days = max(1, (datetime.utcnow() - rev_dt).days)
                        weekly_contrib = contribution / max(1, rev_days / 7.0)
                        kpi["payback_weeks"] = round(total_cost / weekly_contrib, 1) if weekly_contrib > 0 else None
                # retention cohorts: signed carriers still active at 30/60/90 days
                try:
                    for days in (30, 60, 90):
                        cutoff_d = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
                        n_cohort = conn.execute(
                            "SELECT count(*) FROM onboarding WHERE signed_date IS NOT NULL AND signed_date != '' AND signed_date <= ?",
                            (cutoff_d,)).fetchone()[0] or 0
                        if n_cohort:
                            still = conn.execute(
                                """SELECT count(*) FROM onboarding o JOIN outreach_leads ol ON ol.dot_number=o.dot_number
                                   WHERE o.signed_date IS NOT NULL AND o.signed_date != '' AND o.signed_date <= ?
                                   AND ol.status IN ('signed','active')""", (cutoff_d,)).fetchone()[0] or 0
                            kpi[f"retention_{days}d_pct"] = round(100.0 * still / n_cohort, 1)
                        else:
                            kpi[f"retention_{days}d_pct"] = None
                except Exception:
                    pass
        except Exception:
            pass
        return {"waterfall": stages, "kpi": kpi, "generated_at": now_iso()}
    finally:
        conn.close()

def _annotate_inventory_horizons(conn, out_keys: list, shares: dict) -> None:
    """Inventory horizon: days remaining per category at the current intake rate and
    normalized (redistributed) share — makes exhaustion visible weeks before it hits."""
    try:
        daily_intake = int(get_setting(conn, "auto_queue_daily") or 600) or 600
        enabled_shares = {k: v for k, v in shares.items()
                          if v > 0 and any(s["share_key"] == k and s["state"] == "selected" for s in out_keys)}
        total_enabled = sum(enabled_shares.values()) or 1
        for s in out_keys:
            sk = s["share_key"]
            if sk in enabled_shares:
                daily_flow = daily_intake * enabled_shares[sk] / total_enabled
                s["est_daily_intake"] = round(daily_flow)
                s["horizon_days"] = round(s["inventory_untouched"] / daily_flow) if daily_flow > 0 else None
            else:
                s["est_daily_intake"] = 0
                s["horizon_days"] = None
    except Exception:
        pass


@router.get("/api/ses/targeting")
def targeting_overview():
    """Spec phase 2: every FMCSA authority status discovered in the registry, with live
    eligible-inventory counts, operator preference, reputation-hold state, allocation share.
    Raw values preserved; normalization only groups for allocation."""
    conn = connect()
    try:
        try:
            ensure_fmcsa_attached(conn)
        except Exception:
            pass
        raw_statuses: list[dict] = []
        try:
            rows_out = conn.execute(
                """SELECT coalesce(l.authority_status,'') st, count(*) n
                   FROM fmcsa.leads l
                   WHERE l.has_email=1 AND l.power_units=1 AND l.fit_category IN ('high_confidence','qualified')
                   GROUP BY coalesce(l.authority_status,'') ORDER BY n DESC LIMIT 40"""
            ).fetchall()
            for r in rows_out:
                raw_statuses.append({"raw": r["st"] or "(blank)", "inventory": int(r["n"] or 0)})
        except Exception:
            pass
        # untouched (never-contacted) inventory per normalized key — the real remaining pool
        keys = ["active", "pending", "inactive", "withdrawn", "revoked", "suspended", "discontinued", "cancelled", "unknown", "none", "other"]
        out_keys = []
        exact_keys = ("active", "pending", "inactive", "withdrawn", "revoked", "suspended", "discontinued", "cancelled", "unknown")
        for key in keys:
            if key in exact_keys:
                cond = "lower(coalesce(l.authority_status,'')) = '%s'" % key
            elif key == "none":
                cond = "coalesce(l.authority_status,'') = ''"
            else:
                cond = "lower(coalesce(l.authority_status,'')) NOT IN ('active','pending','inactive','withdrawn','revoked','suspended','discontinued','cancelled','unknown','')"
            inv = _cached_untouched_inventory(conn, key, cond)
            share_key = key if key in ("active", "pending", "inactive") else "other"
            hold_raw = (get_setting(conn, "status_hold_" + key) or "").strip()
            # conversion evidence per status (spec phase 14 meets phase 2): carriers
            # contacted and positive replies — the operator allocates better with this
            # visible than with inventory alone. small samples labeled by the count itself.
            conv_sent = conv_pos = 0
            try:
                if key == "none":
                    stcond = "coalesce(l.authority_status,'') = ''"
                elif key == "other":
                    stcond = "lower(coalesce(l.authority_status,'')) NOT IN ('active','pending','inactive','withdrawn','revoked','suspended','')"
                else:
                    stcond = "lower(coalesce(l.authority_status,'')) = '%s'" % key
                conv_sent = int(conn.execute(
                    """SELECT count(DISTINCT sm.dot_number) FROM sent_messages sm
                       JOIN fmcsa.leads l ON l.dot_number = sm.dot_number
                       WHERE sm.status='sent' AND """ + stcond).fetchone()[0] or 0)
                conv_pos = int(conn.execute(
                    """SELECT count(DISTINCT r.dot_number) FROM replies r
                       JOIN fmcsa.leads l ON l.dot_number = r.dot_number
                       WHERE r.classification LIKE 'positive%' AND """ + stcond).fetchone()[0] or 0)
            except Exception:
                pass
            enrolled_n = 0
            try:
                enrolled_n = int(conn.execute(
                    """SELECT count(*) FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
                       WHERE """ + stcond.replace("l.authority_status", "l.authority_status") + """
                       AND ol.status NOT IN ('do_not_contact','not_interested','closed')"""
                ).fetchone()[0] or 0) if key in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended", "none", "other") else 0
            except Exception:
                pass
            seq_mapped = (get_setting(conn, "seq_for_status_" + key) or "").strip()
            out_keys.append({
                "key": key,
                "share_key": share_key,
                "selected": get_setting(conn, "send_status_" + key, "1") in ("1", "true", "yes", "on"),
                "hold": bool(hold_raw),
                "hold_reason": hold_raw,
                "inventory_untouched": inv,
                "enrolled": enrolled_n,
                "carriers_sent": conv_sent,
                "positives": conv_pos,
                "positive_rate": round(100.0 * conv_pos / conv_sent, 2) if conv_sent else None,
                "sequence_mapped": seq_mapped or "(default)",
                "restriction_source": "reputation_hold" if hold_raw else ("operator" if get_setting(conn, "send_status_" + key, "1") not in ("1", "true", "yes", "on") else ""),
                "state": ("restricted" if hold_raw else ("selected" if get_setting(conn, "send_status_" + key, "1") in ("1", "true", "yes", "on") else "not_selected")),
            })
        shares = {k: int(get_setting(conn, "aq_share_" + k) or 0) for k in ("active", "pending", "inactive", "other")}
        _annotate_inventory_horizons(conn, out_keys, shares)
        return {
            "statuses": out_keys,
            "raw_registry_values": raw_statuses,
            "shares": shares,
            "redistribute": get_setting(conn, "aq_redistribute", "1") in ("1", "true", "yes", "on"),
        }
    finally:
        conn.close()


def ensure_campaigns_schema(conn):
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, objective TEXT, statuses_include TEXT, statuses_exclude TEXT, min_fit TEXT, sequence_id INTEGER, enrollment_limit INTEGER, send_schedule TEXT, owner TEXT, active INTEGER DEFAULT 1, version INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT)")
        cols = [r[1] for r in conn.execute("PRAGMA table_info(campaigns)").fetchall()]
        if "stop_conditions" not in cols:
            conn.execute("ALTER TABLE campaigns ADD COLUMN stop_conditions TEXT")
        if "statuses_include" not in cols:
            conn.execute("ALTER TABLE campaigns ADD COLUMN statuses_include TEXT")
        # spec phase 12: historical versions — every state change snapshots the prior row.
        conn.execute("CREATE TABLE IF NOT EXISTS campaign_versions(id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id INTEGER, version INTEGER, snapshot TEXT, changed_by TEXT, change_reason TEXT, created_at TEXT)")
        conn.commit()
    except Exception:
        pass


def snapshot_campaign(conn, campaign_id: int, changed_by: str = "", reason: str = ""):
    """Spec phase 12: immutable version snapshot of the campaign row as it stands now."""
    try:
        row = conn.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        if not row:
            return
        conn.execute(
            "INSERT INTO campaign_versions(campaign_id,version,snapshot,changed_by,change_reason,created_at) VALUES(?,?,?,?,?,?)",
            (campaign_id, row["version"], json.dumps(dict(row)), changed_by, reason, now_iso()))
        conn.commit()
    except Exception:
        pass


def evaluate_campaign_stop_conditions(conn, now_ts: str | None = None) -> list[int]:
    """Spec phase 12: automatic stop conditions, evaluated before enrollment assignment.
    Supported JSON keys in stop_conditions:
      end_date        — ISO date; campaign auto-deactivates once today is past it
      enrollment_cap  — auto-deactivates when members reach the cap
      hold_status     — authority status key; deactivates while a reputation hold is active for it
    Returns the list of campaign ids deactivated this evaluation. Never reactivates —
    reactivation is always an explicit operator decision."""
    deactivated: list[int] = []
    try:
        ensure_campaigns_schema(conn)
        today = (now_ts or now_iso())[:10]
        rows = conn.execute("SELECT * FROM campaigns WHERE active=1 AND stop_conditions IS NOT NULL AND stop_conditions != ''").fetchall()
        for c in rows:
            try:
                cond = json.loads(c["stop_conditions"])
            except Exception:
                continue
            reason = ""
            if cond.get("end_date") and today > str(cond["end_date"])[:10]:
                reason = f"end_date {cond['end_date']} passed"
            elif cond.get("enrollment_cap"):
                members = conn.execute("SELECT count(*) FROM outreach_leads WHERE campaign_id=?", (c["id"],)).fetchone()[0]
                if members >= int(cond["enrollment_cap"]):
                    reason = f"enrollment_cap {cond['enrollment_cap']} reached ({members})"
            elif cond.get("hold_status"):
                if get_setting(conn, f"status_hold_{cond['hold_status']}", "") or get_setting(conn, f"send_status_{cond['hold_status']}", "") == "paused":
                    reason = f"reputation hold active for {cond['hold_status']}"
            if reason:
                snapshot_campaign(conn, c["id"], changed_by="system", reason=f"stop condition: {reason}")
                conn.execute("UPDATE campaigns SET active=0, version=coalesce(version,1)+1, updated_at=? WHERE id=?", (now_iso(), c["id"]))
                conn.commit()
                deactivated.append(c["id"])
    except Exception:
        pass
    return deactivated


@router.get("/api/ses/campaigns")
def list_campaigns(workspace: str = ""):
    """Spec phase 12: campaign entities with live per-campaign funnel stats."""
    conn = connect()
    try:
        if not legacy_workspace_view(workspace):
            return {"campaigns": [], "workspace_empty": True}
        ensure_campaigns_schema(conn)
        rows_out = conn.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        out = []
        for c in rows_out:
            d = dict(c)
            try:
                stats = conn.execute(
                    """SELECT count(*) members,
                              sum(CASE WHEN ol.status IN ('signed','active') THEN 1 ELSE 0 END) signed
                       FROM outreach_leads ol WHERE ol.campaign_id=?""",
                    (c["id"],),
                ).fetchone()
                d["members"] = int(stats["members"] or 0)
                d["signed"] = int(stats["signed"] or 0)
                d["sent"] = int(conn.execute(
                    "SELECT count(*) FROM sent_messages sm JOIN outreach_leads ol ON ol.dot_number=sm.dot_number WHERE ol.campaign_id=? AND sm.status='sent'",
                    (c["id"],),
                ).fetchone()[0] or 0)
                d["replies"] = int(conn.execute(
                    "SELECT count(*) FROM replies r JOIN outreach_leads ol ON ol.dot_number=r.dot_number WHERE ol.campaign_id=?",
                    (c["id"],),
                ).fetchone()[0] or 0)
            except Exception:
                pass
            out.append(d)
        return {"rows": out}
    finally:
        conn.close()


@router.post("/api/ses/campaigns")
def create_campaign(payload: dict[str, Any], request: Request):
    """Create a campaign (admin only — it governs who gets emailed)."""
    require_primary_admin(request)
    conn_ctx = connect()
    try:
        ensure_campaigns_schema(conn_ctx)
        name = (payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name required")
        ts = now_iso()
        cur = conn_ctx.execute(
            "INSERT INTO campaigns(name,objective,statuses_include,statuses_exclude,min_fit,sequence_id,enrollment_limit,send_schedule,owner,active,version,created_at,updated_at,stop_conditions) VALUES(?,?,?,?,?,?,?,?,?,0,1,?,?,?)",
            (name, payload.get("objective") or "", ",".join(payload.get("statuses_include") or []) if isinstance(payload.get("statuses_include"), list) else (payload.get("statuses_include") or ""),
             ",".join(payload.get("statuses_exclude") or []) if isinstance(payload.get("statuses_exclude"), list) else (payload.get("statuses_exclude") or ""),
             payload.get("min_fit") or "", payload.get("sequence_id"), payload.get("enrollment_limit"),
             payload.get("send_schedule") or "", payload.get("owner") or "", ts, ts,
             json.dumps(payload.get("stop_conditions")) if payload.get("stop_conditions") else ""),
        )
        # release-check dec24 CRITICAL: the legacy creation route can never silently activate.
        # every new campaign starts as an INACTIVE workspace-linked draft — no sending, no
        # auto-enrollment, no approval. activation is exclusively the wizard/review flow.
        try:
            from app.workspaces import bootstrap_base_workspaces, ensure_workspace_schema
            ensure_workspace_schema(conn_ctx)
            ws_ids = bootstrap_base_workspaces(conn_ctx)
            wid = int(payload.get("workspace_id") or 0) or int(ws_ids["truck-provider"])
            conn_ctx.execute(
                """INSERT OR IGNORE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,purpose,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (int(cur.lastrowid), wid, "draft", 0, 0, (payload.get("objective") or "")[:120], ts, ts),
            )
        except Exception as _wle:
            print(f"WORKSPACE LINK ERROR (campaign created inactive regardless): {_wle}", flush=True)
        conn_ctx.commit()
        return {"ok": True, "id": cur.lastrowid, "lifecycle": "draft", "active": False}
    finally:
        conn_ctx.close()


@router.post("/api/ses/campaigns/{campaign_id}/toggle")
def toggle_campaign(campaign_id: int, request: Request):
    require_primary_admin(request)
    conn = connect()
    try:
        ensure_campaigns_schema(conn)
        snapshot_campaign(conn, campaign_id, changed_by="operator", reason="manual toggle")
        conn.execute("UPDATE campaigns SET active = 1 - coalesce(active,1), version = coalesce(version,1)+1, updated_at=? WHERE id=?", (now_iso(), campaign_id))
        conn.commit()
        row = conn.execute("SELECT active FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        return {"ok": True, "active": bool(row["active"]) if row else None}
    finally:
        conn.close()


@router.get("/api/ses/campaigns/{campaign_id}/versions")
def campaign_versions_api(campaign_id: int):
    """Spec phase 12: immutable version history of a campaign."""
    conn = connect()
    try:
        ensure_campaigns_schema(conn)
        rows = conn.execute(
            "SELECT * FROM campaign_versions WHERE campaign_id=? ORDER BY id DESC LIMIT 100", (campaign_id,)).fetchall()
        return {"rows": [dict(r) for r in rows]}
    finally:
        conn.close()


def compute_allocation(shares: dict, enabled_keys: set, target: int, inventory: dict) -> dict:
    """Spec phase 3 dry-run simulator core: pure math, no db writes.
    shares: {share_key: configured percent}; enabled_keys: share keys whose fine
    statuses are currently enabled; target: daily intake target; inventory:
    {share_key: untouched inventory count}.
    Returns requested vs effective percentages and projected enrollment per key.
    Handles: nothing selected, zero shares, empty categories, insufficient inventory."""
    keys = ["active", "pending", "inactive", "other"]
    out = {"target": target, "keys": [], "warnings": []}
    if not any(shares.get(k, 0) > 0 for k in keys):
        out["warnings"].append("no categories selected — all shares are zero")
    enabled_selected = {k for k in keys if k in enabled_keys and shares.get(k, 0) > 0}
    if not enabled_selected:
        out["warnings"].append("no enabled categories with a configured share — nothing would enroll")
    total_share = sum(shares.get(k, 0) for k in enabled_selected) or 1
    rows = []
    unspent = 0
    for k in keys:
        requested = shares.get(k, 0)
        enabled = k in enabled_keys and requested > 0
        norm_pct = round(100.0 * requested / total_share, 1) if enabled else 0.0
        alloc = int(target * requested / total_share) if enabled else 0
        inv = int(inventory.get(k, 0) or 0)
        projected = min(alloc, inv) if enabled else 0
        unspent += max(0, alloc - projected) if enabled else (int(target * requested / total_share) if k in enabled_keys else 0)
        rows.append({
            "key": k, "requested_pct": requested, "effective_pct": norm_pct,
            "allocated": alloc if enabled else 0, "inventory": inv,
            "projected": projected, "enabled": bool(enabled),
            "note": ("inventory-capped" if enabled and inv < alloc else
                     "disabled" if k not in enabled_keys else
                     "not selected" if requested == 0 else ""),
        })
    # redistribution pass: unspent budget flows to enabled categories with remaining inventory
    redistributed = 0
    if unspent > 0:
        for r in rows:
            if not r["enabled"] or unspent <= 0:
                continue
            headroom = r["inventory"] - r["projected"]
            if headroom <= 0:
                continue
            extra = min(headroom, unspent)
            r["projected"] += extra
            redistributed += extra
            unspent -= extra
    out["keys"] = rows
    out["total_projected"] = sum(r["projected"] for r in rows)
    out["redistributed"] = redistributed
    out["unspent"] = max(0, unspent)
    return out


def compute_allocation_plan(conn, settings, overrides: dict | None = None) -> dict:
    """ONE planner for preview and execution (spec 04): given the same snapshot, settings and
    budget, both paths consume this identical computation — per-status fill targets, in pass
    order, with inventory caps, redistribution and the daily ceiling applied. Side-effect-free:
    pure evaluation, safe for previews. Enrollment executes these targets against real-time
    per-lead eligibility (blocklist, probes, duplicates); preview reports the projection and
    documents that per-lead realities can only lower actuals, never raise them."""
    overrides = overrides or {}
    # registry unreadable = environment failure, not zero inventory — raise so callers
    # record a FAILED run instead of silently enrolling nothing all day
    conn.execute("SELECT count(*) FROM fmcsa.leads").fetchone()
    # --- shared inputs: capacity, sequence depth, daily target (identical math both paths) ---
    try:
        total_cap = sum(
            effective_daily_cap(dict(a)) if hasattr(a, "keys") else effective_daily_cap(a)
            for a in conn.execute("SELECT * FROM sender_accounts WHERE enabled=1").fetchall()
        )
    except Exception:
        total_cap = 0
    try:
        seq_row = conn.execute("SELECT id FROM sequences WHERE active=1 ORDER BY id LIMIT 1").fetchone()
        steps_depth = int(conn.execute("SELECT count(*) FROM sequence_steps WHERE sequence_id=?", (seq_row[0],)).fetchone()[0] or 7) if seq_row else 7
    except Exception:
        steps_depth = 7
    # capacity-fill controller — the diagnostic must report the SAME number the
    # enrollment path computes, never the old static formula.
    _fill = dynamic_intake_target(conn, settings, total_cap, steps_depth)
    target = max(1, _fill["target"])
    today = date.today().isoformat()
    try:
        already = int(conn.execute("SELECT count(*) FROM outreach_events WHERE event_type='auto_queued' AND substr(created_at,1,10)=?", (today,)).fetchone()[0] or 0)
    except Exception:
        already = 0
    # mirrors enrollment exactly: the dynamic target is already closed-loop over
    # sent/staged work — `already` must never be subtracted (dec31 production defect).
    remaining = max(0, target)

    # --- shares / fine mode / enablement (mirrors enrollment exactly) ---
    share_keys = ["active", "pending", "inactive", "other"]
    shares = {}
    for k in share_keys:
        try:
            shares[k] = max(0, int(overrides.get(k, get_setting(conn, "aq_share_" + k) or 0) or 0))
        except Exception:
            shares[k] = 0
    _fine_to_share = {"active": "active", "pending": "pending", "inactive": "inactive",
                      "withdrawn": "other", "revoked": "other", "suspended": "other",
                      "discontinued": "other", "cancelled": "other", "unknown": "other",
                      "none": "other", "other": "other"}
    fine_shares = {}
    fine_mode = False
    for fk in ("withdrawn", "revoked", "suspended", "none"):
        raw = (str(overrides.get(fk, "")) if fk in overrides else (get_setting(conn, "aq_share_" + fk) or "")).strip()
        if raw:
            fine_mode = True
        try:
            fine_shares[fk] = max(0, int(raw or 0))
        except Exception:
            fine_shares[fk] = 0
    try:
        fine_shares["other"] = max(0, int((str(overrides.get("other")) if "other" in overrides else (get_setting(conn, "aq_share_other") or "")).strip() or 0)) if fine_mode else fine_shares.get("other", 0)
    except Exception:
        pass
    if fine_mode:
        def share_of(fk):
            return shares.get(fk, 0) if fk in ("active", "pending", "inactive") else fine_shares.get(fk, 0)
        enabled_share_keys = {fk for fk in _fine_to_share if status_targeting_enabled(conn, fk) and share_of(fk) >= 0}
        total_share = sum(share_of(fk) for fk in enabled_share_keys if status_targeting_enabled(conn, fk)) or 1
    else:
        def share_of(fk):
            return shares.get(_fine_to_share[fk], 0)
        enabled_share_keys = {_fine_to_share[fk] for fk in _fine_to_share if status_targeting_enabled(conn, fk)}
        total_share = sum(shares.get(k, 0) for k in enabled_share_keys) or 1

    fine_keys = ["active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                 "discontinued", "cancelled", "unknown", "none", "other"]
    redistrib = get_setting(conn, "aq_redistribute", "1") in ("1", "true", "yes", "on")
    fill_keys = [f for f in fine_keys if share_of(f) > 0] if redistrib else []

    # --- inventory per fine status with the enrollment engine's own qualification predicates ---
    try:
        shared_threshold = max(2, int(get_setting(conn, "shared_address_threshold") or 3))
    except Exception:
        shared_threshold = 3
    excl_states = {s.strip().upper() for s in get_setting(conn, "excluded_states", "").split(",") if s.strip()}
    excl_sql = ""
    excl_params: list = []
    if excl_states:
        excl_sql = "AND upper(coalesce(l.phy_state,'')) NOT IN (" + ",".join("?" for _ in excl_states) + ")"
        excl_params = sorted(excl_states)

    def status_sql_for(fine: str) -> str:
        if fine in ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                    "discontinued", "cancelled", "unknown"):
            return f"lower(coalesce(l.authority_status,'')) = '{fine}'"
        if fine == "none":
            return "coalesce(l.authority_status,'') = ''"
        # 'other' = canonical other ONLY: unrecognized/aliased raw values. named statuses with
        # their own buckets are NEVER swept into it — a disabled status cannot enter via Other.
        return "lower(coalesce(l.authority_status,'')) NOT IN ('active','pending','inactive','withdrawn','revoked','suspended','discontinued','cancelled','unknown','') AND coalesce(l.authority_status,'') != ''"

    inventory: dict[str, int] = {}
    # inventory snapshot (production scale: the per-status scans cost 10-60s+ each over a 2.26M-row
    # registry — the preview cannot run them live). fresh snapshot (<26h) is reused; a missing or
    # stale snapshot computes live once and self-heals the cache for every later caller.
    snap_fresh = False
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS inventory_snapshot(status TEXT PRIMARY KEY, eligible_count INTEGER NOT NULL DEFAULT 0, computed_at TEXT NOT NULL DEFAULT '')")
        srow = conn.execute("SELECT value FROM settings WHERE key='inventory_snapshot_ts'").fetchone()
        if srow and srow["value"]:
            age_h = (time.time() - datetime.fromisoformat(srow["value"].replace("Z", "+00:00")).timestamp()) / 3600.0
            snap_fresh = age_h < 26
    except Exception:
        snap_fresh = False
    if snap_fresh:
        try:
            for sr in conn.execute("SELECT status, eligible_count FROM inventory_snapshot").fetchall():
                inventory[sr["status"]] = int(sr["eligible_count"] or 0)
            # the snapshot freezes never-enrolled inventory at compute time — but intake keeps
            # draining it through the day (production dec 30: morning run consumed the pending
            # pool, the reused snapshot still counted it, planner allocated passes into empty
            # inventory and execution found NO_ELIGIBLE_INVENTORY with fallback never engaging).
            # subtract per-status enrollments since the snapshot was computed.
            snap_ts = ""
            try:
                snap_ts = conn.execute("SELECT max(computed_at) FROM inventory_snapshot").fetchone()[0] or ""
            except Exception:
                snap_ts = ""
            if snap_ts and inventory:
                drained: dict[str, int] = {}
                for dr in conn.execute(
                    """SELECT lower(coalesce(l.authority_status,'')) st, count(*) n
                       FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number = ol.dot_number
                       WHERE ol.created_at >= ? GROUP BY 1""",
                    (snap_ts,),
                ).fetchall():
                    drained[_status_key(dr["st"])] = int(dr["n"] or 0)
                for dk, dn in drained.items():
                    if dk in inventory:
                        inventory[dk] = max(0, inventory[dk] - dn)
        except Exception:
            inventory = {}
    if len(inventory) < len(fine_keys):
        inventory = {}
        snap_rows = []
        inv_quality_sql = _lead_quality_sql("l")
        for fine in fine_keys:
            try:
                # CTE-materialized exclusion sets (production timing dec 23: the correlated
                # bounce-history subquery made one status scan take 10+ minutes — 8 statuses
                # never finished, which is why the simulator cache never populated. the CTE
                # version completes in ~45s per status. same predicates, same semantics.)
                q = f"""
                    WITH bounced_domains AS (
                      SELECT lower(substr(recipient, instr(recipient,'@')+1)) d, count(DISTINCT recipient) n
                      FROM sent_messages WHERE bounced_at IS NOT NULL AND bounced_at >= clockts('-90 days') GROUP BY 1
                    ),
                    sent_recipients AS (
                      SELECT DISTINCT lower(recipient) r FROM sent_messages WHERE recipient IS NOT NULL AND recipient != ''
                    ),
                    withdrawn_contacts AS (
                      SELECT lower(contact) c FROM recipient_permissions WHERE contact IS NOT NULL AND contact != '' AND channel='email' AND purpose='recruiting' AND status='withdrawn'
                    )
                    SELECT count(*) FROM fmcsa.leads l
                    WHERE l.has_email=1 AND l.power_units = 1
                      AND l.fit_category IN ('high_confidence','qualified')
                      {excl_sql}
                      AND {status_sql_for(fine)}
                      AND NOT EXISTS (SELECT 1 FROM outreach_leads ol WHERE ol.dot_number=l.dot_number)
                      AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=l.dot_number)
                      AND lower(trim(l.email_address)) NOT IN (SELECT r FROM sent_recipients)
                      AND coalesce((SELECT carriers FROM email_carrier_counts ecc WHERE ecc.email=lower(trim(l.email_address))), 1) < ?
                      AND lower(trim(l.email_address)) NOT IN (SELECT c FROM withdrawn_contacts)
                      AND (lower(substr(l.email_address, instr(l.email_address,'@')+1)) IN ('aol.com','att.net','comcast.net','gmail.com','googlemail.com','hotmail.com','icloud.com','live.com','mac.com','mail.com','me.com','msn.com','outlook.com','proton.me','protonmail.com','sbcglobal.net','verizon.net','yahoo.com','ymail.com','zoho.com')
                        OR coalesce((SELECT n FROM bounced_domains bd WHERE bd.d = lower(substr(l.email_address, instr(l.email_address,'@')+1))), 0) < 2)
                      {inv_quality_sql}
                """
                inventory[fine] = int(conn.execute(q, excl_params + [shared_threshold] if excl_params else (shared_threshold,)).fetchone()[0] or 0)
            except Exception:
                inventory[fine] = 0
            snap_rows.append((fine, inventory[fine]))
        try:
            ts_snap = now_iso()
            for fine, cnt in snap_rows:
                conn.execute("INSERT INTO inventory_snapshot(status,eligible_count,computed_at) VALUES(?,?,?) ON CONFLICT(status) DO UPDATE SET eligible_count=excluded.eligible_count, computed_at=excluded.computed_at", (fine, cnt, ts_snap))
            conn.execute("INSERT INTO settings(key,value) VALUES('inventory_snapshot_ts',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (datetime.utcnow().replace(microsecond=0).isoformat() + "+00:00",))
            conn.commit()
        except Exception:
            pass

    # --- walk the passes exactly as execution does, simulating consumption against inventory ---
    passes: list[dict] = []
    per_status: dict[str, int] = {fk: 0 for fk in fine_keys}
    consumed: dict[str, int] = {}
    simulated_added = 0
    # Operator directive (dec 30): capacity never idles because of status holds. Order of
    # preference: (1) main passes over unheld statuses, (2) fill passes over unheld statuses,
    # (3) held-status fallback passes, (4) held fill passes consuming whatever capacity remains.
    # Holds still shape priority and remain recorded/monitored — they just no longer zero out
    # the day's volume: when enabled pools are exhausted, held pools backfill the remainder.
    held_keys = [f for f in fine_keys if not status_targeting_enabled(conn, f)]
    held_fill_keys = [f for f in fill_keys if f in held_keys]
    pass_order = (
        [(f, False, False) for f in fine_keys]
        + [(f, True, False) for f in fill_keys]
        + [(f, False, True) for f in held_keys]
        + [(f, True, True) for f in held_fill_keys]
    )
    for fine, fill, held_pass in pass_order:
        if simulated_added >= remaining:
            break
        if not held_pass and not status_targeting_enabled(conn, fine):
            continue
        share_key = fine if fine_mode else (fine if fine in ("active", "pending", "inactive") else "other")
        budget = (remaining - simulated_added) if fill else (round(remaining * share_of(fine) / total_share) - consumed.get(share_key, 0))
        if budget <= 0:
            continue
        take = max(0, min(budget, inventory.get(fine, 0), remaining - simulated_added))
        # consume inventory across passes — once a carrier is allocated in the main pass the
        # fill pass cannot count them again, exactly as execution's NOT EXISTS clauses re-exclude
        inventory[fine] = inventory.get(fine, 0) - take
        consumed[share_key] = consumed.get(share_key, 0) + take
        simulated_added += take
        per_status[fine] = per_status.get(fine, 0) + take
        if take:
            passes.append({"status": fine, "fill_pass": fill, "held_fallback": held_pass,
                           "budget": budget, "inventory": inventory.get(fine, 0), "planned": take})

    unused = remaining - simulated_added
    return {
        "target": target, "already_enrolled_today": already, "remaining_budget": remaining,
        "total_projected": simulated_added, "per_status": per_status, "passes": passes,
        "inventory": inventory, "fine_mode": fine_mode, "redistribute": redistrib,
        "total_capacity": total_cap, "sequence_depth": steps_depth,
        "unused_budget": unused,
        "unused_reason": ("inventory exhausted in selected statuses" if unused and simulated_added else
                          ("no enabled status has positive share and inventory" if unused else "")),
    }


def refresh_simulator_cache() -> None:
    """Compute the allocation preview off the request path. Reuses the endpoint itself with
    _force_compute so the cached response is byte-identical in fidelity to a live one.
    Single-flight: contended production scans can take minutes — overlapping warms never pile up."""
    try:
        lc = connect()
        try:
            row = lc.execute("SELECT value FROM settings WHERE key='allocation_simulator_warming'").fetchone()
            if row and row["value"]:
                try:
                    if time.time() - float(row["value"]) < 900:
                        return  # another warm in flight (15-min stale lock self-heals)
                except (TypeError, ValueError):
                    pass
            lc.execute(
                "INSERT INTO settings(key,value,updated_at) VALUES('allocation_simulator_warming',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (str(time.time()), now_iso()),
            )
            lc.commit()
        finally:
            lc.close()
        try:
            t0 = time.time()
            allocation_simulator(_force_compute=True)
            print(f"SIMULATOR CACHE warmed in {round(time.time()-t0,1)}s", flush=True)
        finally:
            lc2 = connect()
            try:
                lc2.execute("DELETE FROM settings WHERE key='allocation_simulator_warming'")
                lc2.commit()
            finally:
                lc2.close()
    except Exception as exc:
        print(f"SIMULATOR CACHE ERROR: {exc}", flush=True)


@router.get("/api/ses/allocation-simulator")
def allocation_simulator(share_active: int | None = None, share_pending: int | None = None,
                         share_inactive: int | None = None, share_other: int | None = None,
                         _force_compute: bool = False):
    """Spec 04 unified preview: thin wrapper over compute_allocation_plan — the SAME computation
    enrollment executes. What-if overrides flow into the planner identically to saved settings."""
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        settings = ses_settings(conn)
        overrides: dict = {}
        whatif = False
        for k, v in {"active": share_active, "pending": share_pending, "inactive": share_inactive, "other": share_other}.items():
            if v is not None:
                overrides[k] = max(0, int(v))
                whatif = True
        # preview cache (production: inventory scans take 10-60s+ at registry scale). fresh cache
        # is served with its honest age; a cold/stale cache NEVER computes on the request path —
        # it kicks a background warm and the UI retries. what-if always computes fresh.
        if not whatif and not _force_compute:
            try:
                crow = conn.execute("SELECT value FROM settings WHERE key='allocation_simulator_cache'").fetchone()
                if crow and crow["value"]:
                    cached = json.loads(crow["value"])
                    age = time.time() - float(cached.get("computed_epoch", 0))
                    if age < 1800:
                        cached["cache_age_seconds"] = int(age)
                        cached["cached"] = True
                        return cached
            except Exception:
                pass
            try:
                import threading as _thr
                _thr.Thread(target=refresh_simulator_cache, daemon=True).start()
            except Exception:
                pass
            return {"computing": True, "keys": [], "total_projected": 0, "target": 0,
                    "as_of": now_iso(), "whatif": False, "fine_mode": False, "warnings": [],
                    "capacity": 0, "redistributed": 0, "unspent": 0}
        plan = compute_allocation_plan(conn, settings, overrides)
        fine_order = ["active", "pending", "inactive", "withdrawn", "revoked", "suspended", "none", "other"]
        # requested shares as the planner resolved them
        shares = {}
        for k in ("active", "pending", "inactive", "other"):
            try:
                shares[k] = max(0, int(overrides.get(k, get_setting(conn, "aq_share_" + k) or 0) or 0))
            except Exception:
                shares[k] = 0
        rows = []
        total_planned = max(1, int(plan["total_projected"] or 0))
        for fk in fine_order:
            inv = int(plan["inventory"].get(fk, 0) or 0)
            planned = int(plan["per_status"].get(fk, 0) or 0)
            requested = shares.get(fk, 0) if fk in shares else next((int(p.get("budget", 0)) for p in plan["passes"] if p["status"] == fk and not p["fill_pass"]), 0)
            enabled = status_targeting_enabled(conn, fk)
            # effective share = the status's real slice of projected enrollment after
            # normalization, redistribution and inventory caps — the honest number, not 0.
            effective = round(100.0 * planned / total_planned, 1) if plan["total_projected"] else 0.0
            rows.append({
                "key": fk, "requested_pct": requested, "effective_pct": effective,
                "allocated": planned, "inventory": inv, "projected": planned,
                "enabled": bool(enabled),
                "note": ("inventory-capped" if enabled and planned and inv <= planned else
                         "disabled" if not enabled else ""),
            })
        if not plan["fine_mode"]:
            # pooled display: collapse fine keys into their share buckets for the operator table
            pooled: dict = {}
            for r in rows:
                bk = r["key"] if r["key"] in ("active", "pending", "inactive") else "other"
                acc = pooled.setdefault(bk, {"key": bk, "requested_pct": 0, "effective_pct": 0, "allocated": 0,
                                             "inventory": 0, "projected": 0, "enabled": False, "note": ""})
                acc["inventory"] += r["inventory"]
                acc["projected"] += r["projected"]
                acc["allocated"] += r["allocated"]
                acc["enabled"] = acc["enabled"] or r["enabled"]
            for bk, acc in pooled.items():
                acc["requested_pct"] = shares.get(bk, 0)
                acc["effective_pct"] = round(100.0 * acc["projected"] / total_planned, 1) if plan["total_projected"] else 0.0
            rows = [pooled.get(k) for k in ("active", "pending", "inactive", "other") if k in pooled]
        fill_planned = sum(int(p["planned"]) for p in plan["passes"] if p["fill_pass"])
        warnings = []
        if plan["unused_budget"] and plan["unused_reason"]:
            warnings.append(f"{plan['unused_budget']} slots unused — {plan['unused_reason']}")
        out = {
            "target": plan["remaining_budget"], "keys": rows, "warnings": warnings,
            "total_projected": plan["total_projected"], "redistributed": fill_planned,
            "unspent": plan["unused_budget"], "capacity": plan["total_capacity"],
            "as_of": now_iso(), "whatif": whatif, "fine_mode": plan["fine_mode"],
        }
        if not whatif:
            try:
                store = dict(out)
                store["computed_epoch"] = time.time()
                conn.execute(
                    "INSERT INTO settings(key,value,updated_at) VALUES('allocation_simulator_cache',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (json.dumps(store), now_iso()),
                )
                conn.commit()
            except Exception:
                pass
        return out
    finally:
        conn.close()


def _cached_untouched_inventory(conn, key: str, cond: str) -> int:
    """Spec phase 16: untouched-inventory counts cost ~1.5s each over the 2.26M-row
    registry and only meaningfully change at enrollment/ingest time. Cache per-status
    counts in settings with a 6h TTL; the enrollment path bumps the stamp to refresh."""
    try:
        import time as _t
        cache_raw = get_setting(conn, "inv_cache_json") or ""
        cache_ts = float(get_setting(conn, "inv_cache_ts") or 0)
        if cache_raw and (_t.time() - cache_ts) < 6 * 3600:
            try:
                cached = json.loads(cache_raw)
                if key in cached:
                    return int(cached[key])
            except Exception:
                pass
        inv = int(conn.execute(
            """SELECT count(*) FROM fmcsa.leads l
               WHERE l.has_email=1 AND l.power_units=1 AND l.fit_category IN ('high_confidence','qualified')
               AND %s
               AND NOT EXISTS (SELECT 1 FROM outreach_leads ol WHERE ol.dot_number=l.dot_number)
               AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=l.dot_number)
                  AND NOT EXISTS (SELECT 1 FROM sent_messages sme WHERE lower(sme.recipient)=lower(trim(l.email_address)))""" % cond
        ).fetchone()[0] or 0)
        try:
            cached = json.loads(cache_raw) if cache_raw else {}
        except Exception:
            cached = {}
        cached[key] = inv
        # when every key is fresh, reset the timestamp; partial updates keep aging
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('inv_cache_json',?,clockts())", (json.dumps(cached),))
        if len(cached) >= 8 or not cache_raw:
            conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('inv_cache_ts',?,clockts())", (str(_t.time()),))
        conn.commit()
        return inv
    except Exception:
        return 0


def invalidate_inventory_cache(conn) -> None:
    try:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('inv_cache_ts','0',clockts())")
        conn.commit()
    except Exception:
        pass


@router.get("/api/ses/domain-health")
def domain_health(workspace: str = ""):
    """Spec phase 8: consolidated per-domain deliverability health. Combines the daily
    auth-check cache (SPF/DKIM/DMARC against real SES selectors), per-domain bounce /
    complaint / unsubscribe rates from actual send events, controlled probe placement,
    monitoring confidence and concrete remediation. Read-only; never sends anything."""
    conn = connect()
    try:
        wp = (workspace or "").strip()
        if wp and wp != "all":
            try:
                rows = conn.execute("SELECT * FROM sender_accounts WHERE workspace_id=?", (int(wp),)).fetchall()
            except Exception:
                rows = []
        else:
            rows = conn.execute("SELECT * FROM sender_accounts").fetchall()
        domains: dict[str, dict] = {}
        for a in rows:
            em = (a["sender_email"] or "")
            dom = em.split("@")[-1].lower() if "@" in em else ""
            if not dom:
                continue
            d = domains.setdefault(dom, {"domain": dom, "accounts": 0, "enabled_accounts": 0,
                                         "sent_30d": 0, "hard_bounces": 0, "complaints": 0, "unsubs": 0})
            d["accounts"] += 1
            if a["enabled"]:
                d["enabled_accounts"] += 1
        # latest auth-check per domain (daily job writes these; data freshness exposed)
        try:
            for r in conn.execute(
                """SELECT domain, spf, dkim, dmarc, checked_at FROM domain_auth_checks
                   WHERE id IN (SELECT max(id) FROM domain_auth_checks GROUP BY domain)""").fetchall():
                d = domains.setdefault(r["domain"], {"domain": r["domain"], "accounts": 0, "enabled_accounts": 0,
                                                     "sent_30d": 0, "hard_bounces": 0, "complaints": 0, "unsubs": 0})
                d["spf"], d["dkim"], d["dmarc"], d["auth_checked_at"] = r["spf"], r["dkim"], r["dmarc"], r["checked_at"]
        except Exception:
            pass
        # per-domain send outcomes, trailing 30d, attributed via sender account
        for dom, d in domains.items():
            try:
                acct_ids = [a["id"] for a in rows if (a["sender_email"] or "").lower().endswith("@" + dom)]
                if not acct_ids:
                    continue
                qmarks = ",".join("?" * len(acct_ids))
                # controlled clock (spec phase 18): cutoff computed in python, never sql-now
                from datetime import timedelta as _td
                cutoff = (datetime.utcnow() - _td(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
                sent = conn.execute(
                    f"SELECT count(*) FROM sent_messages WHERE sender_account_id IN ({qmarks}) AND status='sent' AND created_at >= ?",
                    acct_ids + [cutoff]).fetchone()[0] or 0
                bounced = conn.execute(
                    f"SELECT count(*) FROM sent_messages WHERE sender_account_id IN ({qmarks}) AND bounced_at IS NOT NULL AND created_at >= ?",
                    acct_ids + [cutoff]).fetchone()[0] or 0
                compl = conn.execute(
                    f"SELECT count(*) FROM sent_messages WHERE sender_account_id IN ({qmarks}) AND complained_at IS NOT NULL AND created_at >= ?",
                    acct_ids + [cutoff]).fetchone()[0] or 0
                d["sent_30d"], d["hard_bounces"], d["complaints"] = int(sent), int(bounced), int(compl)
                d["bounce_rate"] = round(100.0 * bounced / sent, 2) if sent else None
                d["complaint_rate"] = round(100.0 * compl / sent, 3) if sent else None
            except Exception:
                pass
            # round-5 A4: unsubscribes attributed to the domain's sends — real events only,
            # windowed to the same trailing 30 days as the other domain outcomes
            try:
                unsubs = conn.execute(
                    "SELECT count(*) FROM unsubscribe_events WHERE sender_domain=? AND created_at >= ?",
                    (dom, cutoff)).fetchone()[0] or 0
                d["unsubs"] = int(unsubs)
                d["unsub_rate"] = round(100.0 * unsubs / d["sent_30d"], 2) if d["sent_30d"] else None
            except Exception:
                pass
            # controlled probe placement (seed_results when the probe subsystem has run)
            try:
                pr = conn.execute(
                    """SELECT placement, count(*) n FROM seed_results WHERE domain=? GROUP BY placement""", (dom,)).fetchall()
                tot = sum(int(x["n"]) for x in pr)
                inbox = sum(int(x["n"]) for x in pr if (x["placement"] or "").lower() == "inbox")
                spam = sum(int(x["n"]) for x in pr if (x["placement"] or "").lower() == "spam")
                if tot:
                    d["probe_inbox"], d["probe_spam"], d["probe_total"] = inbox, spam, tot
            except Exception:
                pass
            # confidence + remediation
            conf = "low"
            if d.get("sent_30d", 0) >= 500 and d.get("auth_checked_at"):
                conf = "high"
            elif d.get("sent_30d", 0) >= 50:
                conf = "medium"
            d["monitoring_confidence"] = conf
            rem = []
            if d.get("spf") and d["spf"] != "pass":
                rem.append("fix SPF: " + str(d["spf"]))
            if d.get("dkim") and d["dkim"] != "pass":
                rem.append("fix DKIM: " + str(d["dkim"]))
            if d.get("dmarc") and d["dmarc"] != "pass":
                rem.append("publish DMARC record (v=DMARC1; p=quarantine)")
            if not d.get("auth_checked_at"):
                rem.append("no auth check yet — runs daily at 05:00 UTC")
            br = d.get("bounce_rate")
            if br is not None and br >= 3:
                rem.append(f"bounce rate {br}% above 3% ceiling — tighten intake filters")
            if d.get("enabled_accounts", 0) == 0 and d.get("accounts", 0) > 0:
                rem.append("all sender accounts on this domain are disabled")
            d["remediation"] = rem
        return {"domains": sorted(domains.values(), key=lambda x: x["domain"]), "as_of": now_iso()}
    finally:
        conn.close()


@router.get("/api/ses/enrollment-runs")
def enrollment_runs_api(limit: int = 30, workspace: str = ""):
    """Enrollment run history — every automatic replenishment is auditable."""
    conn = connect()
    try:
        if not legacy_workspace_view(workspace):
            return {"rows": []}
        rows_out = conn.execute(
            "SELECT * FROM enrollment_runs ORDER BY id DESC LIMIT ?", (min(100, max(1, limit)),)).fetchall()
        return {"rows": [dict(r) for r in rows_out]}
    finally:
        conn.close()

@router.get("/api/acquisition-health")
def acquisition_health_api(workspace: str = ""):
    if not legacy_workspace_view(workspace):
        return {"generated_at": now_iso(), "read_only": True, "recent_runs": [], "workspace_empty": True}
    """M1D: one read-only instrument panel for the automatic acquisition loop — worker
    heartbeat, registry freshness, expected next run vs actual last success, run ids,
    candidate counts, age of the oldest due row and the retry schedule. a stalled loop
    must be visible here before it becomes a zero-send day."""
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        out: dict = {"generated_at": now_iso(), "read_only": True}
        # last runs + last success
        try:
            runs = conn.execute("SELECT * FROM enrollment_runs ORDER BY id DESC LIMIT 20").fetchall()
            out["recent_runs"] = [
                {"id": r["id"], "trigger": r["trigger"], "state": r["state"], "enrolled": r["enrolled"],
                 "started_at": r["started_at"], "finished_at": r["finished_at"], "error": (r["error"] or "")[:200]}
                for r in runs[:5]
            ]
            last_success = next((r for r in runs if r["state"] in ("SUCCESS", "NO_ELIGIBLE_INVENTORY")), None)
            out["last_successful_run"] = ({"id": last_success["id"], "state": last_success["state"],
                                           "finished_at": last_success["finished_at"],
                                           "enrolled": last_success["enrolled"]} if last_success else None)
            stuck = [r for r in runs if r["state"] == "RUNNING"]
            out["stuck_running_runs"] = len(stuck)
        except Exception as e:
            out["enrollment_runs_error"] = str(e)[:160]
        # expected next run: the scheduler fires at the configured hour when today's stamp is missing
        try:
            today = now_iso()[:10]
            stamp = (get_setting(conn, "last_auto_queue_date") or "")
            out["today_enrollment_completed"] = stamp == today
            hour = (get_setting(conn, "auto_queue_hour") or "4").strip() or "4"
            out["expected_next_run"] = (f"tomorrow {int(hour):02d}:30 local scheduler time" if stamp == today
                                        else f"today at next scheduler check (overdue — stamp missing for {today})")
        except Exception:
            pass
        # registry freshness
        try:
            reg = conn.execute("SELECT max(coalesce(qualifying_date,'')) newest, count(*) total FROM fmcsa.leads").fetchone()
            out["registry"] = {"newest_qualifying_date": reg["newest"], "total_rows": int(reg["total"] or 0)}
        except Exception as e:
            out["registry"] = {"error": str(e)[:160]}
        # due-row pressure: how old is the oldest work waiting to send
        try:
            due = conn.execute(
                "SELECT count(*) n, min(scheduled_at) oldest FROM send_queue WHERE status='pending' AND scheduled_at<=?",
                (now_iso(),),
            ).fetchone()
            out["due_rows"] = {"count": int(due["n"] or 0), "oldest_scheduled_at": due["oldest"]}
            if due["oldest"]:
                try:
                    age_h = round((time.time() - datetime.fromisoformat(str(due["oldest"]).replace("Z", "+00:00")).timestamp()) / 3600.0, 1)
                    out["due_rows"]["oldest_age_hours"] = age_h
                except Exception:
                    pass
        except Exception as e:
            out["due_rows_error"] = str(e)[:160]
        # retry schedule: rows waiting on a retry and their next attempt times
        try:
            retry = conn.execute(
                "SELECT count(*) n, min(scheduled_at) next FROM send_queue WHERE status='pending' AND attempts>0 AND scheduled_at>?",
                (now_iso(),),
            ).fetchone()
            out["retry_schedule"] = {"rows_waiting": int(retry["n"] or 0), "next_retry_at": retry["next"]}
        except Exception:
            pass
        # worker heartbeat: the send loop writes no heartbeat row — the freshest evidence of a
        # live worker is recent queue movement. surface it honestly labeled as such.
        try:
            hb = conn.execute("SELECT max(updated_at) latest FROM send_queue").fetchone()
            out["worker_activity_latest_queue_mutation"] = hb["latest"] if hb else None
        except Exception:
            pass
        out["candidate_supply_note"] = ("per-status candidate counts live in /api/targeting-overview inventory "
                                        "and /api/volume-diagnostic stages — this panel aggregates loop health only.")
        return out
    finally:
        conn.close()


@router.get("/api/sender-health")
def sender_health_api():
    """M2.5: ONE sender-health view over the existing components — per sending identity and
    domain: handoff attempts, acceptances, recipient-server outcomes, bounces, complaints,
    unsubscribes and qualified replies, with denominator-separated rates. honest gaps labeled:
    no delivery event means delivery UNKNOWN, never assumed; placement sampling is separate
    from acceptance evidence."""
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        out: dict = {"generated_at": now_iso(), "read_only": True, "senders": [], "domains": [],
                     "honest_gaps": ["no recipient-server delivery event exists for most sends — delivery is UNKNOWN, not assumed",
                                      "open pixels measure machine+human activity; they are not placement evidence"]}
        # per-sender 7/30-day outcome breakdown
        _sa_cols = {c[1] for c in conn.execute("PRAGMA table_info(sender_accounts)").fetchall()}
        _sel = "id, label, sender_email, enabled, daily_limit" + (", workspace_id" if "workspace_id" in _sa_cols else "")
        for acct in conn.execute(f"SELECT {_sel} FROM sender_accounts ORDER BY id").fetchall():
            row = {"id": acct["id"], "label": acct["label"], "sender_email": acct["sender_email"],
                   "enabled": bool(acct["enabled"]), "configured_daily_limit": acct["daily_limit"],
                   "workspace_id": acct["workspace_id"] if "workspace_id" in acct.keys() else None}
            for days, key in ((7, "d7"), (30, "d30")):
                try:
                    stats = conn.execute(
                        """SELECT count(*) sends,
                                  sum(case when bounced_at is not null then 1 else 0 end) bounces,
                                  sum(case when complained_at is not null then 1 else 0 end) complaints,
                                  sum(case when replied_at is not null then 1 else 0 end) replies
                           FROM sent_messages WHERE sender_account_id=? AND status='sent' AND created_at >= clockts(?)""",
                        (acct["id"], f"-{days} days"),
                    ).fetchone()
                    sends = int(stats["sends"] or 0)
                    # round-5 A4: unsubscribes count ONLY real attributed unsubscribe events —
                    # never inferred from blocklist rows, bounces, complaints or link visits.
                    # unavailable evidence reports as zero with the gap honestly labeled.
                    try:
                        unsubs = conn.execute(
                            "SELECT count(*) FROM unsubscribe_events WHERE sender_account_id=? AND created_at >= clockts(?)",
                            (acct["id"], f"-{days} days"),
                        ).fetchone()[0] or 0
                    except Exception:
                        unsubs = 0
                    row[key] = {
                        "sends": sends,
                        "hard_bounces": int(stats["bounces"] or 0),
                        "complaints": int(stats["complaints"] or 0),
                        "unsubscribes": int(unsubs),
                        "replies": int(stats["replies"] or 0),
                        "bounce_rate": round(100.0 * int(stats["bounces"] or 0) / sends, 2) if sends else None,
                        "complaint_rate": round(100.0 * int(stats["complaints"] or 0) / sends, 3) if sends else None,
                    }
                    # gmail's user-reported spam target: below 0.1%, avoid 0.3%+ — labeled thresholds
                    cr = row[key]["complaint_rate"]
                    row[key]["complaint_threshold_state"] = (None if cr is None else
                        "above-0.3-danger" if cr >= 0.3 else ("above-0.1-warning" if cr >= 0.1 else "within-target"))
                except Exception as e:
                    row[key] = {"error": str(e)[:120]}
            # throttle state if present
            try:
                th = conn.execute("SELECT until, failures FROM account_throttle WHERE account_id=?", (acct["id"],)).fetchone()
                if th and (th["until"] or "") > now_iso():
                    row["throttled_until"] = th["until"]
            except Exception:
                pass
            out["senders"].append(row)
        # per-domain aggregate (sending identity domain)
        try:
            for r in conn.execute(
                """SELECT lower(substr(sa.sender_email, instr(sa.sender_email,'@')+1)) dom,
                          count(*) sends,
                          sum(case when sm.bounced_at is not null then 1 else 0 end) bounces,
                          sum(case when sm.complained_at is not null then 1 else 0 end) complaints
                   FROM sent_messages sm JOIN sender_accounts sa ON sa.id = sm.sender_account_id
                   WHERE sm.status='sent' AND sm.created_at >= clockts('-30 days')
                   GROUP BY dom ORDER BY sends DESC"""
            ).fetchall():
                sends = int(r["sends"] or 0)
                out["domains"].append({
                    "domain": r["dom"], "sends_30d": sends,
                    "bounce_rate": round(100.0 * int(r["bounces"] or 0) / sends, 2) if sends else None,
                    "complaint_rate": round(100.0 * int(r["complaints"] or 0) / sends, 3) if sends else None,
                })
        except Exception as e:
            out["domains_error"] = str(e)[:160]
        # latest DNS auth evidence per domain, when present
        try:
            auth_rows = conn.execute(
                """SELECT domain, spf, dkim, dmarc, checked_at FROM domain_auth_checks
                   WHERE id IN (SELECT max(id) FROM domain_auth_checks GROUP BY domain)"""
            ).fetchall()
            out["domain_auth_latest"] = [dict(r) for r in auth_rows]
        except Exception:
            out["domain_auth_latest"] = []
        return out
    finally:
        conn.close()


@router.get("/api/ses/why-low")
def why_sending_low(workspace: str = ""):
    """Spec phase 7: authoritative list of everything currently restricting send volume.
    Each reason carries affected counts, when it began, and the corrective action.
    Ordered by severity. Never shows the system as broken when it is intentionally
    following a configured schedule — policy restrictions are labeled as such."""
    conn = connect()
    if not legacy_workspace_view(workspace):
        conn.close()
        return {"reasons": [], "workspace_empty": True}
    reasons: list[dict] = []
    try:
        settings = ses_settings(conn)
        ts_now = now_iso()

        if (settings.get("sending_paused") or "0") == "1":
            reasons.append({"id": "global_pause", "severity": "critical", "kind": "operator",
                            "title": "Global sending pause is ON",
                            "action": "Settings → Sending → resume", "since": None, "affected": None})

        if not send_window_open(settings):
            reasons.append({"id": "window_closed", "severity": "info", "kind": "schedule",
                            "title": "Sending window closed (configured %s-%s)" % (settings.get("send_window_start"), settings.get("send_window_end")),
                            "action": "Intentional schedule — resumes at window start", "since": None, "affected": None})

        if us_weekend_now():
            try:
                today_d = date.today().isoformat()
                n_fup = conn.execute(
                    "SELECT count(*) FROM outreach_leads ol WHERE ol.sequence_id IS NOT NULL AND ol.status IN ('queued','follow_up','positive') AND coalesce(ol.current_step,0) >= 1 AND coalesce(ol.next_follow_up, ?) <= ?",
                    (today_d, today_d)).fetchone()[0]
            except Exception:
                n_fup = 0
            reasons.append({"id": "weekend_policy", "severity": "info", "kind": "schedule",
                            "title": "Weekend policy: follow-ups paused until Monday, first-touches only",
                            "action": "Configurable: sched_we_followup / sched_we_first_touch settings", "since": None, "affected": n_fup,
                            "detail": "%d follow-ups waiting until the next eligible weekday" % n_fup})

        # reputation holds + operator-disabled statuses
        fine_keys = ["active", "pending", "inactive", "withdrawn", "revoked", "suspended", "none", "other"]
        share_map = {"active": "active", "pending": "pending", "inactive": "inactive"}
        holds, disabled = [], []
        for key in fine_keys:
            hold_raw = (get_setting(conn, "status_hold_" + key) or "").strip()
            if hold_raw:
                try:
                    hold = json.loads(hold_raw)
                except Exception:
                    hold = {}
                br = hold.get("bounce_rate")
                holds.append({"id": "hold_" + key, "severity": "critical", "kind": "reputation",
                              "title": "Authority '%s' reputation hold" % key,
                              "action": "Review in Settings → clear hold when safe",
                              "since": hold.get("since"), "status_key": key,
                              "detail": ("paused on %.1f%% bounce rate" % (100 * br)) if br else "auto-pause migrated to hold",
                              "affected": None})
            elif get_setting(conn, "send_status_" + key, "1") not in ("1", "true", "yes", "on"):
                disabled.append(key)
        if disabled:
            reasons.append({"id": "statuses_disabled", "severity": "warning", "kind": "operator",
                            "title": "Authority statuses disabled by operator: " + ", ".join(disabled),
                            "action": "Settings → authority targeting", "since": None, "affected": None})
        reasons.extend(holds)

        # sender capacity exhaustion
        try:
            cap = sum(effective_daily_cap(dict(r)) for r in conn.execute("SELECT * FROM sender_accounts WHERE enabled=1").fetchall())
            sent = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at>=?", (ct_midnight_utc(),)).fetchone()[0]
            if cap and sent >= cap:
                reasons.append({"id": "capacity_exhausted", "severity": "info", "kind": "capacity",
                                "title": "Sender daily capacity exhausted (%d/%d)" % (sent, cap),
                                "action": "Intentional — resets at midnight; add mailboxes or raise warmup stage for more",
                                "since": None, "affected": None})
        except Exception:
            pass

        # enrollment health: did today's auto-queue run?
        today = date.today().isoformat()
        last_aq = get_setting(conn, "last_auto_queue_date") or ""
        if (settings.get("auto_queue_enabled") or "0") == "1" and last_aq != today:
            reasons.append({"id": "enrollment_not_run", "severity": "warning", "kind": "worker",
                            "title": "Automatic enrollment has not completed today (last: %s)" % (last_aq or "never"),
                            "action": "Runs 4:30am PT; if persistently missing check worker logs", "since": last_aq or None, "affected": None})

        # postmaster sync health (spec phase 9: do not report unavailable data as zero —
        # report it as unavailable with the corrective action)
        try:
            has_pm_token = bool(conn.execute("SELECT 1 FROM settings WHERE key='postmaster_refresh_token' AND value != ''").fetchone())
            if has_pm_token:
                pm_rows = conn.execute("SELECT count(*) c, max(date) latest FROM postmaster_stats").fetchone()
                if not int(pm_rows["c"] or 0):
                    reasons.append({"id": "postmaster_no_data", "severity": "warning", "kind": "config",
                                    "title": "Postmaster linked but zero data synced",
                                    "action": "Testing-mode OAuth tokens expire in 7 days — re-consent in Settings, or publish the OAuth app for a permanent fix",
                                    "since": None, "affected": None,
                                    "detail": "Google Postmaster is the authoritative spam-rate/reputation source — currently blind"})
        except Exception:
            pass

        # background worker errors (BUG 3 visibility)
        try:
            recent_errs = conn.execute(
                "SELECT task, count(*) n, max(created_at) latest FROM worker_errors WHERE created_at >= ? GROUP BY task ORDER BY n DESC LIMIT 5",
                (iso_z(datetime.utcnow() - timedelta(hours=3)),)).fetchall()
            total_errs = sum(int(r["n"] or 0) for r in recent_errs)
            if total_errs:
                detail = "; ".join("%s x%d" % (r["task"], int(r["n"])) for r in recent_errs)
                reasons.append({"id": "worker_errors", "severity": "warning" if total_errs < 10 else "critical", "kind": "worker",
                                "title": "%d background worker errors in 3h" % total_errs,
                                "action": "Check worker logs — errors are now durably recorded",
                                "since": recent_errs[0]["latest"] if recent_errs else None,
                                "affected": total_errs, "detail": detail[:250]})
        except Exception:
            pass

        # enrollment run failures (spec: enrollment must never silently fail)
        try:
            last_run = conn.execute(
                "SELECT state, error, started_at, enrolled FROM enrollment_runs ORDER BY id DESC LIMIT 1").fetchone()
            if last_run and last_run["state"] == "FAILED":
                reasons.append({"id": "enrollment_failed", "severity": "critical", "kind": "worker",
                                "title": "Last enrollment run FAILED",
                                "action": "Check worker logs — enrollment retries next cycle",
                                "since": last_run["started_at"], "affected": None,
                                "detail": (last_run["error"] or "")[:200]})
        except Exception:
            pass

        # queue starvation indicator
        try:
            pend = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0]
            today_d = date.today().isoformat()
            due_leads = conn.execute(
                "SELECT count(*) FROM outreach_leads ol WHERE ol.sequence_id IS NOT NULL AND ol.status IN ('queued','follow_up','positive') AND coalesce(ol.next_follow_up, ?) <= ?",
                (today_d, today_d)).fetchone()[0]
            if pend < 10 and due_leads > 50 and send_window_open(settings):
                reasons.append({"id": "queue_starvation", "severity": "critical", "kind": "worker",
                                "title": "Queue nearly empty (%d) while %d leads are due" % (pend, due_leads),
                                "action": "Enqueue cycle may be failing — check logs", "since": None, "affected": due_leads})
        except Exception:
            pass

        # stuck processing records
        try:
            stuck = conn.execute(
                "SELECT count(*) FROM send_queue WHERE status='processing' AND updated_at < ?",
                (iso_z(datetime.utcnow() - timedelta(hours=2)),)).fetchone()[0]
            if stuck:
                reasons.append({"id": "stuck_processing", "severity": "warning", "kind": "worker",
                                "title": "%d messages stuck in processing >2h" % stuck,
                                "action": "Worker crash residue — safe recovery needed", "since": None, "affected": stuck})
        except Exception:
            pass

        sev_rank = {"critical": 0, "warning": 1, "info": 2}
        reasons.sort(key=lambda r: sev_rank.get(r["severity"], 3))
        return {"reasons": reasons, "generated_at": ts_now,
                "healthy": not any(r["severity"] == "critical" for r in reasons)}
    finally:
        conn.close()

def ct_midnight_utc() -> str:
    """P02 item 3: America/Chicago local midnight converted to UTC — IANA-aware, correct
    across DST, independent of the host timezone (the previous implementation derived the
    offset from the HOST clock, so the answer changed with the machine it ran on)."""
    start, _end = business_day_bounds_utc()
    return start

@router.get("/api/ses/open-heatmap")
def open_heatmap(workspace: str = ""):
    """Mailchimp STO foundation: human opens by hour-of-day (CT) and weekday, bot-filtered."""
    conn = connect()
    try:
        hws, hp = workspace_scope(conn, workspace)
        rows_out = conn.execute(
            """
            SELECT opened_at FROM sent_messages
            WHERE opened_at IS NOT NULL AND coalesce(bot_open,0)=0 AND opened_at >= clockts('-45 days')
            """ + hws,
            hp,
        ).fetchall()
        # hour x weekday grid, times stored UTC — convert to CT (UTC-6 standard)
        grid = [[0] * 24 for _ in range(7)]
        total = 0
        for r in rows_out:
            ts = r["opened_at"] or ""
            try:
                from datetime import datetime, timedelta
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00").replace(" ", "T"))
                if dt.tzinfo is None:
                    pass
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ct = dt.astimezone(business_tzinfo())
                grid[ct.weekday()][ct.hour] += 1
                total += 1
            except Exception:
                continue
        best_hour, best_count = -1, 0
        for wd in range(7):
            for h in range(24):
                if grid[wd][h] > best_count:
                    best_count = grid[wd][h]
                    best_hour = h
        return {"grid": grid, "total": total, "best_hour_ct": best_hour, "best_count": best_count}
    finally:
        conn.close()



def workspace_scope(conn: sqlite3.Connection, workspace_param: str, column: str = "sender_account_id") -> tuple[str, list]:
    """Multi-workspace data separation: returns (sql_fragment, params) filtering
    workspace-attributed rows to the SELECTED workspace's sender identities.
    '' or 'all' -> no filtering (aggregate view). A workspace with no senders matches
    nothing — cybersecurity never sees truck provider's data and vice versa.
    rows with NULL attribution predate the workspace system and belong to the legacy
    truck-provider operation — included only for workspace 1."""
    wp = (workspace_param or "").strip()
    if not wp or wp == "all":
        return "", []
    try:
        wid = int(wp)
    except Exception:
        return "", []
    try:
        ids = [int(r[0]) for r in conn.execute("SELECT id FROM sender_accounts WHERE workspace_id=?", (wid,)).fetchall()]
    except Exception:
        ids = []
    if not ids:
        return f" AND 1=0", []  # no senders in this workspace — nothing is attributable to it
    placeholders = ",".join("?" * len(ids) for _ in [0]) if False else ",".join(["?"] * len(ids))
    if wid == 1:
        return f" AND ({column} IN ({placeholders}) OR {column} IS NULL)", ids
    return f" AND {column} IN ({placeholders})", ids


def _campaign_scope(campaign_param: str) -> tuple[str, list]:
    """Campaign-level filtering for analytics surfaces: returns (sql_fragment, params)
    matching sent_messages rows attributed to one campaign. '' or 'all' -> no filtering.
    The fragment uses the unqualified column deliberately — it composes only into queries
    where sent_messages is the sole campaign_id-bearing table (same contract as
    workspace_scope's sender_account_id). rows with NULL campaign_id predate attribution;
    they belong to the legacy campaign-1 operation and are included for campaign 1 only."""
    cp = (campaign_param or "").strip()
    if not cp or cp == "all":
        return "", []
    try:
        cid = int(cp)
    except Exception:
        return "", []
    if cid <= 0:
        return "", []
    if cid == 1:
        # campaign 1 is the legacy truck-provider operation: rows with NULL campaign_id
        # predate attribution and ARE that operation's mail — same contract as
        # workspace_scope's NULL handling. Verified in production Dec 31: zero
        # NULL-campaign sends belong to non-ws1 senders (cyber campaign pre-launch).
        return " AND (campaign_id=? OR campaign_id IS NULL)", [cid]
    return " AND campaign_id=?", [cid]



def _sender_account_scope(workspace_param: str) -> tuple[str, list]:
    """scope sender_accounts enumeration by owning workspace — legacy ws1 includes
    unattributed (NULL workspace_id) accounts, the pre-workspace fleet."""
    wp = (workspace_param or "").strip()
    if not wp or wp == "all":
        return "", []
    try:
        wid = int(wp)
    except Exception:
        return "", []
    if wid == 1:
        return " AND (sa.workspace_id=1 OR sa.workspace_id IS NULL)", []
    return " AND sa.workspace_id=?", [wid]

def legacy_workspace_view(workspace_param: str) -> bool:
    """True when the requested view is the aggregate or the legacy workspace-1 operation.
    Pre-workspace operational data (tasks, enrollment runs, funnel evidence) is legacy
    workspace-1 data; any other workspace sees an honest empty state until row-level
    attribution lands for that surface."""
    wp = (workspace_param or "").strip()
    return (not wp) or wp in ("all", "1")


def workspace_replies_scope(conn: sqlite3.Connection, workspace_param: str, column: str = "account_email") -> tuple[str, list]:
    """Multi-workspace data separation for the inbound mailbox: replies are attributed
    by the mailbox identity they arrived at (account_email). Workspace 1 is the legacy
    truck-provider operation — legacy rows predate mailbox attribution, so NULL account_email
    is included for workspace 1 only. A non-empty unparseable workspace parameter fails
    CLOSED (OC-5 adversarial finding: garbage input previously fell through to aggregate)."""
    wp = (workspace_param or "").strip()
    if not wp or wp == "all":
        return "", []
    try:
        wid = int(wp)
    except Exception:
        return " AND 1=0", []
    try:
        emails = [str(r[0]).lower() for r in conn.execute("SELECT sender_email FROM sender_accounts WHERE workspace_id=?", (wid,)).fetchall() if r[0]]
    except Exception:
        emails = []
    if not emails:
        return " AND 1=0", []
    ph = ",".join(["?"] * len(emails))
    if wid == 1:
        return f" AND (lower({column}) IN ({ph}) OR {column} IS NULL)", emails
    return f" AND lower({column}) IN ({ph})", emails

@router.get("/api/ses/period-stats")
def period_stats(period: str = "today", workspace: str = "", campaign: str = "", start: str = "", end: str = ""):
    conn = connect()
    try:
        if os.path.exists(_fmcsa_path_str()):
            ensure_fmcsa_attached(conn)
        ws_sql, ws_params = workspace_scope(conn, workspace)
        _csql, _cparams = _campaign_scope(campaign)
        ws_sql, ws_params = ws_sql + _csql, ws_params + _cparams
        offset_hours = round((datetime.now() - datetime.utcnow()).total_seconds() / 3600)
        def ct_midnight(d: date) -> str:
            return (datetime(d.year, d.month, d.day) - timedelta(hours=offset_hours)).isoformat(timespec="seconds") + "Z"
        if period == "yesterday":
            y0 = ct_midnight(date.today() - timedelta(days=1))
            y1 = ct_midnight(date.today())
            since = y0
            until = y1
        elif period == "last7":
            since = ct_midnight(date.today() - timedelta(days=7))
            until = None
        elif period == "last30":
            since = ct_midnight(date.today() - timedelta(days=30))
            until = None
        elif period == "custom":
            # explicit operator-chosen inclusive date range; malformed input falls
            # back to today rather than erroring the whole panel
            try:
                d0 = date.fromisoformat(start[:10])
                d1 = date.fromisoformat(end[:10])
                if d1 < d0:
                    d0, d1 = d1, d0
                since = ct_midnight(d0)
                until = ct_midnight(d1 + timedelta(days=1))
            except Exception:
                since = ct_midnight(date.today())
                until = None
        elif period == "week":
            since = ct_midnight(date.today() - timedelta(days=date.today().weekday()))
            until = None
        elif period == "month":
            since = ct_midnight(date.today().replace(day=1))
            until = None
        elif period == "all":
            since = "2000-01-01"
            until = None
        else:
            since = ct_midnight(date.today())
            until = None
        row = conn.execute(
            """
            SELECT count(*) sent,
                   sum(case when replied_at is not null then 1 else 0 end) replied,
                   sum(case when bounced_at is not null then 1 else 0 end) bounced
            FROM sent_messages WHERE status='sent' AND created_at>=? AND created_at<?""" + ws_sql + """
            """,
            (since, until or "2999-01-01", *ws_params),
        ).fetchone()
        # opens/clicks counted by when they HAPPENED (a click today on a send from
        # yesterday still counts as today's activity), human opens only
        ws_sql2, ws_params2 = workspace_scope(conn, workspace)
        ws_sql2, ws_params2 = ws_sql2 + _csql, ws_params2 + _cparams
        oc = conn.execute(
            """
            SELECT sum(case when opened_at is not null and opened_at>=? and opened_at<? and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when clicked_at is not null and coalesce(bot_click,0)=0 and clicked_at>=? and clicked_at<? then 1 else 0 end) clicked
            FROM sent_messages WHERE status='sent'
            """ + ws_sql2.replace("sender_account_id", "sender_account_id") + """
            """,
            (since, until or "2999-01-01", since, until or "2999-01-01", *ws_params2),
        ).fetchone()
        row = dict(row)
        row["opened"] = int((oc["opened"] if oc else 0) or 0)
        row["clicked"] = int((oc["clicked"] if oc else 0) or 0)
        rws, rwsp = workspace_replies_scope(conn, workspace)
        replies_period = conn.execute("SELECT count(*) c FROM replies WHERE created_at>=? AND created_at<?" + rws, (since, until or "2999-01-01", *rwsp)).fetchone()["c"]
        positive = conn.execute("SELECT count(*) c FROM replies WHERE created_at>=? AND created_at<? AND classification IN ('positive','positive-auto')" + rws, (since, until or "2999-01-01", *rwsp)).fetchone()["c"]
        inbound = 0
        wpv = (workspace or "").strip()
        if not wpv or wpv in ("all", "1"):
            try:
                inbound = conn.execute("SELECT count(*) c FROM inbound_leads WHERE created_at>=? AND created_at<?", (since, until or "2999-01-01")).fetchone()["c"]
            except Exception:
                pass
        rws_r, rwsp_r = workspace_replies_scope(conn, workspace, "r.account_email")
        unclassified = conn.execute("SELECT count(*) c FROM replies WHERE coalesce(classification,'')=''" + rws, rwsp).fetchone()["c"]
        positive_unworked = conn.execute(
            """
            SELECT count(*) c FROM replies r
            WHERE r.classification IN ('positive','positive-auto','positive-llm')
              AND NOT EXISTS (
                  SELECT 1 FROM sent_messages sm
                  WHERE sm.dot_number=r.dot_number AND sm.step_order=99 AND sm.created_at > r.created_at
              )
            """ + rws_r,
            rwsp_r,
        ).fetchone()["c"]
        unworked_rows = rows(
            conn,
            """
            SELECT r.id, r.dot_number, r.sender, r.created_at,
                   (SELECT legal_name FROM fmcsa.leads l WHERE l.dot_number=r.dot_number) company_name
            FROM replies r
            WHERE r.classification IN ('positive','positive-auto','positive-llm')
              AND NOT EXISTS (
                  SELECT 1 FROM sent_messages sm
                  WHERE sm.dot_number=r.dot_number AND sm.step_order=99 AND sm.created_at > r.created_at
              )
            """ + rws_r + """
            ORDER BY r.id DESC LIMIT 10
            """,
            rwsp_r,
        ) if int(positive_unworked or 0) else []
        sent = int(row["sent"] or 0)
        opened = int(row["opened"] or 0)
        return {
            "period": period, "since": since, "sent": sent, "opened": opened,
            "open_rate": round(100.0 * opened / sent, 1) if sent else 0,
            "replied": int(row["replied"] or 0), "bounced": int(row["bounced"] or 0),
            "clicked": int(row["clicked"] or 0), "replies_inbox": replies_period,
            "positive": positive, "inbound": inbound, "unclassified": unclassified,
        "positive_unworked": int(positive_unworked or 0),
            "unworked_positive_rows": unworked_rows,
        }
    finally:
        conn.close()


@router.get("/api/ses/ab-test")
def ab_test_endpoint(a: int, b: int, workspace: str = ""):
    """P24: head-to-head variant comparison. both templates must belong to the
    requested workspace — cross-workspace comparison is a tenant-isolation violation."""
    conn = connect()
    try:
        wid = 0
        try:
            wid = int(workspace or 0)
        except (TypeError, ValueError):
            wid = 0
        rows_t = conn.execute("SELECT id, workspace_id FROM templates WHERE id IN (?,?)", (a, b)).fetchall()
        found = {r["id"]: r for r in rows_t}
        if a not in found or b not in found:
            raise HTTPException(status_code=404, detail="template not found")
        for tid, row in found.items():
            tws = int(row["workspace_id"] or 1)
            eff = wid or 1
            if tws != eff and not (eff == 1 and tws in (0, 1)):
                raise HTTPException(status_code=403, detail="template belongs to a different workspace")
        return ab_comparison(conn, a, b)
    finally:
        conn.close()


@router.get("/api/ses/analytics-trend")
def analytics_trend(days: int = 14, workspace: str = "", campaign: str = "", period: str = "", start: str = "", end: str = ""):
    """Per-day sending activity for dashboard charting plus funnel totals.
    Opens/replies counted when they happened; human-only engagement.
    period (today/yesterday/last7/last30/custom with start+end) bounds the totals
    window — absent means all-time. Chart window stays days-driven either way."""
    conn = connect()
    try:
        ws_sql, ws_params = workspace_scope(conn, workspace)
        _csql, _cparams = _campaign_scope(campaign)
        ws_sql, ws_params = ws_sql + _csql, ws_params + _cparams
        rws, rwsp = workspace_replies_scope(conn, workspace)
        days = max(7, min(int(days or 14), 90))
        offset_hours = round((datetime.now() - datetime.utcnow()).total_seconds() / 3600)
        # totals window bounds (UTC-shifted iso, same clock math as the per-day loop)
        def _ct(d: date) -> str:
            return (datetime(d.year, d.month, d.day) - timedelta(hours=offset_hours)).isoformat(timespec="seconds") + "Z"
        range_since = range_until = None
        if period == "today":
            range_since = _ct(date.today())
        elif period == "yesterday":
            range_since = _ct(date.today() - timedelta(days=1))
            range_until = _ct(date.today())
        elif period == "last7":
            range_since = _ct(date.today() - timedelta(days=7))
        elif period == "last30":
            range_since = _ct(date.today() - timedelta(days=30))
        elif period == "custom" and start:
            try:
                sd = date.fromisoformat(start[:10])
                range_since = _ct(sd)
                if end:
                    range_until = _ct(date.fromisoformat(end[:10]) + timedelta(days=1))
            except Exception:
                range_since = range_until = None
        bound = ""
        bound_params: list = []
        if range_since:
            bound += " AND created_at>=?"
            bound_params.append(range_since)
        if range_until:
            bound += " AND created_at<?"
            bound_params.append(range_until)
        rbound = ""
        rbound_params: list = []
        if range_since:
            rbound += " AND created_at>=?"
            rbound_params.append(range_since)
        if range_until:
            rbound += " AND created_at<?"
            rbound_params.append(range_until)
        out_days = []
        today = date.today()
        for i in range(days - 1, -1, -1):
            d = today - timedelta(days=i)
            start = (datetime(d.year, d.month, d.day) - timedelta(hours=offset_hours)).isoformat(timespec="seconds") + "Z"
            end_d = d + timedelta(days=1)
            end = (datetime(end_d.year, end_d.month, end_d.day) - timedelta(hours=offset_hours)).isoformat(timespec="seconds") + "Z"
            sent = conn.execute(
                "SELECT count(*) c FROM sent_messages WHERE status='sent' AND created_at>=? AND created_at<?" + ws_sql,
                (start, end, *ws_params),
            ).fetchone()["c"]
            opened = conn.execute(
                "SELECT count(*) c FROM sent_messages WHERE status='sent' AND opened_at IS NOT NULL AND opened_at>=? AND opened_at<? AND coalesce(bot_open,0)=0" + ws_sql,
                (start, end, *ws_params),
            ).fetchone()["c"]
            bounced = conn.execute(
                "SELECT count(*) c FROM sent_messages WHERE status='sent' AND bounced_at IS NOT NULL AND bounced_at>=? AND bounced_at<?" + ws_sql,
                (start, end, *ws_params),
            ).fetchone()["c"]
            replies_n = conn.execute(
                "SELECT count(*) c FROM replies WHERE created_at>=? AND created_at<?" + rws,
                (start, end, *rwsp),
            ).fetchone()["c"]
            out_days.append({
                "date": d.isoformat(), "label": d.strftime("%b %d"),
                "sent": int(sent or 0), "opened": int(opened or 0),
                "replies": int(replies_n or 0), "bounced": int(bounced or 0),
            })
        # funnel totals — all-time by default, bounded when a period is selected
        tot = conn.execute(
            """
            SELECT count(*) sent,
                   sum(case when replied_at is not null then 1 else 0 end) replied,
                   sum(case when bounced_at is not null then 1 else 0 end) bounced,
                   sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) opened,
                   sum(case when clicked_at is not null and coalesce(bot_click,0)=0 then 1 else 0 end) clicked
            FROM sent_messages WHERE status='sent'
            """ + ws_sql + bound,
            (*ws_params, *bound_params),
        ).fetchone()
        # top clicked links (human-only) inside the same scope+window — operator
        # requirement: which links, not just how many clicks
        top_links: list[dict] = []
        try:
            tl_rows = conn.execute(
                """
                SELECT ce.url, count(*) clicks, count(DISTINCT ce.dot_number) leads
                FROM click_events ce
                WHERE coalesce(ce.bot,0)=0 AND coalesce(ce.url,'')!=''
                  AND ce.sent_message_id IN (SELECT id FROM sent_messages WHERE status='sent'
                """ + ws_sql + bound + ")" + """
                GROUP BY ce.url ORDER BY clicks DESC LIMIT 10
                """,
                (*ws_params, *bound_params),
            ).fetchall()
            top_links = [{"url": r["url"], "clicks": int(r["clicks"]), "leads": int(r["leads"])} for r in tl_rows]
        except Exception:
            top_links = []
        # per-sender breakdown in the same scope+window — deliverability is a
        # per-domain property; aggregates hide exactly the pattern that matters
        sender_rows: list[dict] = []
        try:
            srows = conn.execute(
                """
                SELECT coalesce(sa.sender_email, 'sender #' || sm.sender_account_id) email,
                       count(*) sent,
                       sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) opened,
                       sum(case when sm.bounced_at is not null then 1 else 0 end) bounced,
                       sum(case when sm.replied_at is not null then 1 else 0 end) replied
                FROM sent_messages sm LEFT JOIN sender_accounts sa ON sa.id=sm.sender_account_id
                WHERE sm.status='sent'
                """ + ws_sql.replace("created_at", "sm.created_at") + bound.replace("created_at", "sm.created_at") + """
                GROUP BY email ORDER BY sent DESC LIMIT 40
                """,
                (*ws_params, *bound_params),
            ).fetchall()
            sender_rows = [
                {
                    "email": r["email"], "sent": int(r["sent"]),
                    "open_rate": round(100.0 * (r["opened"] or 0) / r["sent"], 1) if r["sent"] else 0,
                    "bounce_rate": round(100.0 * (r["bounced"] or 0) / r["sent"], 1) if r["sent"] else 0,
                    "reply_rate": round(100.0 * (r["replied"] or 0) / r["sent"], 2) if r["sent"] else 0,
                }
                for r in srows
            ]
        except Exception:
            sender_rows = []
        sent_all = int(tot["sent"] or 0)
        opened_all = int(tot["opened"] or 0)
        replied_all = int(tot["replied"] or 0)
        bounced_all = int(tot["bounced"] or 0)
        clicked_all = int(tot["clicked"] or 0)
        positive_all = conn.execute(
            "SELECT count(*) c FROM replies WHERE classification IN ('positive','positive-auto','positive-llm')" + rbound + rws,
            (*rbound_params, *rwsp),
        ).fetchone()["c"]
        replies_all = conn.execute("SELECT count(*) c FROM replies WHERE 1=1" + rbound + rws, (*rbound_params, *rwsp)).fetchone()["c"]
        return {
            "days": out_days,
            "period": period or "all",
            "totals": {
                "sent": sent_all, "opened": opened_all, "replied": replied_all,
                "bounced": bounced_all, "clicked": clicked_all, "replies_inbox": int(replies_all or 0),
                "positive": int(positive_all or 0),
                "open_rate": round(100.0 * opened_all / sent_all, 1) if sent_all else 0,
                "reply_rate": round(100.0 * replied_all / sent_all, 2) if sent_all else 0,
                "bounce_rate": round(100.0 * bounced_all / sent_all, 2) if sent_all else 0,
                "click_rate": round(100.0 * clicked_all / sent_all, 2) if sent_all else 0,
                "positive_rate": round(100.0 * (positive_all or 0) / sent_all, 2) if sent_all else 0,
            },
            "top_links": top_links,
            "senders": sender_rows,
        }
    finally:
        conn.close()


@router.get("/api/ses/send-timing")
def send_timing_analytics(workspace: str = "", campaign: str = ""):
    """Human open/reply rates by send day-of-week and hour, recency-controlled:
    only sends older than 24h, only opens within 24h of send. This isolates
    send-timing effects from open-accumulation bias."""
    conn = connect()
    try:
        stws, stp = workspace_scope(conn, workspace)
        _csql, _cparams = _campaign_scope(campaign)
        stws, stp = stws + _csql, stp + _cparams
        rows = conn.execute(
            """SELECT cast(strftime('%w', created_at) as int) dow,
                      cast(strftime('%H', created_at) as int) hr,
                      count(*) tot,
                      sum(case when opened_at is not null and coalesce(bot_open,0)=0
                           and (julianday(opened_at)-julianday(created_at)) <= 1.0 then 1 else 0 end) hum24
               FROM sent_messages
               WHERE status IN ('sent','opened') AND julianday('now') - julianday(created_at) > 1.0
               """ + stws + """
               GROUP BY dow, hr""",
            stp,
        ).fetchall()
        dow_agg: dict[int, list[int]] = {}
        cells = []
        for dow, hr, tot, hum in rows:
            dow_agg.setdefault(dow, [0, 0])
            dow_agg[dow][0] += tot
            dow_agg[dow][1] += hum
            cells.append({"dow": dow, "hour": hr, "sent": tot, "human_opens_24h": hum})
        dow_out = [
            {"dow": d, "sent": v[0], "human_opens_24h": v[1], "open_rate": round(100.0 * v[1] / v[0], 2) if v[0] else 0}
            for d, v in sorted(dow_agg.items())
        ]
        return {"by_dow": dow_out, "cells": cells}
    finally:
        conn.close()


@router.get("/api/ses/warm-leads.csv")
def warm_leads_csv(workspace: str = ""):
    import csv as _csv
    import io as _io
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        data = rows(
            conn,
            """
            SELECT l.legal_name company, l.company_officer officer, l.phone, l.cell_phone cell, l.email_address email,
                   l.phy_state state, sm.dot_number, sum(coalesce(sm.open_count,0)) total_opens, max(sm.last_opened_at) last_open
            FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number=sm.dot_number
            WHERE sm.status='sent' AND sm.opened_at IS NOT NULL AND coalesce(sm.bot_open,0)=0 AND sm.replied_at IS NULL AND sm.bounced_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM outreach_leads ol WHERE ol.dot_number=sm.dot_number AND ol.status IN ('do_not_contact','not_interested','positive','signed','closed'))
            """ + workspace_scope(conn, workspace, "sm.sender_account_id")[0] + """
            GROUP BY sm.dot_number ORDER BY total_opens DESC LIMIT 500
            """,
            tuple(workspace_scope(conn, workspace, "sm.sender_account_id")[1]),
        )
    finally:
        conn.close()
    out = _io.StringIO()
    w = _csv.DictWriter(out, fieldnames=["company", "officer", "phone", "cell", "email", "state", "dot_number", "total_opens", "last_open"])
    w.writeheader()
    for r in data:
        w.writerow(r)
    return Response(content=out.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=warm-leads-call-list.csv"})


@router.get("/api/ses/warm-leads")
def warm_leads(limit: int = 100, workspace: str = ""):
    if not os.path.exists(_fmcsa_path_str()):
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    try:
        ensure_fmcsa_attached(conn)
        wlws, wlp = workspace_scope(conn, workspace, "sm.sender_account_id")
        data = rows(
            conn,
            """
            SELECT sm.dot_number,
                   max(l.legal_name) company, max(l.company_officer) officer, max(l.phone) phone, max(l.cell_phone) cell,
                   max(l.phy_state) state, max(l.email_address) email,
                   sum(case when sm.opened_at is not null and coalesce(sm.bot_open,0)=0 then 1 else 0 end) human_opened_count,
                   sum(coalesce(sm.open_count,0)) total_opens,
                   max(sm.last_opened_at) last_open,
                   count(*) emails_sent,
                   max(coalesce(ol.status,'')) status
            FROM sent_messages sm
            JOIN fmcsa.leads l ON l.dot_number = sm.dot_number
            LEFT JOIN outreach_leads ol ON ol.dot_number = sm.dot_number
            WHERE sm.status='sent'
              AND sm.opened_at IS NOT NULL
              AND coalesce(sm.bot_open,0)=0
              AND sm.replied_at IS NULL
              AND sm.bounced_at IS NULL
              AND coalesce(ol.status,'') NOT IN ('do_not_contact','not_interested','positive','signed','active','closed')
              AND sm.dot_number NOT IN (SELECT dot_number FROM replies)
            """ + wlws + """
            GROUP BY sm.dot_number
            ORDER BY total_opens DESC, last_open DESC
            LIMIT ?
            """,
            (*wlp, min(limit, 300)),
        )
        try:
            from app.outreach import is_phone_blocked, carrier_local_time, ensure_phone_dnc
            ensure_phone_dnc(conn)
            data = [r for r in data if not (is_phone_blocked(conn, r.get("phone") or "") or is_phone_blocked(conn, r.get("cell") or ""))]
            for r in data:
                r["local"] = carrier_local_time(r.get("state") or "")
        except Exception:
            pass
        return {"rows": data, "total": len(data)}
    finally:
        conn.close()


@router.get("/api/deliverability/auth")
def api_domain_auth():
    conn = connect()
    try:
        from app import deliverability
        deliverability.ensure_tables(conn)
        latest = rows(conn, """SELECT d.* FROM domain_auth_checks d JOIN (
            SELECT domain, MAX(checked_at) mc FROM domain_auth_checks GROUP BY domain) x
            ON d.domain=x.domain AND d.checked_at=x.mc""")
        seeds = rows(conn, "SELECT * FROM seed_results ORDER BY sent_at DESC LIMIT 100")
        return {"domains": latest, "seeds": seeds}
    finally:
        conn.close()


@router.get("/api/deliverability/ab")
def api_ab_stats():
    conn = connect()
    try:
        from app import deliverability
        return {"results": deliverability.ab_stats(conn)}
    finally:
        conn.close()


@router.get("/api/ses/analytics-by-status")
def analytics_by_status(days: int = 30, workspace: str = "", campaign: str = ""):
    conn = connect()
    try:
        if not os.path.exists(_fmcsa_path_str()):
            return {"rows": []}
        ensure_fmcsa_attached(conn)
        cutoff = f"-{max(1, min(int(days), 365))} days"
        rows_out = []
        pos_by_status: dict[str, int] = {}
        try:
            for pr in conn.execute(
                """SELECT lower(coalesce(l.authority_status,'')) st, count(*) c
                   FROM replies rp JOIN fmcsa.leads l ON l.dot_number = rp.dot_number
                   WHERE rp.classification IN ('positive','positive-auto') AND rp.created_at >= clockts(?)
                   GROUP BY lower(coalesce(l.authority_status,''))""",
                (cutoff,),
            ).fetchall():
                pos_by_status[_status_key(pr["st"])] = int(pr["c"] or 0)
        except Exception:
            pass
        for r in conn.execute(
            """SELECT lower(coalesce(l.authority_status,'')) st,
                      count(*) sends,
                      sum(case when sm.bounced_at is not null then 1 else 0 end) bounces,
                      sum(case when sm.complained_at is not null then 1 else 0 end) complaints,
                      sum(case when sm.replied_at is not null then 1 else 0 end) replies
               FROM sent_messages sm JOIN fmcsa.leads l ON l.dot_number = sm.dot_number
               WHERE sm.status='sent' AND sm.created_at >= clockts(?)""" + workspace_scope(conn, workspace, "sm.sender_account_id")[0] + (" AND sm.campaign_id=?" if _campaign_scope(campaign)[0] else "") + """
               GROUP BY lower(coalesce(l.authority_status,''))""",
            (cutoff, *workspace_scope(conn, workspace, "sm.sender_account_id")[1], *_campaign_scope(campaign)[1]),
        ).fetchall():
            sends = int(r["sends"] or 0)
            sk = _status_key(r["st"])
            rows_out.append({
                "status": sk,
                "sends": sends,
                "bounces": int(r["bounces"] or 0),
                "complaints": int(r["complaints"] or 0),
                "replies": int(r["replies"] or 0),
                "positive": pos_by_status.get(sk, 0),
                "bounce_rate": round(100.0 * int(r["bounces"] or 0) / sends, 2) if sends else 0.0,
                "reply_rate": round(100.0 * int(r["replies"] or 0) / sends, 2) if sends else 0.0,
                # the allocation-decision metric: positives per 100 sends — volume-normalized
                # conversion evidence, the honest input to status-targeting choices.
                "positive_rate": round(100.0 * pos_by_status.get(sk, 0) / sends, 2) if sends else 0.0,
            })
        rows_out.sort(key=lambda x: -x["sends"])
        return {"rows": rows_out, "days": int(days)}
    finally:
        conn.close()


@router.get("/api/ses/status-counts")
def status_counts():
    """Registry counts per status for the lead-search registry cards."""
    conn = connect()
    try:
        if not os.path.exists(_fmcsa_path_str()):
            return {"authority": [], "usdot": []}
        ensure_fmcsa_attached(conn)
        auth = [{"status": r[0] or "(blank)", "count": r[1], "with_email": r[2]} for r in conn.execute(
            "SELECT coalesce(authority_status,''), count(*), sum(case when has_email=1 then 1 else 0 end) FROM fmcsa.leads GROUP BY coalesce(authority_status,'') ORDER BY 2 DESC"
        ).fetchall()]
        usdot = [{"status": r[0] or "(blank)", "count": r[1], "with_email": r[2]} for r in conn.execute(
            "SELECT coalesce(usdot_status,''), count(*), sum(case when has_email=1 then 1 else 0 end) FROM fmcsa.leads GROUP BY coalesce(usdot_status,'') ORDER BY 2 DESC"
        ).fetchall()] if "usdot_status" in [c[1] for c in conn.execute("PRAGMA fmcsa.table_info(leads)").fetchall()] else []
        return {"authority": auth, "usdot": usdot}
    finally:
        conn.close()
