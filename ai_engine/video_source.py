"""Video file frame source with the same interface as CameraManager for offline replay testing."""

import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np


class VideoFileSource:
    """Reads frames from a recorded video file via OpenCV VideoCapture."""

    def __init__(
        self,
        path: Path,
        fallback_fps: float = 15.0,
        realtime: bool = False,
    ) -> None:
        self.path = Path(path)
        self.fallback_fps = max(1.0, float(fallback_fps))
        self.realtime = bool(realtime)
        self._cap: Optional[cv2.VideoCapture] = None
        self.fps: float = self.fallback_fps
        self.width: int = 0
        self.height: int = 0
        self.frame_index: int = 0
        self._start_mono: Optional[float] = None

    def open(self) -> bool:
        if not self.path.is_file():
            return False
        cap = cv2.VideoCapture(str(self.path))
        if not cap.isOpened():
            cap.release()
            return False
        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        self.fps = raw_fps if 1.0 <= raw_fps <= 240.0 else self.fallback_fps
        self.width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        self.height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        self._cap = cap
        self.frame_index = 0
        self._start_mono = time.monotonic()
        return True

    def read_frame(self) -> Tuple[bool, Optional[np.ndarray]]:
        if self._cap is None:
            return False, None
        if self.realtime and self._start_mono is not None and self.frame_index > 0:
            wait = (self._start_mono + (self.frame_index / self.fps)) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        ok, frame = self._cap.read()
        if not ok or frame is None:
            return False, None
        self.frame_index += 1
        return True, frame

    def video_time_sec(self) -> float:
        return (self.frame_index - 1) / self.fps if self.frame_index > 0 else 0.0

    def release(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None

    def get_stats(self) -> Dict[str, Any]:
        return {
            "source": str(self.path),
            "fps": round(self.fps, 2),
            "width": self.width,
            "height": self.height,
            "frames_read": self.frame_index,
        }
