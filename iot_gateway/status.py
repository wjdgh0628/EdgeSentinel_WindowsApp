from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

KST = timezone(timedelta(hours=9))

GATEWAY_WILL_PAYLOAD: Dict[str, Any] = {
    "status": "offline",
    "broker_connected": False,
}


def utc_sqlite_to_kst_iso(ts: Optional[str]) -> Optional[str]:
    """Convert SQLite naive UTC CURRENT_TIMESTAMP ('YYYY-MM-DD HH:MM:SS') to KST ISO 8601."""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(KST).isoformat(timespec="seconds")
    except ValueError:
        return ts


def count_spool_files(spool_dir: Path) -> int:
    d = Path(spool_dir)
    if not d.exists():
        return 0
    try:
        return sum(1 for _ in d.glob("*.json"))
    except OSError:
        return 0


def build_gateway_status(
    repo,
    spool_dir: Path,
    broker_connected: bool,
    timestamp: str,
) -> Dict[str, Any]:
    stats = repo.publish_stats()
    return {
        "timestamp": timestamp,
        "status": "online",
        "broker_connected": bool(broker_connected),
        "unpublished_count": stats["unpublished_count"],
        "spool_count": count_spool_files(spool_dir),
        "last_published_at": utc_sqlite_to_kst_iso(stats["last_published_at"]),
    }
