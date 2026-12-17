import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional

from database.models import Event
from .event_filter import EventFilter

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))


class EventManager:
    def __init__(
        self,
        camera_id: str,
        event_filter: EventFilter,
        min_confidence: float = 0.5,
        classes: Optional[Iterable[str]] = None,
    ) -> None:
        self.camera_id = camera_id
        self.event_filter = event_filter
        self.min_confidence = min_confidence
        self.classes = set(classes) if classes else None
        self.created_count = 0
        self.suppressed_count = 0

    def process(self, detections: List[dict], inference_ms: float) -> List[Event]:
        eligible = [
            d
            for d in detections
            if d["confidence"] >= self.min_confidence
            and (self.classes is None or d["class_name"] in self.classes)
        ]
        fresh = self.event_filter.filter(eligible)
        self.suppressed_count += len(eligible) - len(fresh)
        logger.debug("detections=%d eligible=%d new=%d", len(detections), len(eligible), len(fresh))

        now = datetime.now(KST).isoformat(timespec="milliseconds")
        events = []
        for d in fresh:
            event = Event(
                event_id=str(uuid.uuid4()),
                event_type="person_detected" if d["class_name"] == "person" else "object_detected",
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
