import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))


def decode_fourcc(fourcc_val: float) -> str:
    """Decode OpenCV numeric FOURCC value into a 4-character string."""
    val = int(fourcc_val)
    if val <= 0:
        return "UNKNOWN"
    chars = [chr((val >> (8 * i)) & 0xFF) for i in range(4)]
    text = "".join(c if 32 <= ord(c) < 127 else "?" for c in chars)
    return text.strip() or "UNKNOWN"


# camera.api values. V4L2 is Linux only; DSHOW and MSMF are Windows only.
CAMERA_APIS = {
    "v4l2": cv2.CAP_V4L2,
    "dshow": cv2.CAP_DSHOW,
    "msmf": cv2.CAP_MSMF,
}


class CameraManager:
    """Manages webcam lifecycle, config verification, capture, and reconnection."""

    def __init__(
        self,
        device_index: int = 0,
        width: int = 1280,
        height: int = 720,
        fourcc: str = "MJPG",
        fps: int = 30,
        reconnect_interval_sec: float = 3.0,
        max_consecutive_failures: int = 10,
        api: str = "v4l2",
        flip_horizontal: bool = False,
    ) -> None:
        self.device_index = int(device_index)
        self.api = str(api).lower()
        if self.api not in CAMERA_APIS:
            raise ValueError(f"Unknown camera.api {api!r} (allowed: {', '.join(CAMERA_APIS)})")
        self.device_name = f"/dev/video{self.device_index}" if self.api == "v4l2" else f"camera {self.device_index}"
        self.width = int(width)
        self.height = int(height)
        self.fourcc = str(fourcc)
        self.fps = int(fps)
        self.flip_horizontal = bool(flip_horizontal)
        self.reconnect_interval_sec = float(reconnect_interval_sec)
        self.max_consecutive_failures = int(max_consecutive_failures)

        self._cap: Optional[cv2.VideoCapture] = None
        self._consecutive_failures = 0
        self.frame_read_failures = 0
        self.reconnect_count = 0
        self.last_frame_timestamp: Optional[str] = None
        self.actual_config: Dict[str, Any] = {}

    def open(self) -> bool:
        self.release()
        cap = cv2.VideoCapture(self.device_index, CAMERA_APIS[self.api])
        if not cap.isOpened():
            logger.error("Failed to open camera device %s", self.device_name)
            cap.release()
            return False

        if self.fourcc and len(self.fourcc) == 4:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*self.fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_FPS, self.fps)

        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        actual_fps = round(float(cap.get(cv2.CAP_PROP_FPS)), 2)
        actual_fourcc = decode_fourcc(cap.get(cv2.CAP_PROP_FOURCC))

        self.actual_config = {
            "width": actual_w,
            "height": actual_h,
            "fps": actual_fps,
            "fourcc": actual_fourcc,
        }

        logger.info(
            "Camera %s opened (requested=%dx%d @ %d fps %s | actual=%dx%d @ %.2f fps %s)",
            self.device_name,
            self.width,
            self.height,
            self.fps,
            self.fourcc,
            actual_w,
            actual_h,
            actual_fps,
            actual_fourcc,
        )

        mismatches = []
        if actual_w != self.width or actual_h != self.height:
            mismatches.append(f"resolution requested={self.width}x{self.height} actual={actual_w}x{actual_h}")
        if self.fps > 0 and actual_fps > 0 and abs(actual_fps - self.fps) > 1.0:
            mismatches.append(f"fps requested={self.fps} actual={actual_fps}")
        if self.fourcc and actual_fourcc != "UNKNOWN" and actual_fourcc != self.fourcc:
            mismatches.append(f"fourcc requested={self.fourcc} actual={actual_fourcc}")
        if mismatches:
            logger.warning("Camera setting mismatch on %s: %s", self.device_name, "; ".join(mismatches))

        self._cap = cap
        self._consecutive_failures = 0
        return True

    def is_opened(self) -> bool:
        return self._cap is not None and self._cap.isOpened()

    def read_frame(self) -> Tuple[bool, Optional[np.ndarray]]:
        if not self.is_opened():
            if not self.open():
                self.frame_read_failures += 1
                time.sleep(self.reconnect_interval_sec)
                return False, None

        ret, frame = self._cap.read()
        if ret and frame is not None and frame.size > 0:
            self._consecutive_failures = 0
            self.last_frame_timestamp = datetime.now(KST).isoformat(timespec="seconds")
            return True, (cv2.flip(frame, 1) if self.flip_horizontal else frame)

        self._consecutive_failures += 1
        self.frame_read_failures += 1
        logger.warning(
            "Frame capture failed (%d/%d, total_failures=%d)",
            self._consecutive_failures,
            self.max_consecutive_failures,
            self.frame_read_failures,
        )
        if self._consecutive_failures >= self.max_consecutive_failures:
            self.reconnect_count += 1
            logger.warning(
                "Reconnecting camera (attempt #%d) after %d consecutive failures...",
                self.reconnect_count,
                self._consecutive_failures,
            )
            self.release()
            time.sleep(self.reconnect_interval_sec)
            self.open()
        return False, None

    def get_stats(self) -> Dict[str, Any]:
        return {
            "device_index": self.device_index,
            "requested": {
                "width": self.width,
                "height": self.height,
                "fps": self.fps,
                "fourcc": self.fourcc,
            },
            "actual": dict(self.actual_config),
            "frame_read_failures": self.frame_read_failures,
            "reconnect_count": self.reconnect_count,
            "last_frame_timestamp": self.last_frame_timestamp,
        }

    def release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
                logger.info("Camera %s released", self.device_name)
            except Exception as exc:
                logger.warning("Error releasing camera: %s", exc)
            finally:
                self._cap = None

    def __enter__(self) -> "CameraManager":
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.release()
