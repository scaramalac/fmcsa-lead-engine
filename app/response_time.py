from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.sla import sla_state


def _parse_ts(value: datetime | str) -> datetime:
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
    return int((end - start).total_seconds() // 60)


def first_response_minutes(
    thread_events: list[dict[str, Any]],
    business_hours_only: bool = False,
) -> int | None:
    """Return minutes from first inbound to first subsequent outbound reply.

    Returns None if unanswered. Naive datetimes treated as UTC.
    Outbound before first inbound does not count. Uses FIRST inbound only.
    """
    _ = business_hours_only  # reserved; pass-through/flag acknowledged
    if not thread_events:
        return None

    normalized: list[tuple[str, datetime]] = []
    for ev in thread_events:
        direction = str(ev.get("direction", "")).lower()
        at = ev.get("at")
        if at is None or direction not in ("in", "out"):
            continue
        normalized.append((direction, _parse_ts(at)))
    if not normalized:
        return None
    normalized.sort(key=lambda x: x[1])

    first_inbound_at: datetime | None = None
    for direction, at in normalized:
        if direction == "in":
            first_inbound_at = at
            break
    if first_inbound_at is None:
        return None

    for direction, at in normalized:
        if direction == "out" and at >= first_inbound_at:
            minutes = _minutes_between(first_inbound_at, at)
            return max(0, minutes)
    return None


def summarize_threads(
    threads: dict[str, list[dict[str, Any]]],
    target_minutes: int = 240,
    now: datetime | str | None = None,
    business_hours_only: bool = False,
) -> dict[str, Any]:
    """Summarize first-response times across threads.

    Deterministic: no wall clock. If now is None, uses the maximum event
    timestamp observed across all threads (or None when no events).
    """
    # determine deterministic reference now
    max_ts: datetime | None = None
    parsed_threads: dict[str, list[tuple[str, datetime]]] = {}
    for tid, events in (threads or {}).items():
        norm: list[tuple[str, datetime]] = []
        for ev in events or []:
            direction = str(ev.get("direction", "")).lower()
            at = ev.get("at")
            if at is None or direction not in ("in", "out"):
                continue
            dt = _parse_ts(at)
            norm.append((direction, dt))
            if max_ts is None or dt > max_ts:
                max_ts = dt
        norm.sort(key=lambda x: x[1])
        parsed_threads[tid] = norm

    ref_now = _parse_ts(now) if now is not None else max_ts

    answered = 0
    unanswered = 0
    within_target = 0
    answered_minutes: list[int] = []
    per_thread: dict[str, dict[str, Any]] = {}

    for tid, norm in parsed_threads.items():
        first_inbound = next((at for direction, at in norm if direction == "in"), None)
        first_reply = None
        if first_inbound is not None:
            for direction, at in norm:
                if direction == "out" and at >= first_inbound:
                    first_reply = at
                    break

        minutes = None
        if first_inbound is not None and first_reply is not None:
            minutes = max(0, _minutes_between(first_inbound, first_reply))

        if minutes is None:
            unanswered += 1
        else:
            answered += 1
            answered_minutes.append(minutes)
            if minutes <= target_minutes:
                within_target += 1

        # per-thread state via app.sla.sla_state for consistency.
        # Deterministic: never pass None as now (sla_state would use wall clock).
        state_now = ref_now if ref_now is not None else first_inbound
        if state_now is None:
            state_now = datetime(1970, 1, 1, tzinfo=timezone.utc)
        state = sla_state(
            first_inbound,
            first_reply,
            state_now,
            business_hours_only=business_hours_only,
            target_minutes=target_minutes,
        )
        per_thread[tid] = {
            "first_response_minutes": minutes,
            "state": state["state"],
            "due_at": state["due_at"],
        }

    answered_minutes_sorted = sorted(answered_minutes)
    median_minutes = _median(answered_minutes_sorted)
    p90_minutes = _percentile(answered_minutes_sorted, 90)

    return {
        "total_threads": len(parsed_threads),
        "answered": answered,
        "unanswered": unanswered,
        "within_target": within_target,
        "median_first_response_minutes": median_minutes,
        "p90_first_response_minutes": p90_minutes,
        "target_minutes": target_minutes,
        "threads": per_thread,
    }


def _median(sorted_vals: list[int]) -> int | None:
    n = len(sorted_vals)
    if n == 0:
        return None
    mid = n // 2
    if n % 2 == 1:
        return sorted_vals[mid]
    return int((sorted_vals[mid - 1] + sorted_vals[mid]) / 2)


def _percentile(sorted_vals: list[int], pct: int) -> int | None:
    if not sorted_vals:
        return None
    if pct <= 0:
        return sorted_vals[0]
    if pct >= 100:
        return sorted_vals[-1]
    # nearest-rank style index (deterministic)
    k = (pct / 100) * (len(sorted_vals) - 1)
    lower = int(k)
    upper = min(lower + 1, len(sorted_vals) - 1)
    if lower == upper:
        return sorted_vals[lower]
    weight = k - lower
    return int(sorted_vals[lower] + weight * (sorted_vals[upper] - sorted_vals[lower]))
