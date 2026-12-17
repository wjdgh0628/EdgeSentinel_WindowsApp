from abc import ABC, abstractmethod
from typing import Any, Dict, List, Sequence
import numpy as np


Detection = Dict[str, Any]


def make_detection(class_name: str, confidence: float, bbox: Sequence[float]) -> Detection:
    """Create a standardized detection dictionary with [x1, y1, x2, y2] bbox."""
    if len(bbox) != 4:
        raise ValueError(f"bbox must have 4 elements [x1, y1, x2, y2], got {len(bbox)}")
    x1, y1, x2, y2 = [int(round(float(v))) for v in bbox]
    return {
        "class_name": str(class_name),
        "confidence": round(float(confidence), 4),
        "bbox": [x1, y1, x2, y2],
    }


class BaseDetector(ABC):
    """Common interface for EdgeSentinel object detectors."""

    @abstractmethod
    def detect(self, frame: np.ndarray) -> List[Detection]:
        """Run object detection on a BGR frame and return standardized detections."""
        raise NotImplementedError

    @abstractmethod
    def get_backend_info(self) -> Dict[str, Any]:
        """Return runtime/hardware backend verification info."""
        raise NotImplementedError

    def close(self) -> None:
        """Release underlying model resources if needed."""
        return None
