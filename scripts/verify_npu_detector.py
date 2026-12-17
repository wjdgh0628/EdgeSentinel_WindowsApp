import json
import sys
from pathlib import Path
import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai_engine import NpuDetector


def main() -> None:
    img_path = "/home/orangepi/edgesentinel_setup_info/camera_test.jpg"
    frame = cv2.imread(img_path)
    assert frame is not None, f"Failed to read {img_path}"

    detector = NpuDetector(conf_threshold=0.25)
    # Warmup + measured run
    _ = detector.detect(frame)
    detections = detector.detect(frame)
    backend_info = detector.get_backend_info()

    assert backend_info["using_dx_m1_npu"], f"NPU usage not verified: {backend_info}"
    for d in detections:
        assert set(d.keys()) == {"class_name", "confidence", "bbox"}
        assert isinstance(d["bbox"], list) and len(d["bbox"]) == 4

    report = {
        "image": img_path,
        "backend_info": backend_info,
        "detection_count": len(detections),
        "detections": detections,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
