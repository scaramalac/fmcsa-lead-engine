from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

STAGES: tuple[str, ...] = ("new", "contacted", "engaged", "qualified", "won", "lost")
TERMINAL_STAGES: frozenset[str] = frozenset({"won", "lost"})

# Legal transitions: forward one step, or to lost from any non-terminal stage.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "new": frozenset({"contacted", "lost"}),
    "contacted": frozenset({"engaged", "lost"}),
    "engaged": frozenset({"qualified", "lost"}),
    "qualified": frozenset({"won", "lost"}),
    "won": frozenset(),
    "lost": frozenset(),
}


def _parse_dt(value: datetime | str) -> datetime:
    """Parse datetime/ISO string. Naive datetimes are treated as UTC."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    else:
        raise TypeError(f"unsupported datetime type: {type(value)!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _as_tz(value: datetime | str, tz_name: str) -> datetime:
    return _parse_dt(value).astimezone(ZoneInfo(tz_name))


def normalize_stage(stage: str) -> str:
    s = str(stage or "").strip().lower()
    if s not in STAGES:
        raise ValueError(f"unknown stage: {stage!r}")
    return s


def can_transition(from_stage: str, to_stage: str) -> bool:
    src = normalize_stage(from_stage)
    dst = normalize_stage(to_stage)
    return dst in ALLOWED_TRANSITIONS[src]


def assert_transition(from_stage: str, to_stage: str) -> None:
    src = normalize_stage(from_stage)
    dst = normalize_stage(to_stage)
    if dst not in ALLOWED_TRANSITIONS[src]:
        allowed = sorted(ALLOWED_TRANSITIONS[src])
        raise ValueError(
            f"invalid transition: {src!r} -> {dst!r}; allowed: {allowed}"
        )


def stage_entry_timestamp(at: datetime | str, tz_name: str) -> datetime:
    """Return a zoneinfo-aware stage-entry timestamp in tz_name.

    Naive `at` is treated as UTC (project convention), then converted to tz_name.
    """
    # Validate tz up front.
    ZoneInfo(tz_name)
    return _as_tz(at, tz_name)


def transition_opportunity(
    opportunity: dict[str, Any] | None,
    to_stage: str,
    at: datetime | str,
    *,
    tz_name: str = "UTC",
    actor: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Apply a stage transition and return a new opportunity dict.

    - Pure: does not mutate the input opportunity or its history.
    - Enforces legal transitions.
    - Computes stage_entered_at as a zoneinfo-aware datetime in tz_name.
    - Appends a history entry with from/to/at/actor/reason.
    """
    base: dict[str, Any] = dict(opportunity or {})
    from_stage = normalize_stage(base.get("stage", "new"))
    dst = normalize_stage(to_stage)
    assert_transition(from_stage, dst)

    ts = stage_entry_timestamp(at, tz_name)
    history_in = base.get("history") or []
    if not isinstance(history_in, list):
        raise TypeError("history must be a list")
    history = [dict(h) for h in history_in]
    entry: dict[str, Any] = {
        "from": from_stage,
        "to": dst,
        "at": ts,
    }
    if actor is not None:
        entry["actor"] = actor
    if reason is not None:
        entry["reason"] = reason
    history.append(entry)

    out = dict(base)
    out["stage"] = dst
    out["stage_entered_at"] = ts
    out["history"] = history
    return out


def _coerce_number(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_probability(value: Any) -> float:
    """Normalize probability to 0..1.

    Accepts 0-1 or 0-100 (values > 1 treated as percentages).
    Invalid/missing values become 0.0. Clamped to [0, 1].
    """
    p = _coerce_number(value, 0.0)
    if p > 1:
        p = p / 100.0
    if p < 0:
        return 0.0
    if p > 1:
        return 1.0
    return p


def aggregate_pipeline(
    opportunities: list[dict[str, Any]] | None,
    *,
    tz_name: str = "UTC",
    as_of: datetime | str | None = None,
) -> dict[str, Any]:
    """Aggregate value/probability per stage.

    Returns a dict keyed by stage with:
      - count
      - value_sum (sum of `value`, default 0)
      - weighted_value_sum (sum of value * normalized probability)
      - avg_probability (mean of normalized probability over opportunities in stage; 0 if none)
      - probability_sum
      - as_of (zoneinfo-aware datetime in tz_name when provided, else None)

    Unknown stages raise ValueError. Pure; no mutation.
    """
    as_of_dt = stage_entry_timestamp(as_of, tz_name) if as_of is not None else None
    # Validate tz even when as_of is None.
    ZoneInfo(tz_name)

    buckets: dict[str, dict[str, Any]] = {}
    for stage in STAGES:
        buckets[stage] = {
            "count": 0,
            "value_sum": 0.0,
            "weighted_value_sum": 0.0,
            "probability_sum": 0.0,
            "avg_probability": 0.0,
        }

    for opp in opportunities or []:
        stage = normalize_stage((opp or {}).get("stage", "new"))
        value = _coerce_number((opp or {}).get("value"), 0.0)
        prob = _normalize_probability((opp or {}).get("probability"))
        b = buckets[stage]
        b["count"] += 1
        b["value_sum"] += value
        b["probability_sum"] += prob
        b["weighted_value_sum"] += value * prob

    for stage in STAGES:
        b = buckets[stage]
        count = b["count"]
        b["avg_probability"] = (b["probability_sum"] / count) if count else 0.0
        # Round for stable JSON-ish numbers without losing meaning.
        b["value_sum"] = float(b["value_sum"])
        b["weighted_value_sum"] = float(b["weighted_value_sum"])
        b["probability_sum"] = float(b["probability_sum"])
        b["avg_probability"] = float(b["avg_probability"])

    totals = {
        "count": sum(buckets[s]["count"] for s in STAGES),
        "value_sum": float(sum(buckets[s]["value_sum"] for s in STAGES)),
        "weighted_value_sum": float(sum(buckets[s]["weighted_value_sum"] for s in STAGES)),
    }
    open_stages = [s for s in STAGES if s not in TERMINAL_STAGES]
    totals["open_value_sum"] = float(sum(buckets[s]["value_sum"] for s in open_stages))
    totals["open_weighted_value_sum"] = float(
        sum(buckets[s]["weighted_value_sum"] for s in open_stages)
    )

    return {
        "as_of": as_of_dt,
        "tz": tz_name,
        "stages": buckets,
        "totals": totals,
    }


# --- QWEN-029: opportunity record CRUD helpers (synthetic in-memory) ---

_INITIALIZED: bool = False
_OPPORTUNITIES: dict[str, dict[str, Any]] = {}  # dot_number -> opportunity record


def init() -> None:
    """Initialize the in-memory opportunity store (idempotent)."""
    global _INITIALIZED
    _INITIALIZED = True


def create(dot_number: str, stage: str = "new", value: float = 0.0, owner: str | None = None) -> dict[str, Any]:
    """Create a new opportunity record in-memory."""
    global _INITIALIZED
    if not _INITIALIZED:
        init()
    normalized = normalize_stage(stage)
    opp: dict[str, Any] = {
        "dot_number": dot_number,
        "stage": normalized,
        "value": value,
        "owner": owner,
        "history": [],
    }
    _OPPORTUNITIES[dot_number] = opp
    return opp


def get(dot_number: str) -> dict[str, Any] | None:
    """Retrieve an opportunity record by dot_number."""
    return _OPPORTUNITIES.get(dot_number)


def update(dot_number: str, stage: str | None = None, value: float | None = None, owner: str | None = None) -> dict[str, Any] | None:
    """Update an existing opportunity record by dot_number."""
    opp = get(dot_number)
    if opp is None:
        return None
    if stage is not None:
        opp["stage"] = normalize_stage(stage)
    if value is not None:
        opp["value"] = value
    if owner is not None:
        opp["owner"] = owner
    return opp


def delete(dot_number: str) -> bool:
    """Delete an opportunity record by dot_number. Returns True if deleted."""
    if dot_number in _OPPORTUNITIES:
        del _OPPORTUNITIES[dot_number]
        return True
    return False


def list_by_owner(owner: str) -> list[dict[str, Any]]:
    """List all opportunities owned by the given owner."""
    return [opp for opp in _OPPORTUNITIES.values() if opp.get("owner") == owner]


def list_by_stage(stage: str) -> list[dict[str, Any]]:
    """List all opportunities in the given stage."""
    normalized = normalize_stage(stage)
    return [opp for opp in _OPPORTUNITIES.values() if opp.get("stage") == normalized]


def list_all() -> list[dict[str, Any]]:
    """List all opportunity records."""
    return list(_OPPORTUNITIES.values())


# --- QWEN-029: contact linkage by dot_number ---

def link_contact(dot_number: str, contact_name: str | None = None, contact_email: str | None = None) -> dict[str, Any] | None:
    """Link contact information to an opportunity by dot_number."""
    opp = get(dot_number)
    if opp is None:
        return None
    if contact_name is not None:
        opp["contact_name"] = contact_name
    if contact_email is not None:
        opp["contact_email"] = contact_email
    return opp


def get_contact(dot_number: str) -> dict[str, Any] | None:
    """Get contact information for an opportunity by dot_number."""
    opp = get(dot_number)
    if opp is None:
        return None
    return {
        "dot_number": opp.get("dot_number"),
        "contact_name": opp.get("contact_name"),
        "contact_email": opp.get("contact_email"),
    }


# Aliars for backward compatibility / shorthand
__all__ = [
    "STAGES",
    "TERMINAL_STAGES",
    "ALLOWED_TRANSITIONS",
    "normalize_stage",
    "can_transition",
    "assert_transition",
    "stage_entry_timestamp",
    "transition_opportunity",
    "_coerce_number",
    "_normalize_probability",
    "aggregate_pipeline",
    "init",
    "create",
    "get",
    "update",
    "delete",
    "list_by_owner",
    "list_by_stage",
    "list_all",
    "link_contact",
    "get_contact",
]