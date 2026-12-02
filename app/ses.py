"""AWS SES sending integration.

AWS credentials are read from the process environment only. This module stores
non-secret sender settings in the durable outreach database and keeps SES webhook
events locally for bounce/complaint suppression.
"""
from __future__ import annotations

import asyncio
import base64
import html
import json
import os
import random
import secrets
import smtplib
import sqlite3
import time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError
except Exception:  # pragma: no cover - dependency may be absent in minimal dev envs
    boto3 = None
    Config = None
    BotoCoreError = ClientError = Exception

from app.outreach import FMCSA_DB_PATH, connect, now_iso, render_text, rows

router = APIRouter()

SETTING_KEYS = {
    "region",
    "sender_name",
    "sender_email",
    "reply_to",
    "postal_address",
    "test_recipient",
    "daily_limit",
    "webhook_token",
    "configuration_set",
    "sqs_queue_url",
    "provider",
    "smtp_username",
    "public_base_url",
}

DEFAULT_SETTINGS = {
    "region": "us-east-1",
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
}


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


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
                conn.execute(
                    "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (key, str(payload.get(key) or "").strip(), ts),
                )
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


def email_provider(settings: dict[str, str]) -> str:
    return (settings.get("provider") or "ses").strip().lower()


def mail_client(settings: dict[str, str]):
    provider = email_provider(settings)
    if provider in {"gmail", "google", "google_workspace", "workspace"}:
        if not os.environ.get("GOOGLE_WORKSPACE_APP_PASSWORD"):
            raise HTTPException(status_code=400, detail="GOOGLE_WORKSPACE_APP_PASSWORD is not configured in the app environment")
        return None
    return ses_client(settings)


def send_email(client, settings: dict[str, str], recipient: str, subject: str, body: str, tracking_pixel_url: str = "") -> str:
    require_sender(settings)
    sender_name = settings.get("sender_name") or "Stan"
    html_body = "<html><body>" + html.escape(body).replace("\n", "<br>") + "</body></html>"
    if tracking_pixel_url:
        pixel = html.escape(tracking_pixel_url, quote=True)
        html_body = html_body.replace("</body></html>", f'<img src="{pixel}" width="1" height="1" alt="" style="display:none;border:0;" /></body></html>')
    provider = email_provider(settings)
    if provider in {"gmail", "google", "google_workspace", "workspace"}:
        username = (settings.get("smtp_username") or settings["sender_email"]).strip()
        password = os.environ.get("GOOGLE_WORKSPACE_APP_PASSWORD", "").replace(" ", "")
        if not password:
            raise HTTPException(status_code=400, detail="GOOGLE_WORKSPACE_APP_PASSWORD is not configured in the app environment")
        msg = EmailMessage()
        msg["From"] = formataddr((sender_name, settings["sender_email"]))
        msg["To"] = recipient
        msg["Subject"] = subject
        if settings.get("reply_to"):
            msg["Reply-To"] = settings["reply_to"]
        msg.set_content(body)
        msg.add_alternative(html_body, subtype="html")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
            smtp.login(username, password)
            refused = smtp.send_message(msg)
        if refused:
            raise RuntimeError(f"SMTP recipients refused: {', '.join(refused)}")
        return f"google-smtp-{int(time.time() * 1000)}"

    sender = f"{sender_name} <{settings['sender_email']}>"
    args = {
        "FromEmailAddress": sender,
        "Destination": {"ToAddresses": [recipient]},
        "Content": {
            "Simple": {
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {
                    "Text": {"Data": body, "Charset": "UTF-8"},
                    "Html": {"Data": html_body, "Charset": "UTF-8"},
                },
            }
        },
    }
    if settings.get("reply_to"):
        args["ReplyToAddresses"] = [settings["reply_to"]]
    if settings.get("configuration_set"):
        args["ConfigurationSetName"] = settings["configuration_set"]
    response = client.send_email(**args)
    return response.get("MessageId", "")


@router.get("/api/ses/settings")
def read_ses_settings():
    return ses_settings()


@router.post("/api/ses/settings")
def write_ses_settings(payload: dict[str, Any]):
    return save_settings(payload)


@router.post("/api/ses/webhook-token")
def generate_webhook_token():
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
        sender_status = "missing"
        for identity in identities:
            if identity.get("IdentityName") == settings.get("sender_email") or identity.get("IdentityName") == settings.get("sender_email", "").split("@")[-1]:
                sender_status = identity.get("VerificationStatus") or identity.get("Status") or "present"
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
def send_test_email(payload: dict[str, Any]):
    conn = connect()
    try:
        settings = ses_settings(conn)
    finally:
        conn.close()
    recipient = (payload.get("recipient") or settings.get("test_recipient") or "").strip()
    if not recipient:
        raise HTTPException(status_code=400, detail="Test recipient is required")
    client = mail_client(settings)
    subject = "FMCSA Lead Engine test"
    body = (
        "This is a test email from the FMCSA Lead Engine.\n\n"
        f"Sender: {settings.get('sender_name')}\n"
        f"Postal address: {settings.get('postal_address')}\n\n"
        "If you did not expect this test, ignore it."
    )
    try:
        message_id = send_email(client, settings, recipient, subject, body)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=clean_aws_error(exc))
    return {"ok": True, "message_id": message_id, "recipient": recipient}


def sent_today(conn: sqlite3.Connection) -> int:
    today = date.today().isoformat()
    return int(conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND substr(created_at,1,10)=?", (today,)).fetchone()[0])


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


def tracking_pixel_url(request: Request, token: str, base_override: str = "") -> str:
    if base_override:
        return tracking_pixel_url_from_base(base_override, token)
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    if host.endswith(".trycloudflare.com") or host.endswith(".devinapps.com"):
        scheme = "https"
    return f"{scheme}://{host}/api/track/open/{token}.gif"


def iso_z(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat() + "Z"


@router.post("/api/ses/send-now")
def send_now(payload: dict[str, Any], request: Request):
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    dots = [str(x).strip() for x in (payload.get("dot_numbers") or []) if str(x).strip()]
    template_id = payload.get("template_id")
    dry_run = bool(payload.get("dry_run", False))
    stagger = bool(payload.get("stagger", False)) and not dry_run
    if not dots:
        raise HTTPException(status_code=400, detail="dot_numbers is required")
    if len(dots) > 500:
        raise HTTPException(status_code=400, detail="Direct sends are limited to 500 leads")
    if not template_id:
        raise HTTPException(status_code=400, detail="template_id is required")
    conn = connect()
    result: dict[str, Any] = {"dry_run": dry_run, "sent": 0, "failed": 0, "skipped": 0, "queued": 0, "items": []}
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        settings = ses_settings(conn)
        template = conn.execute("SELECT * FROM templates WHERE id=? AND active=1", (template_id,)).fetchone()
        if not template or template["channel"] != "email":
            raise HTTPException(status_code=404, detail="Active email template not found")
        client = None
        if not dry_run:
            require_sender(settings)
            client = mail_client(settings)
        daily_limit = max(1, min(int(settings.get("daily_limit") or 20), 2000))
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
        for dot in dots:
            lead = leads.get(dot)
            if not lead:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "lead not found"})
                continue
            if lead.get("outreach_status") in {"do_not_contact", "not_interested"}:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": lead["outreach_status"]})
                continue
            email = (lead.get("email_address") or "").strip()
            if not email or "@" not in email:
                result["skipped"] += 1
                result["items"].append({"dot_number": dot, "status": "skipped", "reason": "missing email"})
                continue
            extra = {"sender_name": settings.get("sender_name"), "sender_postal_address": settings.get("postal_address")}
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
                tracking_token = secrets.token_urlsafe(18)
                message_id = send_email(client, settings, email, subject, body, tracking_pixel_url(request, tracking_token))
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
                    "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, template_id, lead.get("sequence_id"), 0, email, subject, body, message_id, tracking_token, "sent", "", ts),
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
                conn.execute(
                    "INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, template_id, lead.get("sequence_id"), 0, candidate["email"], candidate["subject"], candidate["body"], "pending", iso_z(scheduled_dt), 0, "", ts, ts),
                )
                existing = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
                if not existing:
                    conn.execute(
                        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                        (dot, "queued", "direct-send", "", ts, ts),
                    )
                record_event(conn, dot, "direct_email_queued", "email", template_id, lead.get("sequence_id"), f"scheduled {iso_z(scheduled_dt)}")
                result["last_scheduled_at"] = iso_z(scheduled_dt)
                scheduled_dt += timedelta(seconds=random.randint(60, 300))
        conn.commit()
        return result
    finally:
        conn.close()


@router.post("/api/ses/run")
def run_due_sending(payload: dict[str, Any], request: Request):
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    dry_run = bool(payload.get("dry_run", True))
    conn = connect()
    result: dict[str, Any] = {"dry_run": dry_run, "sent": 0, "failed": 0, "skipped": 0, "items": []}
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        settings = ses_settings(conn)
        if not dry_run and settings.get("sqs_queue_url"):
            try:
                result["event_poll"] = poll_sqs_messages(settings, conn, 1)
            except Exception as exc:
                result["event_poll_error"] = clean_aws_error(exc)
        daily_limit = max(1, min(int(settings.get("daily_limit") or 20), 2000))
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
            SELECT ol.dot_number,ol.status,ol.sequence_id,ol.current_step,ol.next_follow_up,
                   l.legal_name,l.company_officer,l.email_address,l.phy_state,l.power_units,l.docket_number
            FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            WHERE ol.sequence_id IS NOT NULL
              AND ol.status IN ('queued','follow_up')
              AND coalesce(ol.next_follow_up, date('now')) <= date('now')
            ORDER BY coalesce(ol.next_follow_up, date('now')) ASC, ol.updated_at ASC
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
            subject = render_text(template["subject"], lead, extra)
            body = render_text(template["body"], lead, extra)
            item = {"dot_number": dot, "recipient": email, "step_order": step["step_order"], "subject": subject}
            if dry_run:
                item["status"] = "would_send"
                result["items"].append(item)
                continue
            try:
                require_sender(settings)
                tracking_token = secrets.token_urlsafe(18)
                message_id = send_email(client, settings, email, subject, body, tracking_pixel_url(request, tracking_token))
                ts = now_iso()
                following = next_step(conn, int(lead["sequence_id"]), int(step["step_order"]))
                if following:
                    delay_delta = max(0, int(following["delay_days"] or 0) - int(step["delay_days"] or 0))
                    follow_up = (today + timedelta(days=delay_delta)).isoformat()
                    new_status = "follow_up"
                else:
                    follow_up = None
                    new_status = "nurture"
                conn.execute(
                    "UPDATE outreach_leads SET status=?,current_step=?,next_follow_up=?,last_contacted_at=?,updated_at=? WHERE dot_number=?",
                    (new_status, int(step["step_order"]), follow_up, ts, ts, dot),
                )
                conn.execute(
                    "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, step["template_id"], lead["sequence_id"], step["step_order"], email, subject, body, message_id, tracking_token, "sent", "", ts),
                )
                record_event(conn, dot, "email_sent", "email", step["template_id"], lead["sequence_id"], f"SES message {message_id}")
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


def process_send_queue(max_items: int = 1) -> dict[str, Any]:
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    processed: list[dict[str, Any]] = []
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        settings = ses_settings(conn)
        daily_limit = max(1, min(int(settings.get("daily_limit") or 20), 2000))
        for _ in range(max(1, min(max_items, 20))):
            ts_now = now_iso()
            claim = conn.execute(
                """
                UPDATE send_queue SET status='processing',attempts=attempts+1,updated_at=?
                WHERE id=(
                    SELECT id FROM send_queue
                    WHERE status='pending' AND scheduled_at<=?
                    ORDER BY scheduled_at ASC LIMIT 1
                ) AND status='pending'
                RETURNING *
                """,
                (ts_now, ts_now),
            ).fetchone()
            conn.commit()
            if not claim:
                break
            item: dict[str, Any] = {"id": claim["id"], "dot_number": claim["dot_number"], "recipient": claim["recipient"]}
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
                require_sender(settings)
                client = mail_client(settings)
                tracking_token = secrets.token_urlsafe(18)
                base_url = public_base_url(settings)
                pixel_url = tracking_pixel_url_from_base(base_url, tracking_token) if base_url else ""
                message_id = send_email(client, settings, claim["recipient"], claim["subject"], claim["body"], pixel_url)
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
                cursor = conn.execute(
                    "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (dot, claim["template_id"], claim["sequence_id"], claim["step_order"], claim["recipient"], claim["subject"], claim["body"], message_id, tracking_token, "sent", "", ts),
                )
                conn.execute(
                    "UPDATE send_queue SET status='sent',sent_message_id=?,error='',updated_at=? WHERE id=?",
                    (cursor.lastrowid, ts, claim["id"]),
                )
                record_event(conn, dot, "direct_email_sent", "email", claim["template_id"], claim["sequence_id"], f"queued message {message_id}")
                conn.commit()
                item.update({"status": "sent", "message_id": message_id})
            except Exception as exc:
                error = clean_aws_error(exc)
                attempts = int(claim["attempts"] or 1)
                retry = attempts < 3
                ts = now_iso()
                if retry:
                    retry_dt = datetime.utcnow().replace(microsecond=0) + timedelta(minutes=15)
                    conn.execute(
                        "UPDATE send_queue SET status='pending',scheduled_at=?,error=?,updated_at=? WHERE id=?",
                        (iso_z(retry_dt), error[:1000], ts, claim["id"]),
                    )
                    item.update({"status": "retry_scheduled", "error": error, "scheduled_at": iso_z(retry_dt)})
                else:
                    conn.execute(
                        "UPDATE send_queue SET status='failed',error=?,updated_at=? WHERE id=?",
                        (error[:1000], ts, claim["id"]),
                    )
                    conn.execute(
                        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,status,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (claim["dot_number"], claim["template_id"], claim["sequence_id"], claim["step_order"], claim["recipient"], claim["subject"], claim["body"], "", "failed", error, ts),
                    )
                    item.update({"status": "failed", "error": error})
                record_event(conn, claim["dot_number"], "direct_email_retry" if retry else "direct_email_failed", "email", claim["template_id"], claim["sequence_id"], error)
                conn.commit()
            processed.append(item)
        return {"processed": len(processed), "items": processed}
    finally:
        conn.close()


async def staggered_sender_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(process_send_queue, 1)
        except Exception:
            pass
        await asyncio.sleep(15)


def start_staggered_sender(app) -> None:
    if os.environ.get("ENABLE_STAGGERED_SENDER") != "1":
        return
    if getattr(app.state, "staggered_sender_task", None):
        return
    conn = connect()
    try:
        conn.execute("UPDATE send_queue SET status='pending',updated_at=? WHERE status='processing'", (now_iso(),))
        conn.commit()
    finally:
        conn.close()
    app.state.staggered_sender_task = asyncio.create_task(staggered_sender_loop())


@router.post("/api/ses/process-queue")
def process_send_queue_endpoint(payload: dict[str, Any] | None = None):
    return process_send_queue(int((payload or {}).get("limit") or 1))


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
    if notification_type == "Bounce":
        bounce = message.get("bounce", {})
        permanent = bounce.get("bounceType") == "Permanent"
        recipients = [r.get("emailAddress", "") for r in bounce.get("recipients", [])]
    elif notification_type == "Complaint":
        recipients = [r.get("emailAddress", "") for r in message.get("complaint", {}).get("complainedRecipients", [])]
        permanent = True
    suppressed = 0
    if permanent:
        for email in recipients:
            if email:
                suppressed += suppress_email(conn, email, f"SES {notification_type} suppression")
    return {
        "event_type": event_type,
        "notification_type": notification_type,
        "recipients": recipients,
        "permanent": permanent,
        "suppressed": suppressed,
    }


def aws_client(service: str, settings: dict[str, str]):
    if boto3 is None:
        raise HTTPException(status_code=503, detail="boto3 is not installed")
    kwargs = {"region_name": settings.get("region") or "us-east-1"}
    if Config is not None:
        kwargs["config"] = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
    return boto3.client(service, **kwargs)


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
                sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
            except Exception as exc:
                errors.append(clean_aws_error(exc))
    return {"polled": 1, "processed": processed, "suppressed": suppressed, "errors": errors[:5]}


def suppress_email(conn: sqlite3.Connection, email: str, reason: str) -> int:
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


@router.post("/api/ses/poll-events")
def poll_ses_events(payload: dict[str, Any] | None = None):
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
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


@router.post("/api/ses/events")
async def receive_ses_events(request: Request):
    expected = os.environ.get("SES_WEBHOOK_TOKEN") or ses_settings().get("webhook_token")
    if not expected or request.query_params.get("token") != expected:
        raise HTTPException(status_code=401, detail="Invalid SES webhook token")
    payload = await request.json()
    conn = connect()
    suppressed = 0
    event_type = payload.get("Type") or "unknown"
    detail: dict[str, Any] = {}
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        raw = json.dumps(payload)[:20000]
        conn.execute("INSERT INTO ses_events(event_type,payload,created_at) VALUES(?,?,?)", (event_type, raw, now_iso()))
        if payload.get("Type") == "SubscriptionConfirmation":
            detail["subscribe_url"] = payload.get("SubscribeURL")
        elif payload.get("Type") == "Notification":
            try:
                message = json.loads(payload.get("Message") or "{}")
            except Exception:
                message = {}
            notification_type = message.get("notificationType") or message.get("eventType")
            recipients: list[str] = []
            permanent = False
            if notification_type == "Bounce":
                bounce = message.get("bounce", {})
                permanent = bounce.get("bounceType") == "Permanent"
                recipients = [r.get("emailAddress", "") for r in bounce.get("recipients", [])]
            elif notification_type == "Complaint":
                recipients = [r.get("emailAddress", "") for r in message.get("complaint", {}).get("complainedRecipients", [])]
                permanent = True
            detail = {"notification_type": notification_type, "recipients": recipients, "permanent": permanent}
            if permanent:
                for email in recipients:
                    if email:
                        suppressed += suppress_email(conn, email, f"SES {notification_type} suppression")
        conn.commit()
        return {"ok": True, "event_type": event_type, "suppressed": suppressed, **detail}
    finally:
        conn.close()


@router.get("/api/track/open/{token}.gif")
def track_open(token: str):
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM sent_messages WHERE tracking_token=?", (token,)).fetchone()
        if row:
            ts = now_iso()
            first_open = not row["opened_at"]
            conn.execute(
                "UPDATE sent_messages SET opened_at=coalesce(opened_at,?),open_count=coalesce(open_count,0)+1,last_opened_at=? WHERE id=?",
                (ts, ts, row["id"]),
            )
            if first_open:
                record_event(conn, row["dot_number"], "email_opened", "email", row["template_id"], row["sequence_id"], row["recipient"])
            conn.commit()
    finally:
        conn.close()
    pixel = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
    return Response(
        content=pixel,
        media_type="image/gif",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
    )


@router.get("/api/ses/messages")
def list_sent_messages(limit: int = 50):
    conn = connect()
    try:
        limit = max(1, min(limit, 200))
        return {"rows": rows(conn, "SELECT * FROM sent_messages ORDER BY id DESC LIMIT ?", (limit,))}
    finally:
        conn.close()
