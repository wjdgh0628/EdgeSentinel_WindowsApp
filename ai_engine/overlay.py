"""OpenCV snapshot annotation helpers (kept outside stdlib-only analytics/)."""

from typing import Any, Dict, Sequence

import cv2
import numpy as np

from analytics.geometry import to_pixels


def draw_overlay(frame: np.ndarray, overlay: Dict[str, Any]) -> np.ndarray:
    """Draw zones, optional lines, other confirmed tracks, and target track onto a copy of frame."""
    if not isinstance(overlay, dict):
        raise TypeError("overlay must be a dict")
    canvas = frame.copy()
    h, w = canvas.shape[:2]

    # 1. Zones (2px outline, no translucent fill)
    for z in overlay.get("zones") or []:
        poly_norm = z["polygon"] if isinstance(z, dict) else z.polygon
        z_id = z.get("id", "") if isinstance(z, dict) else z.id
        z_name = z.get("name", z_id) if isinstance(z, dict) else z.name
        pts = to_pixels(poly_norm, w, h)
        if len(pts) >= 3:
            arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(canvas, [arr], isClosed=True, color=(0, 220, 255), thickness=2)
            label = f"{z_id}" if z_name == z_id else f"{z_id}"
            lx, ly = pts[0][0] + 4, max(18, pts[0][1] + 18)
            cv2.putText(canvas, label, (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2, cv2.LINE_AA)

    # 2. Optional lines (Day 3 compatible)
    for ln in overlay.get("lines") or []:
        pts_norm = ln["points"] if isinstance(ln, dict) else ln.points
        l_id = ln.get("id", "") if isinstance(ln, dict) else ln.id
        pts = to_pixels(pts_norm, w, h)
        if len(pts) >= 2:
            cv2.line(canvas, pts[0], pts[1], (255, 180, 0), 2)
            cv2.putText(canvas, l_id, (pts[0][0] + 4, max(18, pts[0][1] - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 180, 0), 2, cv2.LINE_AA)

    target = overlay.get("target")
    target_tid = None
    if isinstance(target, dict):
        target_tid = target.get("track_id")
    elif target is not None:
        target_tid = getattr(target, "track_id", None)

    # 3. Other confirmed tracks (thin 1px box)
    for tr in overlay.get("tracks") or []:
        tid = tr.get("track_id") if isinstance(tr, dict) else tr.track_id
        if target_tid is not None and tid == target_tid:
            continue
        box = tr["bbox"] if isinstance(tr, dict) else tr.bbox
        x1, y1, x2, y2 = [int(v) for v in box]
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (180, 180, 180), 1)
        if tid is not None:
            cv2.putText(canvas, f"#{tid}", (x1, max(14, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (180, 180, 180), 1, cv2.LINE_AA)

    # 4. Target event track (thick 3px box + label)
    if target is not None:
        box = target["bbox"] if isinstance(target, dict) else target.bbox
        cls = target["class_name"] if isinstance(target, dict) else target.class_name
        conf = float(target["confidence"] if isinstance(target, dict) else target.best_confidence)
        tid = target.get("track_id") if isinstance(target, dict) else getattr(target, "track_id", None)
        x1, y1, x2, y2 = [int(v) for v in box]
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (0, 255, 0), 3)
        tag = f"#{tid} {cls} {conf:.2f}" if tid is not None else f"{cls} {conf:.2f}"
        cv2.putText(canvas, tag, (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 0), 2, cv2.LINE_AA)

    return canvas
