import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

from database.models import Event
from .event_filter import EventFilter

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))

VEHICLE_CLASSES = frozenset({"bicycle", "car", "motorcycle", "bus", "truck"})


def event_type_for(class_name: str) -> str:
    if class_name == "person":
        return "person_detected"
    if class_name in VEHICLE_CLASSES:
        return "vehicle_detected"
    return "object_detected"


def event_type_for_classes(classes: Iterable[str]) -> str:
    cls_set = set(classes)
    if not cls_set:
        return "no_detection"
    if "person" in cls_set:
        return "person_detected"
    if cls_set & VEHICLE_CLASSES:
        return "vehicle_detected"
    return "object_detected"


class EventManager:
    def __init__(
        self,
        camera_id: str,
        event_filter: EventFilter,
        min_confidence: float = 0.5,
        classes: Optional[Iterable[str]] = None,
        class_thresholds: Optional[Dict[str, float]] = None,
    ) -> None:
        self.camera_id = camera_id
        self.event_filter = event_filter
        self.min_confidence = float(min_confidence)
        self.classes = set(classes) if classes else None
        self.class_thresholds = (
            {str(k): float(v) for k, v in class_thresholds.items()} if class_thresholds else {}
        )
        self.created_count = 0
        self.suppressed_count = 0

    def threshold_for(self, class_name: str) -> float:
        return self.class_thresholds.get(class_name, self.min_confidence)

    def process(self, detections: List[dict], inference_ms: float) -> List[Event]:
        in_class = [
            d for d in detections if self.classes is None or d["class_name"] in self.classes
        ]
        eligible_count = sum(
            1 for d in in_class if d["confidence"] >= self.threshold_for(d["class_name"])
        )
        fresh = self.event_filter.filter(
            in_class,
            min_confidence=self.min_confidence,
            class_thresholds=self.class_thresholds,
        )
        self.suppressed_count += eligible_count - len(fresh)
        logger.debug(
            "detections=%d in_class=%d eligible=%d new=%d",
            len(detections),
            len(in_class),
            eligible_count,
            len(fresh),
        )

        now = datetime.now(KST).isoformat(timespec="milliseconds")
        events = []
        for d in fresh:
            event = Event(
                event_id=str(uuid.uuid4()),
                event_type=event_type_for(d["class_name"]),
                class_name=d["class_name"],
                confidence=d["confidence"],
                bbox=list(d["bbox"]),
                camera_id=self.camera_id,
                captured_at=now,
                inference_ms=round(float(inference_ms), 2),
            )
            logger.info("Event created %s (%s %.2f)", event.event_id, event.class_name, event.confidence)
            events.append(event)
        self.created_count += len(events)
        return events
