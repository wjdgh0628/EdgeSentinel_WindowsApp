"""OpenCV snapshot and live preview annotation helpers (kept outside stdlib-only analytics/)."""

import logging
import math
from pathlib import Path
from typing import Any, Dict, Optional

import cv2
import numpy as np

from analytics.geometry import anchor_point, to_pixels
from system_monitor.fileutil import replace_file

logger = logging.getLogger(__name__)


def _draw_line_with_band(
    canvas: np.ndarray,
    ln: Any,
    w: int,
    h: int,
    line_hysteresis: float = 0.02,
    draw_in_arrow: bool = False,
) -> None:
    pts_norm = ln["points"] if isinstance(ln, dict) else ln.points
    l_id = ln.get("id", "") if isinstance(ln, dict) else ln.id
    inp = ln.get("in_point") if isinstance(ln, dict) else getattr(ln, "in_point", None)
    pts = to_pixels(pts_norm, w, h)
    if len(pts) < 2:
        return
    if line_hysteresis > 0.0:
        band_px = float(line_hysteresis) * math.hypot(w, h)
        dx = pts[1][0] - pts[0][0]
        dy = pts[1][1] - pts[0][1]
        slen = math.hypot(dx, dy)
        if slen > 1e-6:
            nx, ny = -dy / slen * band_px, dx / slen * band_px
            for sign in (-1.0, 1.0):
                b0 = (int(round(pts[0][0] + sign * nx)), int(round(pts[0][1] + sign * ny)))
                b1 = (int(round(pts[1][0] + sign * nx)), int(round(pts[1][1] + sign * ny)))
                cv2.line(canvas, b0, b1, (180, 140, 60), 1)
    cv2.line(canvas, pts[0], pts[1], (255, 180, 0), 2)
    cv2.putText(
        canvas,
        str(l_id),
        (pts[0][0] + 4, max(18, pts[0][1] - 6)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (255, 180, 0),
        2,
        cv2.LINE_AA,
    )
    if draw_in_arrow and inp is not None and len(inp) == 2:
        in_px = to_pixels([inp], w, h)[0]
        mid = ((pts[0][0] + pts[1][0]) // 2, (pts[0][1] + pts[1][1]) // 2)
        cv2.arrowedLine(canvas, mid, in_px, (0, 255, 128), 2, tipLength=0.25)
        cv2.putText(
            canvas,
            "IN",
            (in_px[0] + 4, max(16, in_px[1] - 4)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (0, 255, 128),
            2,
            cv2.LINE_AA,
        )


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
        pts = to_pixels(poly_norm, w, h)
        if len(pts) >= 3:
            arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(canvas, [arr], isClosed=True, color=(0, 220, 255), thickness=2)
            label = str(z_id)  # OpenCV Hershey font does not support Korean
            lx, ly = pts[0][0] + 4, max(18, pts[0][1] + 18)
            cv2.putText(canvas, label, (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2, cv2.LINE_AA)

    # 2. Optional lines
    line_hyst = float(overlay.get("line_hysteresis", 0.02))
    for ln in overlay.get("lines") or []:
        _draw_line_with_band(canvas, ln, w, h, line_hysteresis=line_hyst, draw_in_arrow=False)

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


def draw_preview_frame(
    frame: np.ndarray,
    overlay: Dict[str, Any],
    width: int = 640,
    timestamp_str: str = "",
    fps: float = 0.0,
    line_hysteresis: float = 0.02,
) -> np.ndarray:
    """Resize frame to target width (preserving aspect ratio) and draw zones, lines, tracks, anchors, and HUD."""
    orig_h, orig_w = frame.shape[:2]
    target_w = max(16, int(width))
    if orig_w > 0 and orig_w != target_w:
        scale = target_w / float(orig_w)
        target_h = max(16, int(round(orig_h * scale)))
        canvas = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_AREA)
    else:
        scale = 1.0
        canvas = frame.copy()
    h, w = canvas.shape[:2]

    # Zones
    for z in overlay.get("zones") or []:
        poly_norm = z["polygon"] if isinstance(z, dict) else z.polygon
        z_id = z.get("id", "") if isinstance(z, dict) else z.id
        pts = to_pixels(poly_norm, w, h)
        if len(pts) >= 3:
            arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(canvas, [arr], isClosed=True, color=(0, 220, 255), thickness=2)
            lx, ly = pts[0][0] + 4, max(16, pts[0][1] + 16)
            cv2.putText(canvas, str(z_id), (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 220, 255), 1, cv2.LINE_AA)

    # Lines with hysteresis band and IN arrow
    for ln in overlay.get("lines") or []:
        _draw_line_with_band(canvas, ln, w, h, line_hysteresis=line_hysteresis, draw_in_arrow=True)

    # Confirmed tracks (or filter-mode detections) + bottom-center anchor circle
    for tr in overlay.get("tracks") or []:
        box = tr["bbox"] if isinstance(tr, dict) else tr.bbox
        cls = tr["class_name"] if isinstance(tr, dict) else tr.class_name
        conf = float(tr["confidence"] if isinstance(tr, dict) else tr.confidence)
        tid = tr.get("track_id") if isinstance(tr, dict) else getattr(tr, "track_id", None)
        x1, y1, x2, y2 = [int(round(v * scale)) for v in box]
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (0, 255, 0), 2)
        tag = f"#{tid} {cls} {conf:.2f}" if tid is not None else f"{cls} {conf:.2f}"
        cv2.putText(canvas, tag, (x1, max(16, y1 - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1, cv2.LINE_AA)
        ax, ay = anchor_point((x1, y1, x2, y2))
        cv2.circle(canvas, (int(round(ax)), int(round(ay))), 4, (0, 0, 255), -1)

    # Top-left HUD
    hud = f"{timestamp_str} | {fps:.1f} fps".strip(" |")
    if hud:
        cv2.rectangle(canvas, (4, 4), (min(w - 4, 4 + len(hud) * 8 + 10), 24), (0, 0, 0), -1)
        cv2.putText(canvas, hud, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)

    return canvas


def write_preview_atomic(path: Path, img: np.ndarray, jpeg_quality: int = 70) -> bool:
    """Atomically write preview JPEG; logs warning and returns False on failure."""
    target = Path(path)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)])
        if not ok:
            raise OSError("JPEG encode failed")
        tmp.write_bytes(buf.tobytes())
        replace_file(tmp, target)
        return True
    except (OSError, cv2.error) as exc:
        logger.warning("Failed to write preview image %s: %s", target, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False
