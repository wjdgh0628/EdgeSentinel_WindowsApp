import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

KST = timezone(timedelta(hours=9))
DEFAULT_UPLINK_SHM_PATH = Path("/dev/shm/edgesentinel/uplink.json")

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


def read_uplink_status(
    uplink_shm_path: Path = DEFAULT_UPLINK_SHM_PATH,
    now_dt: Optional[datetime] = None,
    stale_sec: float = 30.0,
) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(Path(uplink_shm_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ts_str = data.get("timestamp")
    if not ts_str:
        return None
    try:
        ts_dt = datetime.fromisoformat(ts_str)
    except ValueError:
        return None
    ref = now_dt if now_dt is not None else datetime.now(KST)
    if ts_dt.tzinfo is None:
        ts_dt = ts_dt.replace(tzinfo=KST)
    if (ref - ts_dt).total_seconds() > stale_sec:
        return None
    return data


def build_gateway_status(
    repo,
    spool_dir: Path,
    broker_connected: bool,
    timestamp: str,
    uplink_shm_path: Path = DEFAULT_UPLINK_SHM_PATH,
    now_dt: Optional[datetime] = None,
    stale_sec: float = 30.0,
    max_backlog_age_hours: float = 72.0,
) -> Dict[str, Any]:
    stats = repo.publish_stats()
    ref_dt = now_dt if now_dt is not None else datetime.now(KST)
    if ref_dt.tzinfo is None:
        ref_dt = ref_dt.replace(tzinfo=KST)
    min_cap = (
        (ref_dt.astimezone(KST) - timedelta(hours=float(max_backlog_age_hours))).isoformat(timespec="milliseconds")
        if max_backlog_age_hours and float(max_backlog_age_hours) > 0
        else None
    )
    up_stats = repo.uplink_stats(min_captured_at=min_cap)
    up_shm = read_uplink_status(uplink_shm_path, now_dt=now_dt, stale_sec=stale_sec)

    if up_shm is not None:
        uplink_enabled = bool(up_shm.get("uplink_enabled", False))
        uplink_connected = bool(up_shm.get("uplink_connected", False)) if uplink_enabled else False
        uplink_backlog = up_shm.get("uplink_backlog", up_stats["uplink_backlog"])
        uplink_expired = up_shm.get("expired", up_stats["uplink_expired"])
        last_uplinked_at = up_shm.get("last_uplinked_at", up_stats["last_uplinked_at"])
    else:
        uplink_enabled = False
        uplink_connected = False
        uplink_backlog = up_stats["uplink_backlog"]
        uplink_expired = up_stats["uplink_expired"]
        last_uplinked_at = up_stats["last_uplinked_at"]

    return {
        "timestamp": timestamp,
        "status": "online",
        "broker_connected": bool(broker_connected),
        "unpublished_count": stats["unpublished_count"],
        "spool_count": count_spool_files(spool_dir),
        "last_published_at": utc_sqlite_to_kst_iso(stats["last_published_at"]),
        "uplink_enabled": uplink_enabled,
        "uplink_connected": uplink_connected,
        "uplink_backlog": uplink_backlog,
        "expired": uplink_expired,
        "last_uplinked_at": last_uplinked_at,
    }
