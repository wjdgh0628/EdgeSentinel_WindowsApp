"""Timestamp normalization, range parsing, and KST formatting (no MQTT dependency)."""

import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

KST = timezone(timedelta(hours=9))
DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class InvalidRangeError(ValueError):
    """Raised when a date/time query range is malformed or out of bounds."""


def utc_sqlite_to_kst_iso(ts: Optional[str]) -> Optional[str]:
    """Convert SQLite CURRENT_TIMESTAMP ('YYYY-MM-DD HH:MM:SS' UTC) to KST ISO 8601."""
    if not ts:
        return None
    s = str(ts).strip()
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone(KST).isoformat(timespec="seconds")
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(KST).isoformat(timespec="seconds")
    except ValueError:
        return s


def now_kst_iso(now_dt: Optional[datetime] = None) -> str:
    dt = now_dt if now_dt is not None else datetime.now(KST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST).isoformat(timespec="seconds")


def parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip().replace(" ", "+")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except ValueError:
        return None


def _parse_bound(raw: str, is_end: bool) -> datetime:
    s = raw.strip()
    if DATE_ONLY_RE.match(s):
        try:
            d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=KST)
        except ValueError as exc:
            raise InvalidRangeError(f"Invalid date: {raw}") from exc
        return d + timedelta(days=1) if is_end else d
    dt = parse_iso_dt(s)
    if dt is None:
        raise InvalidRangeError(f"Invalid ISO 8601 timestamp: {raw}")
    return dt


def parse_range(
    from_: Optional[str],
    to: Optional[str],
    default_span: timedelta,
    max_span: timedelta,
    now_dt: datetime,
) -> Tuple[str, str]:
    """Parse half-open [from, to) range into KST ISO millisecond strings."""
    ref = (now_dt if now_dt.tzinfo else now_dt.replace(tzinfo=KST)).astimezone(KST)

    if from_ is None and to is None:
        to_dt = ref
        from_dt = ref - default_span
    elif from_ is not None and to is None:
        from_dt = _parse_bound(from_, is_end=False)
        to_dt = from_dt + default_span
    elif from_ is None and to is not None:
        to_dt = _parse_bound(to, is_end=True)
        from_dt = to_dt - default_span
    else:
        from_dt = _parse_bound(from_, is_end=False)
        to_dt = _parse_bound(to, is_end=True)

    if from_dt >= to_dt:
        raise InvalidRangeError("'from' must be strictly earlier than 'to'")
    if (to_dt - from_dt) > max_span:
        raise InvalidRangeError(f"Requested range exceeds maximum span of {max_span}")

    return (
        from_dt.isoformat(timespec="milliseconds"),
        to_dt.isoformat(timespec="milliseconds"),
    )


def parse_kst_date_range(date_str: Optional[str], now_dt: datetime) -> Tuple[str, str, str]:
    """Return (YYYY-MM-DD, start_iso_ms, end_iso_ms) for a KST calendar day."""
    ref = (now_dt if now_dt.tzinfo else now_dt.replace(tzinfo=KST)).astimezone(KST)
    if date_str is None:
        start_dt = ref.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        s = date_str.strip()
        if not DATE_ONLY_RE.match(s):
            raise InvalidRangeError("date must be YYYY-MM-DD")
        try:
            start_dt = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=KST)
        except ValueError as exc:
            raise InvalidRangeError(f"Invalid date: {date_str}") from exc
    end_dt = start_dt + timedelta(days=1)
    return (
        start_dt.strftime("%Y-%m-%d"),
        start_dt.isoformat(timespec="milliseconds"),
        end_dt.isoformat(timespec="milliseconds"),
    )
