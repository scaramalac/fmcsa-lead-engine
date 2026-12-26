from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

STAGES = [
    "prospect",
    "contacted",
    "engaged",
    "negotiating",
    "won",
    "lost",
    "disqualified",
]

_ORDER = ["prospect", "contacted", "engaged", "negotiating", "won"]
_ORDER_INDEX = {stage: i for i, stage in enumerate(_ORDER)}
_TERMINAL = {"won", "lost", "disqualified"}
_EXIT_STAGES = {"lost", "disqualified"}


def _parse_ts(value: datetime | str | None) -> datetime | None:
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


def valid_transition(from_stage: str, to_stage: str) -> bool:
    """Return True when a stage transition is allowed.

    Rules:
    - forward-only along the order (prospect..won)
    - any non-terminal stage may go to lost/disqualified
    - won/lost/disqualified are terminal (no exits)
    - same-stage is not a transition
    """
    if from_stage == to_stage:
        return False
    if from_stage in _TERMINAL:
        return False
    if from_stage not in _ORDER_INDEX:
        return False
    if to_stage in _EXIT_STAGES:
        return True
    if to_stage not in _ORDER_INDEX:
        return False
    return _ORDER_INDEX[to_stage] > _ORDER_INDEX[from_stage]


def stage_of(events: list[dict[str, Any]] | None) -> str:
    """Return current stage from an event list, defaulting to 'prospect'.

    Events are evaluated in chronological order. Invalid transitions are ignored
    and do not move state.
    """
    if not events:
        return "prospect"

    normalized: list[tuple[datetime, int, str]] = []
    for i, ev in enumerate(events):
        stage = ev.get("stage")
        at = _parse_ts(ev.get("at"))
        if not isinstance(stage, str) or at is None:
            continue
        normalized.append((at, i, stage))
    normalized.sort(key=lambda x: (x[0], x[1]))

    current = "prospect"
    for _, _, stage in normalized:
        if valid_transition(current, stage):
            current = stage
    return current


def pipeline_summary(
    opps: list[dict[str, Any]] | None,
    now: datetime | str,
    stale_days: int = 14,
) -> dict[str, Any]:
    """Summarize opportunities by stage.

    Returns per-stage count/value totals and stale count. An opportunity is stale
    when updated_at is older than stale_days relative to now. Naive datetimes are
    treated as UTC. Never uses wall clock.
    """
    now_dt = _parse_ts(now)
    if now_dt is None:
        raise ValueError("now is required")

    stages: dict[str, dict[str, Any]] = {
        stage: {"count": 0, "value": 0.0} for stage in STAGES
    }
    stale_count = 0
    total_count = 0
    total_value = 0.0

    for opp in opps or []:
        stage = opp.get("stage", "prospect")
        if stage not in stages:
            # Keep unknown stages visible but don't break totals shape.
            stages[stage] = {"count": 0, "value": 0.0}
        raw_value = opp.get("value", 0)
        try:
            value = float(raw_value) if raw_value is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0

        stages[stage]["count"] += 1
        stages[stage]["value"] += value
        total_count += 1
        total_value += value

        updated_at = _parse_ts(opp.get("updated_at"))
        if updated_at is not None:
            age = now_dt - updated_at
            if age > timedelta(days=stale_days):
                stale_count += 1

    # normalize int-like floats for cleanliness
    for stage, data in stages.items():
        v = data["value"]
        if isinstance(v, float) and v.is_integer():
            data["value"] = int(v)
    if isinstance(total_value, float) and total_value.is_integer():
        total_value = int(total_value)

    return {
        "stages": stages,
        "stale_count": stale_count,
        "stale_days": stale_days,
        "total_count": total_count,
        "total_value": total_value,
    }
