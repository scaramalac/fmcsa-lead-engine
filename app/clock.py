"""Single clock for the whole app. Every timestamp and SQL 'now' goes through here.

Set clock_override for tests/simulations: clock_override is a datetime that
now_utc() returns instead of the real time. SQL queries use the CLOCK_SQL
fragment values bound as parameters — never 'now' inside SQL strings.
"""
import re
from datetime import datetime, timedelta, timezone

clock_override: datetime | None = None


def now_utc() -> datetime:
    if clock_override is not None:
        return clock_override
    return datetime.utcnow()


def now_iso() -> str:
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso() -> str:
    return now_utc().strftime("%Y-%m-%d")


def iso_minus(**kwargs) -> str:
    """ISO-T timestamp offset into the past, e.g. iso_minus(minutes=30)."""
    return (now_utc() - timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_plus(**kwargs) -> str:
    return (now_utc() + timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_offset(offset: str | None) -> str:
    """ISO-T timestamp with a sqlite-style offset like '-30 minutes' applied to the app clock."""
    base = now_utc()
    if offset:
        m = re.match(r"^([+-]?\d+)\s+(minute|hour|day|second)s?$", offset.strip())
        if m:
            n = int(m.group(1))
            unit = m.group(2) + "s"
            base = base + timedelta(**{unit: n})
    return base.strftime("%Y-%m-%dT%H:%M:%SZ")


def register_clock(conn) -> None:
    """Register clockts() SQL function on a sqlite connection. clockts() or clockts('-7 days')."""
    conn.create_function("clockts", -1, lambda *a: parse_offset(a[0] if a else None))

