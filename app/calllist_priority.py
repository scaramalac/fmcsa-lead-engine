from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

# Scoring weights (deterministic, documented):
# - Negative reply: hard suppress -> score 0, reason "do not call: negative reply".
# - Positive reply base: +100 (strongest signal; dominates open-only profiles).
# - Opens: first open +10, each additional open +5 (diminishing returns).
#   (open_points = 10 + 5 * max(0, opens - 1) when opens > 0)
# - Recent open boost: +20 when last_open_at is within 48 hours of now (<= 48h).
# - Authority active boost: +5.
# All timestamps: naive datetimes treated as UTC. `now` is injected (never wall clock).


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


def score_contact(signals: dict[str, Any], now: datetime | str) -> tuple[int, list[str]]:
    """Score a contact for call-list prioritization.

    Signals (dict): opens (int), last_open_at (datetime|None),
    replied_positive (bool), replied_negative (bool), last_reply_at,
    sends (int), authority_active (bool).

    Returns (score, reasons). Negative reply suppresses all other signals.
    """
    now_dt = _parse_ts(now)
    if now_dt is None:
        raise ValueError("now is required")

    replied_negative = bool(signals.get("replied_negative", False))
    if replied_negative:
        return 0, ["do not call: negative reply"]

    reasons: list[str] = []
    score = 0

    replied_positive = bool(signals.get("replied_positive", False))
    if replied_positive:
        score += 100
        reasons.append("positive reply (+100)")

    opens_raw = signals.get("opens", 0) or 0
    try:
        opens = int(opens_raw)
    except (TypeError, ValueError):
        opens = 0
    if opens < 0:
        opens = 0

    if opens > 0:
        open_points = 10 + 5 * max(0, opens - 1)
        score += open_points
        reasons.append(f"opens {opens} (+{open_points})")

    last_open_at = _parse_ts(signals.get("last_open_at"))
    if opens > 0 and last_open_at is not None:
        age = now_dt - last_open_at
        if age <= timedelta(hours=48):
            score += 20
            reasons.append("recent open <=48h (+20)")

    authority_active = bool(signals.get("authority_active", False))
    if authority_active:
        score += 5
        reasons.append("authority active (+5)")

    return score, reasons


def rank_call_list(
    contacts: list[dict[str, Any]] | None,
    now: datetime | str,
) -> list[tuple[str, int, list[str]]]:
    """Rank contacts for call list priority.

    contacts: list of dicts with 'dot' + signal fields.
    Returns sorted list of (dot, score, reasons), highest score first.
    Ties broken deterministically by dot ascending. Zero-score contacts excluded.
    """
    now_dt = _parse_ts(now)
    if now_dt is None:
        raise ValueError("now is required")

    ranked: list[tuple[str, int, list[str]]] = []
    for contact in contacts or []:
        dot = contact.get("dot")
        if dot is None:
            continue
        dot_str = str(dot)
        score, reasons = score_contact(contact, now_dt)
        if score <= 0:
            continue
        ranked.append((dot_str, score, reasons))

    ranked.sort(key=lambda item: (-item[1], item[0]))
    return ranked
