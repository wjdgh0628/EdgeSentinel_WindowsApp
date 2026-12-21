"""Timestamp normalization and formatting helpers (KST ISO 8601, no MQTT dependency)."""

from datetime import datetime, timedelta, timezone
from typing import Optional

KST = timezone(timedelta(hours=9))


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
    try:
        dt = datetime.fromisoformat(raw.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt
    except ValueError:
        return None
