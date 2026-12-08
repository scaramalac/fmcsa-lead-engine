"""Alerting engine: one alert per event, email + SMS, /health support."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta

ALERT_TYPES = [
    "worker_stall",
    "auto_pause",
    "queue_empty",
    "bounce_rate",
    "complaint_rate",
    "positive_waiting",
    "backup_failed",
    "refresh_failed",
    "disk_full",
]

DEFAULTS = {
    "alert_sms_number": "",
    "alert_email_enabled": "1",
    "alert_sms_enabled": "1",
}


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, alert_type TEXT, dedupe_key TEXT, message TEXT, created_at TEXT, cleared_at TEXT, notified INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_dedupe ON alerts(dedupe_key, cleared_at)")
    conn.commit()


def now_iso() -> str:
    from app.clock import now_iso as _clock_now_iso
    return _clock_now_iso()


def _get(conn, key, default=""):
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row:
            return row["value"] if not isinstance(row, tuple) else row[0]
    except Exception:
        pass
    return DEFAULTS.get(key, default)


def send_sms(conn, settings, message: str) -> bool:
    number = (_get(conn, "alert_sms_number") or "").strip()
    if not number or _get(conn, "alert_sms_enabled", "1") not in ("1", "true", "on"):
        return False
    try:
        import boto3
        client = boto3.client(
            "sns",
            region_name=settings.get("region") or "us-east-2",
            aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
        )
        client.publish(PhoneNumber=number, Message=message[:320], MessageAttributes={'AWS.SNS.SMS.SMSType': {'DataType': 'String', 'StringValue': 'Transactional'}})
        return True
    except Exception as exc:
        print(f"SMS ALERT FAILURE: {type(exc).__name__}: {exc}", flush=True)
        return False


def fire_alert(conn, settings, alert_type: str, dedupe_key: str, message: str) -> bool:
    """Insert one alert row per (type,key) while active. Returns True if a notification was sent."""
    ensure_schema(conn)
    existing = conn.execute(
        "SELECT id FROM alerts WHERE alert_type=? AND dedupe_key=? AND cleared_at IS NULL",
        (alert_type, dedupe_key),
    ).fetchone()
    if existing:
        return False
    ts = now_iso()
    conn.execute(
        "INSERT INTO alerts(alert_type,dedupe_key,message,created_at,notified) VALUES(?,?,?,?,1)",
        (alert_type, dedupe_key, message[:900], ts),
    )
    try:
        from app import authx
        authx.ensure_auth_schema(conn)
        conn.execute(
            "INSERT INTO audit_log(created_at,email,action,detail,ip) VALUES(?,?,?,?,?)",
            (ts, "system", "alert:" + alert_type, message[:900], ""),
        )
    except Exception as exc:
        print(f"AUDIT-ALERT WRITE ERROR: {exc}", flush=True)
    conn.commit()
    sent_any = False
    if _get(conn, "alert_email_enabled", "1") in ("1", "true", "on"):
        try:
            from app.ses import send_notification
            if send_notification(conn, settings, f"FMCSA alert: {alert_type.replace('_', ' ')}", message):
                sent_any = True
        except Exception as exc:
            print(f"ALERT EMAIL ERROR: {exc}", flush=True)
    if send_sms(conn, settings, f"FMCSA alert ({alert_type}): {message[:280]}"):
        sent_any = True
    return sent_any


def clear_alert(conn, alert_type: str, dedupe_key: str) -> None:
    ensure_schema(conn)
    ts = now_iso()
    conn.execute(
        "UPDATE alerts SET cleared_at=? WHERE alert_type=? AND dedupe_key=? AND cleared_at IS NULL",
        (ts, alert_type, dedupe_key),
    )
    conn.commit()


def evaluate(conn, settings, fmcsa_path: str) -> dict:
    try:
        from app.clock import register_clock
        register_clock(conn)
    except Exception:
        pass
    """Run all alert conditions once. Returns {fired: [...], cleared: [...], active: [...]}."""
    ensure_schema(conn)
    out = {"fired": [], "cleared": [], "active": []}

    def cond(alert_type, key, firing, message):
        if firing:
            if fire_alert(conn, settings, alert_type, key, message):
                out["fired"].append(alert_type)
            out["active"].append(alert_type)
        else:
            before = conn.execute("SELECT count(*) FROM alerts WHERE alert_type=? AND dedupe_key=? AND cleared_at IS NULL", (alert_type, key)).fetchone()[0]
            if before:
                clear_alert(conn, alert_type, key)
                out["cleared"].append(alert_type)

    # worker stall: no queue rows processed in 15+ min during window with work pending
    try:
        from app.ses import send_window_open
        in_window = send_window_open(settings)
    except Exception:
        in_window = False
    if in_window:
        due = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending' AND scheduled_at<=?", (now_iso(),)).fetchone()[0]
        last = conn.execute("SELECT max(updated_at) m FROM send_queue WHERE status IN ('sent','failed','cancelled')").fetchone()["m"]
        # cap-throttled idleness is not a stall: if this hour's pacing budget (or the
        # daily budget) is already spent, the worker is correct to sit idle.
        caps_exhausted = False
        try:
            from app.ses import sends_this_hour, hourly_send_budget, daily_send_budget, ct_midnight_utc
            total_budget = daily_send_budget(conn, settings)
            already_today = int((conn.execute("SELECT count(*) c FROM sent_messages WHERE status='sent' AND created_at>=?", (ct_midnight_utc(),)).fetchone()["c"] or 0))
            in_flight = int((conn.execute("SELECT count(*) c FROM send_queue WHERE status='processing'").fetchone()["c"] or 0))
            if already_today + in_flight >= total_budget:
                caps_exhausted = True
            else:
                hour_budget = hourly_send_budget(settings, total_budget, already_today)
                if sends_this_hour(conn) + in_flight >= hour_budget:
                    caps_exhausted = True
                else:
                    from app.ses import hour_pace_allowance
                    if sends_this_hour(conn) + in_flight >= hour_pace_allowance(hour_budget):
                        caps_exhausted = True
        except Exception:
            caps_exhausted = False
        stall = False
        if due and not caps_exhausted:
            if not last:
                stall = True
            else:
                try:
                    last_dt = datetime.fromisoformat(str(last).replace("Z", ""))
                    stall = (datetime.utcnow() - last_dt).total_seconds() > 900
                except Exception:
                    stall = True
        cond("worker_stall", "worker", stall, f"{due} emails due but none processed for 15+ minutes inside the send window — the send worker may be dead.")
    else:
        cond("worker_stall", "worker", False, "")
        cond("queue_empty", "queue", False, "")

    # empty queue during window
    if in_window:
        pending = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0]
        cond("queue_empty", "queue", pending == 0, "Send queue is empty during the send window — autoqueue may not be filling it.")
    # bounce / complaint rates system-wide, rolling 3 days
    try:
        stat = conn.execute(
            "SELECT count(*) total, sum(case when bounced_at is not null then 1 else 0 end) bnc, sum(case when complained_at is not null then 1 else 0 end) cmp FROM sent_messages WHERE status='sent' AND created_at >= clockts('-3 days')"
        ).fetchone()
        total = int(stat["total"] or 0)
        bnc = int(stat["bnc"] or 0)
        cmp_ = int(stat["cmp"] or 0)
        brate = bnc / total if total else 0
        crate = cmp_ / total if total else 0
        cond("bounce_rate", "system", total >= 50 and brate > 0.02, f"Bounce rate {brate*100:.1f}% over 2% threshold ({bnc}/{total} sends, 3 days).")
        cond("complaint_rate", "system", total >= 50 and crate > 0.0005, f"Complaint rate {crate*100:.2f}% over 0.05% threshold ({cmp_}/{total} sends, 3 days).")
    except Exception:
        pass

    # positive reply waiting over 1 hour
    try:
        row = conn.execute(
            """SELECT count(*) c, min(rp.created_at) oldest FROM replies rp
               WHERE rp.classification IN ('positive','positive-auto')
                 AND rp.created_at <= clockts('-1 hour')
                 AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.dot_number=rp.dot_number AND sm.step_order=99 AND sm.created_at >= rp.created_at)"""
        ).fetchone()
        waiting = int(row["c"] or 0)
        cond("positive_waiting", "positive", waiting > 0, f"{waiting} positive repl{'y is' if waiting == 1 else 'ies are'} waiting over 1 hour without a response — speed-to-lead.")
    except Exception:
        pass

    # reply-rate collapse: trailing 7d reply rate falls below 40% of the 30d baseline
    # (placement problem, content fatigue, or a provider starting to junk you) — early warning.
    try:
        r7 = conn.execute("SELECT count(*) t, sum(case when replied_at is not null then 1 else 0 end) r FROM sent_messages WHERE status='sent' AND created_at >= clockts('-7 days')").fetchone()
        r30 = conn.execute("SELECT count(*) t, sum(case when replied_at is not null then 1 else 0 end) r FROM sent_messages WHERE status='sent' AND created_at >= clockts('-30 days')").fetchone()
        t7, rep7 = int(r7["t"] or 0), int(r7["r"] or 0)
        t30, rep30 = int(r30["t"] or 0), int(r30["r"] or 0)
        collapse = False
        if t7 >= 100 and t30 >= 400:
            rate7 = rep7 / t7
            rate30 = rep30 / max(1, t30)
            collapse = rate30 > 0.003 and rate7 < rate30 * 0.4
        cond("reply_rate_drop", "replyrate", collapse, f"Reply rate collapsed: {rate7*100:.2f}% last 7d vs {rate30*100:.2f}% baseline (30d). Check placement probes and provider junking.")
    except Exception:
        pass

    # backup failure marker
    try:
        marker = os.path.expanduser("~/backup-failed")
        cond("backup_failed", "backup", os.path.exists(marker), "Nightly backup failed — check backup.log on the server.")
    except Exception:
        pass

    # refresh failure
    try:
        rf = conn.execute("SELECT value FROM settings WHERE key='last_refresh_rc'").fetchone()
        rc = (rf["value"] if rf and not isinstance(rf, tuple) else (rf[0] if rf else "")) or "0"
        cond("refresh_failed", "refresh", rc not in ("", "0"), f"FMCSA data refresh failed with exit code {rc}.")
    except Exception:
        pass

    # disk usage
    try:
        usage = shutil.disk_usage(os.path.expanduser("~"))
        pct = usage.used / usage.total
        cond("disk_full", "disk", pct > 0.80, f"Disk usage at {pct*100:.0f}% — over the 80% threshold.")
    except Exception:
        pass

    return out


def health_report(conn, fmcsa_path: str) -> dict:
    out = {"ok": True, "ts": now_iso()}
    try:
        out["queue_pending"] = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0]
        row = conn.execute("SELECT max(updated_at) m FROM send_queue WHERE status IN ('sent','failed','cancelled')").fetchone()
        out["last_queue_activity"] = row["m"]
        row2 = conn.execute("SELECT max(created_at) m FROM sent_messages WHERE status='sent'").fetchone()
        out["last_sent"] = row2["m"]
        usage = shutil.disk_usage(os.path.expanduser("~"))
        out["disk_pct"] = round(100.0 * usage.used / usage.total, 1)
        out["sends_today"] = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND substr(created_at,1,10)=?", (now_iso()[:10],)).fetchone()[0]
        try:
            ensure_schema(conn)
            out["active_alerts"] = conn.execute("SELECT count(*) FROM alerts WHERE cleared_at IS NULL").fetchone()[0]
        except Exception:
            out["active_alerts"] = 0
    except Exception as exc:
        out["ok"] = False
        out["error"] = str(exc)[:200]
    return out
