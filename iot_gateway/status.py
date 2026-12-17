from pathlib import Path
from typing import Any, Dict

GATEWAY_WILL_PAYLOAD: Dict[str, Any] = {
    "status": "offline",
    "broker_connected": False,
}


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
        "last_published_at": stats["last_published_at"],
    }
