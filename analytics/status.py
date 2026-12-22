"""Live analytics status payload builder and atomic writer (stdlib-only)."""

import json
import logging
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence

from system_monitor.fileutil import replace_file

from .lines import LineCounter
from .tracker import Track
from .zones import ZoneConfig

logger = logging.getLogger(__name__)


def build_analytics_status(
    updated_at: str,
    instance_id: str,
    mode: str,
    fps: float,
    infer_ms_avg: float,
    analytics_ms_avg: float,
    since: str,
    configured_classes: Optional[Iterable[str]] = None,
    confirmed_tracks: Sequence[Track] = (),
    active_tracks: Sequence[Track] = (),
    zones: Sequence[ZoneConfig] = (),
    line_counter: Optional[LineCounter] = None,
    preview_ms: Optional[float] = None,
) -> Dict[str, Any]:
    if mode != "track":
        return {
            "updated_at": updated_at,
            "instance_id": instance_id,
            "mode": mode,
            "fps": round(float(fps), 1),
            "infer_ms_avg": round(float(infer_ms_avg), 1),
            "analytics_ms_avg": round(float(analytics_ms_avg), 2),
            "preview_ms": round(float(preview_ms), 2) if preview_ms is not None else None,
            "tracks": {},
            "zones": {},
            "lines": {},
            "since": since,
        }

    tracks_by_cls: Dict[str, int] = {str(c): 0 for c in (configured_classes or [])}
    for tr in confirmed_tracks:
        if tr.confirmed:
            tracks_by_cls[tr.class_name] = tracks_by_cls.get(tr.class_name, 0) + 1

    zones_summary: Dict[str, Dict[str, Any]] = {}
    for z in zones:
        occ = 0
        for tr in active_tracks:
            zst = (tr.meta.get("zones") or {}).get(z.id)
            if isinstance(zst, dict) and zst.get("state") == "inside":
                occ += 1
        zones_summary[z.id] = {"name": z.name, "occupancy": occ}

    lines_summary = line_counter.summary_counts() if line_counter is not None else {}

    return {
        "updated_at": updated_at,
        "instance_id": instance_id,
        "mode": mode,
        "fps": round(float(fps), 1),
        "infer_ms_avg": round(float(infer_ms_avg), 1),
        "analytics_ms_avg": round(float(analytics_ms_avg), 2),
        "preview_ms": round(float(preview_ms), 2) if preview_ms is not None else None,
        "tracks": tracks_by_cls,
        "zones": zones_summary,
        "lines": lines_summary,
        "since": since,
    }


def write_analytics_status(path: Path, payload: Dict[str, Any]) -> bool:
    """Atomically write analytics.json; logs warning and returns False on error."""
    target = Path(path)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        replace_file(tmp, target)
        return True
    except OSError as exc:
        logger.warning("Failed to write analytics status %s: %s", target, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False
