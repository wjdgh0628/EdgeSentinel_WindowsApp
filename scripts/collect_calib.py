import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_engine.camera import CameraManager


def main() -> None:
    out = ROOT / "data" / "calib" / "images"
    out.mkdir(parents=True, exist_ok=True)
    with CameraManager() as cam:
        saved = 0
        last = time.monotonic()
        while saved < 100:
            ok, frame = cam.read_frame()
            if ok and frame is not None and time.monotonic() - last >= 1.0:
                cv2.imwrite(str(out / f"{saved:03d}.jpg"), frame)
                saved += 1
                last = time.monotonic()
                if saved % 10 == 0:
                    print(f"Saved {saved}/100 calibration images to {out}")


if __name__ == "__main__":
    main()
