import logging
import time
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)


def select_expired_snapshots(root: Path, base_dir: str, max_age_days: float, max_total_mb: float) -> List[str]:
    files = []
    for path in (Path(root) / base_dir).rglob("*.jpg"):
        try:
            stat = path.stat()
        except OSError:
            continue
        files.append((stat.st_mtime, stat.st_size, path))
    files.sort()
    total = sum(size for _, size, _ in files)
    cutoff = time.time() - max_age_days * 86400
    targets = []
    for mtime, size, path in files:
        if mtime >= cutoff and total <= max_total_mb * 1024 * 1024:
            break
        total -= size
        targets.append(path.relative_to(root).as_posix())
    return targets


def cleanup_snapshots(root: Path, base_dir: str, max_age_days: float, max_total_mb: float, repo) -> List[str]:
    targets = select_expired_snapshots(root, base_dir, max_age_days, max_total_mb)
    if not targets:
        return []
    if not repo.clear_snapshots(targets):
        logger.error("Skipping file deletion because DB snapshot update failed for %d files", len(targets))
        return []
    removed = []
    for rel_path in targets:
        path = Path(root) / rel_path
        try:
            path.unlink(missing_ok=True)
            removed.append(rel_path)
        except OSError as exc:
            logger.error("DB updated, but cannot delete %s (will retry next cycle): %s", path, exc)
    return removed


def resolve_storage_retention(st_cfg: dict) -> dict:
    event_days = int(st_cfg.get("event_retention_days", 30))
    snap_days = int(st_cfg.get("snapshot_retention_days", 7))
    snap_max_mb = float(st_cfg.get("snapshot_max_total_mb", 2000))
    db_warn_mb = float(st_cfg.get("db_warn_mb", 1024))
    if event_days < snap_days:
        logger.warning(
            "storage.event_retention_days (%d) < snapshot_retention_days (%d); clamping event_retention_days to %d",
            event_days,
            snap_days,
            snap_days,
        )
        event_days = snap_days
    return {
        "event_retention_days": event_days,
        "snapshot_retention_days": snap_days,
        "snapshot_max_total_mb": snap_max_mb,
        "db_warn_mb": db_warn_mb,
    }


def remove_snapshot_files(root: Path, snapshot_paths: List[str]) -> int:
    root_resolved = Path(root).resolve()
    removed = 0
    for rel_path in snapshot_paths:
        if not rel_path:
            continue
        try:
            target = (root_resolved / rel_path).resolve()
            if root_resolved != target and root_resolved in target.parents:
                if target.exists():
                    target.unlink()
                    removed += 1
            else:
                logger.warning("Skipping snapshot path outside project root: %s", rel_path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Failed to delete snapshot %s: %s", rel_path, exc)
    return removed


def db_size_mb(db_path: Path) -> float:
    total_bytes = 0
    base = Path(db_path)
    for p in (base, Path(str(base) + "-wal")):
        try:
            total_bytes += p.stat().st_size
        except OSError:
            continue
    return round(total_bytes / (1024 * 1024), 1)
