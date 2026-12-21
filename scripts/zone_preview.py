#!/usr/bin/env python3
"""Render configured ROI zones (and lines) + 0.1 normalized grid onto an image or camera frame."""

import argparse
import math
import sys
from pathlib import Path
from typing import Optional, Sequence

import cv2
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analytics.geometry import to_pixels
from analytics.zones import load_zones
from system_monitor.config_check import validate_config


def draw_preview(frame: np.ndarray, cfg: dict) -> np.ndarray:
    canvas = frame.copy()
    h, w = canvas.shape[:2]

    # 0.1 normalized grid & ticks
    for step in range(1, 10):
        frac = step / 10.0
        gx = int(round(frac * w))
        gy = int(round(frac * h))
        cv2.line(canvas, (gx, 0), (gx, h), (90, 90, 90), 1)
        cv2.line(canvas, (0, gy), (w, gy), (90, 90, 90), 1)
        cv2.putText(canvas, f"{frac:.1f}", (gx + 2, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (220, 220, 220), 1, cv2.LINE_AA)
        cv2.putText(canvas, f"{frac:.1f}", (4, gy - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (220, 220, 220), 1, cv2.LINE_AA)

    an_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}
    zones = load_zones(an_cfg.get("zones"))
    for z in zones:
        pts = to_pixels(z.polygon, w, h)
        if len(pts) >= 3:
            arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(canvas, [arr], isClosed=True, color=(0, 220, 255), thickness=2)
            for px, py in pts:
                cv2.circle(canvas, (px, py), 4, (0, 220, 255), -1)
            lx, ly = pts[0][0] + 6, max(24, pts[0][1] + 22)
            cv2.putText(canvas, f"zone:{z.id}", (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 220, 255), 2, cv2.LINE_AA)

    line_hyst = float(an_cfg.get("line_hysteresis", 0.02))
    band_px = line_hyst * math.hypot(w, h)
    for ln in an_cfg.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        pts = to_pixels(ln.get("points") or [], w, h)
        if len(pts) >= 2:
            if band_px > 0.0:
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
            cv2.putText(canvas, f"line:{ln.get('id', '')}", (pts[0][0] + 6, max(24, pts[0][1] - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 180, 0), 2, cv2.LINE_AA)
            inp = ln.get("in_point")
            if isinstance(inp, (list, tuple)) and len(inp) == 2:
                in_px = to_pixels([inp], w, h)[0]
                mid = ((pts[0][0] + pts[1][0]) // 2, (pts[0][1] + pts[1][1]) // 2)
                cv2.arrowedLine(canvas, mid, in_px, (0, 255, 128), 2, tipLength=0.25)
                cv2.putText(canvas, "IN", (in_px[0] + 4, max(18, in_px[1] - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 128), 2, cv2.LINE_AA)

    return canvas


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Preview configured ROI zones and lines.")
    parser.add_argument("--image", default=None, help="Input image path (e.g. a saved snapshot)")
    parser.add_argument("--camera", action="store_true", help="Capture 1 frame from configured camera")
    parser.add_argument("--config", default=str(ROOT / "config" / "config.yaml"), help="config.yaml path")
    parser.add_argument("--out", default=str(ROOT / "data" / "zone_preview.jpg"), help="Output JPEG path")
    args = parser.parse_args(argv)

    if not args.image and not args.camera:
        print("Usage: python3 scripts/zone_preview.py --image <path/to/snapshot.jpg> [--out data/zone_preview.jpg]", file=sys.stderr)
        print("  (or use --camera after stopping edgesentinel-ai)", file=sys.stderr)
        return 1

    cfg_path = Path(args.config)
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        print(f"ERROR: Failed to read config {cfg_path}: {exc}", file=sys.stderr)
        return 2

    errors = validate_config(cfg)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 2

    frame = None
    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            print(f"ERROR: Cannot read image: {args.image}", file=sys.stderr)
            return 1
    else:
        cam_cfg = cfg.get("camera") if isinstance(cfg.get("camera"), dict) else {}
        idx = int(cam_cfg.get("device_index", 0))
        cap = cv2.VideoCapture(idx)
        try:
            if not cap.isOpened():
                print(
                    f"ERROR: Cannot open /dev/video{idx}. Stop edgesentinel-ai first "
                    "('sudo systemctl stop edgesentinel-ai') or use --image <snapshot.jpg>.",
                    file=sys.stderr,
                )
                return 1
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(cam_cfg.get("width", 1280)))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(cam_cfg.get("height", 720)))
            ok, frame = cap.read()
            if not ok or frame is None:
                print(
                    f"ERROR: Failed to capture frame from /dev/video{idx}. "
                    "Stop edgesentinel-ai or use --image <snapshot.jpg>.",
                    file=sys.stderr,
                )
                return 1
        finally:
            cap.release()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = draw_preview(frame, cfg)
    if not cv2.imwrite(str(out_path), rendered):
        print(f"ERROR: Failed to write output image: {out_path}", file=sys.stderr)
        return 1

    print(f"Saved zone preview: {out_path} ({rendered.shape[1]}x{rendered.shape[0]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
