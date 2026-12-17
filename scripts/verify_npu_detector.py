import argparse
import json
import sys
from pathlib import Path

import cv2
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_engine.camera import CameraManager
from ai_engine.npu_adapter import NpuDetector


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify EdgeSentinel NpuDetector on an image or live USB camera frame."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config" / "config.yaml",
        help="Path to config.yaml (default: config/config.yaml)",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="Path to input test image")
    source.add_argument("--camera", action="store_true", help="Capture a live frame from USB camera")
    parser.add_argument("--conf", type=float, default=None, help="Override confidence threshold")
    parser.add_argument("--runs", type=int, default=1, help="Number of measured inference runs after warmup")
    parser.add_argument("--allow-cpu", action="store_true", help="Do not fail if DX-M1 NPU is not verified")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.config.exists():
        print(f"ERROR: Config file not found: {args.config}", file=sys.stderr)
        return 1

    with args.config.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    det_cfg = cfg.get("detector", {})
    cam_cfg = cfg.get("camera", {})
    model_path = det_cfg.get("model_path")
    if not model_path:
        print(f"ERROR: detector.model_path is not set in {args.config}", file=sys.stderr)
        return 1

    conf = args.conf if args.conf is not None else float(det_cfg.get("confidence", 0.25))
    image_size = int(det_cfg.get("image_size", 640))
    require_npu = bool(det_cfg.get("require_npu", True)) and (not args.allow_cpu)

    camera_stats = None
    if args.camera:
        with CameraManager(
            device_index=cam_cfg.get("device_index", 0),
            width=cam_cfg.get("width", 1280),
            height=cam_cfg.get("height", 720),
            fourcc=cam_cfg.get("fourcc", "MJPG"),
            fps=cam_cfg.get("fps", 30),
        ) as cam:
            ok, frame = cam.read_frame()
            camera_stats = cam.get_stats()
            if not ok or frame is None:
                print("ERROR: Failed to capture frame from USB camera", file=sys.stderr)
                return 1
        source_desc = f"camera:/dev/video{cam_cfg.get('device_index', 0)}"
    else:
        if not args.image.exists():
            print(f"ERROR: Test image not found: {args.image}", file=sys.stderr)
            return 1
        frame = cv2.imread(str(args.image))
        if frame is None:
            print(f"ERROR: OpenCV failed to decode image: {args.image}", file=sys.stderr)
            return 1
        source_desc = str(args.image)

    detector = NpuDetector(
        model_path=model_path,
        conf_threshold=conf,
        image_size=image_size,
        target_classes=det_cfg.get("target_classes"),
    )
    try:
        # Warmup
        _ = detector.detect(frame)

        latencies = []
        detections = []
        for _ in range(max(1, args.runs)):
            detections = detector.detect(frame)
            latencies.append(detector.last_inference_ms)

        backend_info = detector.get_backend_info()
    finally:
        detector.close()

    for d in detections:
        assert set(d.keys()) == {"class_name", "confidence", "bbox"}
        assert isinstance(d["bbox"], list) and len(d["bbox"]) == 4

    report = {
        "source": source_desc,
        "frame_shape": list(frame.shape),
        "model_path": model_path,
        "confidence": conf,
        "image_size": image_size,
        "runs": len(latencies),
        "latency_ms": {
            "avg": round(sum(latencies) / len(latencies), 2),
            "min": round(min(latencies), 2),
            "max": round(max(latencies), 2),
        },
        "backend_info": backend_info,
        "camera_stats": camera_stats,
        "detection_count": len(detections),
        "detections": detections,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))

    if require_npu and not backend_info.get("using_dx_m1_npu"):
        print("ERROR: require_npu=true but DX-M1 NPU execution was NOT verified.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
