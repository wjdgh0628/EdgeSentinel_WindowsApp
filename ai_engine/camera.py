import logging
import time
from typing import Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class CameraManager:
    """Manages V4L2 USB camera lifecycle, capture, and reconnection."""

    def __init__(
        self,
        device_index: int = 0,
        width: int = 1280,
        height: int = 720,
        fourcc: str = "MJPG",
        fps: int = 30,
        reconnect_interval_sec: float = 3.0,
        max_consecutive_failures: int = 10,
    ) -> None:
        self.device_index = int(device_index)
        self.width = int(width)
        self.height = int(height)
        self.fourcc = str(fourcc)
        self.fps = int(fps)
        self.reconnect_interval_sec = float(reconnect_interval_sec)
        self.max_consecutive_failures = int(max_consecutive_failures)

        self._cap: Optional[cv2.VideoCapture] = None
        self._consecutive_failures = 0

    def open(self) -> bool:
        self.release()
        cap = cv2.VideoCapture(self.device_index, cv2.CAP_V4L2)
        if not cap.isOpened():
            logger.error("Failed to open camera device /dev/video%d", self.device_index)
            cap.release()
            return False

        if self.fourcc and len(self.fourcc) == 4:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*self.fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_FPS, self.fps)

        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        actual_fps = cap.get(cv2.CAP_PROP_FPS)
        logger.info(
            "Camera /dev/video%d opened (%dx%d @ %.1f fps, fourcc=%s)",
            self.device_index,
            actual_w,
            actual_h,
            actual_fps,
            self.fourcc,
        )
        self._cap = cap
        self._consecutive_failures = 0
        return True

    def is_opened(self) -> bool:
        return self._cap is not None and self._cap.isOpened()

    def read_frame(self) -> Tuple[bool, Optional[np.ndarray]]:
        if not self.is_opened():
            if not self.open():
                time.sleep(self.reconnect_interval_sec)
                return False, None

        ret, frame = self._cap.read()
        if ret and frame is not None and frame.size > 0:
            self._consecutive_failures = 0
            return True, frame

        self._consecutive_failures += 1
        logger.warning(
            "Frame capture failed (%d/%d)",
            self._consecutive_failures,
            self.max_consecutive_failures,
        )
        if self._consecutive_failures >= self.max_consecutive_failures:
            logger.warning("Reconnecting camera after %d consecutive failures...", self._consecutive_failures)
            self.release()
            time.sleep(self.reconnect_interval_sec)
            self.open()
        return False, None

    def release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
                logger.info("Camera /dev/video%d released", self.device_index)
            except Exception as exc:
                logger.warning("Error releasing camera: %s", exc)
            finally:
                self._cap = None

    def __enter__(self) -> "CameraManager":
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.release()
