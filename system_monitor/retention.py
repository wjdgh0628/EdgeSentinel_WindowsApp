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
