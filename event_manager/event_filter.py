import time
from typing import Callable, Dict, List, Optional, Sequence


def iou(a: Sequence[int], b: Sequence[int]) -> float:
    inter_w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    inter_h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = inter_w * inter_h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class EventFilter:
    """Suppress repeated detections of the same class at a similar bbox within cooldown_sec."""

    def __init__(
        self,
        cooldown_sec: float = 10.0,
        iou_threshold: float = 0.3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cooldown_sec = cooldown_sec
        self.iou_threshold = iou_threshold
        self._clock = clock
        self._active: List[dict] = []  # {class_name, bbox, last_seen, emitted}

    def filter(
        self,
        detections: List[dict],
        min_confidence: float = 0.0,
        class_thresholds: Optional[Dict[str, float]] = None,
    ) -> List[dict]:
        now = self._clock()
        self._active = [a for a in self._active if now - a["last_seen"] < self.cooldown_sec]
        ordered = sorted(detections, key=lambda d: d["confidence"], reverse=True)
        unmatched = list(self._active)
        new = []
        for det in ordered:
            threshold = (
                float(class_thresholds[det["class_name"]])
                if class_thresholds and det["class_name"] in class_thresholds
                else float(min_confidence)
            )
            qualifies = det["confidence"] >= threshold
            best = max(
                (a for a in unmatched if a["class_name"] == det["class_name"]),
                key=lambda a: iou(a["bbox"], det["bbox"]),
                default=None,
            )
            if best is not None and iou(best["bbox"], det["bbox"]) >= self.iou_threshold:
                unmatched.remove(best)
                best.update(bbox=det["bbox"], last_seen=now)
                if qualifies and not best["emitted"]:
                    best["emitted"] = True
                    new.append(det)
            else:
                self._active.append(
                    {
                        "class_name": det["class_name"],
                        "bbox": det["bbox"],
                        "last_seen": now,
                        "emitted": qualifies,
                    }
                )
                if qualifies:
                    new.append(det)
        return new
