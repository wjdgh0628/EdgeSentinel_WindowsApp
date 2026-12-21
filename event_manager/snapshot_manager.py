import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class SnapshotManager:
    def __init__(
        self,
        project_root: Path,
        base_dir: str = "data/events",
        jpeg_quality: int = 90,
        annotate_snapshots: bool = True,
    ) -> None:
        self.project_root = Path(project_root)
        self.base_dir = base_dir
        self.jpeg_quality = jpeg_quality
        self.annotate_snapshots = bool(annotate_snapshots)
        self.saved_count = 0
        self.failed_count = 0

    def save(
        self,
        frame: np.ndarray,
        event_id: str,
        captured_at: str,
        overlay: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Return project-relative POSIX path on success, None on failure."""
        try:
            img_to_save = frame
            if overlay is not None and self.annotate_snapshots:
                try:
                    from ai_engine.overlay import draw_overlay

                    img_to_save = draw_overlay(frame, overlay)
                except Exception as exc:
                    logger.warning("Snapshot annotation failed for %s; saving raw frame: %s", event_id, exc)
                    img_to_save = frame

            day = datetime.fromisoformat(captured_at)
            rel = Path(self.base_dir) / day.strftime("%Y/%m/%d") / f"{event_id}.jpg"
            path = self.project_root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            ok, buf = cv2.imencode(".jpg", img_to_save, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
            if not ok:
                raise OSError("JPEG encode failed")
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(buf.tobytes())
            os.replace(tmp, path)
            self.saved_count += 1
            return rel.as_posix()
        except (OSError, ValueError, cv2.error) as exc:
            self.failed_count += 1
            logger.error("Snapshot save failed for %s: %s", event_id, exc)
            return None
