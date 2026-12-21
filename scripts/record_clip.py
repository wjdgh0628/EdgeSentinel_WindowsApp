#!/usr/bin/env python3
"""Record a short test video clip from the configured USB camera (max 120 seconds)."""

import argparse
import sys
import time
from pathlib import Path
from typing import Optional, Sequence

import cv2
import yaml

ROOT = Path(__file__).resolve().parents[1]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Record a short test clip for EdgeSentinel replay.")
    parser.add_argument("--seconds", type=float, default=20.0, help="Duration in seconds (1..120)")
    parser.add_argument("--out", required=True, help="Output mp4 path (e.g. data/clips/test.mp4)")
    parser.add_argument("--config", default=str(ROOT / "config" / "config.yaml"), help="config.yaml path")
    args = parser.parse_args(argv)

    if not (1.0 <= args.seconds <= 120.0):
        print("ERROR: --seconds must be between 1 and 120.", file=sys.stderr)
        return 1

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    cam_cfg = cfg.get("camera") if isinstance(cfg.get("camera"), dict) else {}
    idx = int(cam_cfg.get("device_index", 0))
    req_w = int(cam_cfg.get("width", 1280))
    req_h = int(cam_cfg.get("height", 720))
    req_fps = float(cam_cfg.get("fps", 15.0))

    cap = cv2.VideoCapture(idx)
    if not cap.isOpened():
        print(
            f"ERROR: Cannot open /dev/video{idx}. Stop edgesentinel-ai first: "
            "'sudo systemctl stop edgesentinel-ai'",
            file=sys.stderr,
        )
        return 1

    cap.set(cv2.CAP_PROP_FRAME_WIDTH, req_w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, req_h)
    cap.set(cv2.CAP_PROP_FPS, req_fps)
    fourcc_str = str(cam_cfg.get("fourcc", "MJPG"))
    if len(fourcc_str) == 4:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc_str))

    actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or req_w)
    actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or req_h)
    actual_fps = float(cap.get(cv2.CAP_PROP_FPS) or req_fps)
    if not (1.0 <= actual_fps <= 120.0):
        actual_fps = 15.0

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), actual_fps, (actual_w, actual_h))
    frames = 0
    t0 = time.monotonic()
    try:
        while (time.monotonic() - t0) < args.seconds:
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            writer.write(frame)
            frames += 1
    finally:
        writer.release()
        cap.release()

    elapsed = max(0.001, time.monotonic() - t0)
    print(f"Recorded {frames} frames ({elapsed:.1f}s, {actual_w}x{actual_h} @ {actual_fps:.1f}fps) -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
