from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo


def _parse_ts(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    else:
        raise TypeError(f"unsupported timestamp type: {type(value)!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _minutes_between(start: datetime, end: datetime) -> int:
    delta = end - start
    return int(delta.total_seconds() // 60)


def sla_state(
    first_inbound_at: str | datetime | None,
    first_outbound_reply_at: str | datetime | None = None,
    now: str | datetime | None = None,
    business_hours_only: bool = False,
    target_minutes: int = 240,
) -> dict[str, Any]:
    """Compute first-response SLA state for an inbox thread.

    Pure function. business_hours_only is reserved for future use (MVP: False).
    """
    _ = business_hours_only  # reserved
    inbound = _parse_ts(first_inbound_at)
    reply = _parse_ts(first_outbound_reply_at)
    now_dt = _parse_ts(now) if now is not None else datetime.now(timezone.utc)

    if inbound is None:
        return {
            "state": "pending",
            "due_at": None,
            "minutes_elapsed": 0,
            "minutes_remaining": 0,
        }

    due_at = inbound + timedelta(minutes=target_minutes)
    # Reply before inbound is data corruption; treat as met.
    if reply is not None and reply < inbound:
        elapsed = 0
        return {
            "state": "met",
            "due_at": due_at.isoformat(),
            "minutes_elapsed": elapsed,
            "minutes_remaining": max(0, target_minutes - elapsed),
        }

    if reply is not None:
        elapsed = _minutes_between(inbound, reply)
        if reply <= due_at:
            state = "met"
        else:
            state = "breached"
        remaining = _minutes_between(reply, due_at)
        return {
            "state": state,
            "due_at": due_at.isoformat(),
            "minutes_elapsed": elapsed,
            "minutes_remaining": max(0, remaining),
        }

    elapsed = _minutes_between(inbound, now_dt)
    remaining = _minutes_between(now_dt, due_at)
    if now_dt > due_at:
        state = "breached"
    else:
        state = "pending"
    return {
        "state": state,
        "due_at": due_at.isoformat(),
        "minutes_elapsed": max(0, elapsed),
        "minutes_remaining": max(0, remaining),
    }
