import logging
import time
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
        replay: bool = False,
    ) -> None:
        self.camera_id = camera_id
        self.event_filter = event_filter
        self.min_confidence = float(min_confidence)
        self.classes = set(classes) if classes else None
        self.class_thresholds = (
            {str(k): float(v) for k, v in class_thresholds.items()} if class_thresholds else {}
        )
        self.replay = bool(replay)
        self.created_count = 0
        self.suppressed_count = 0

    def _with_replay(self, details: Optional[Dict[str, object]]) -> Optional[Dict[str, object]]:
        if not self.replay:
            return details
        out = dict(details) if isinstance(details, dict) else {}
        out["replay"] = True
        return out

    def threshold_for(self, class_name: str) -> float:
        return self.class_thresholds.get(class_name, self.min_confidence)

    def process(
        self,
        detections: List[dict],
        inference_ms: float,
        now_dt: Optional[datetime] = None,
    ) -> List[Event]:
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

        ref_dt = now_dt if now_dt is not None else datetime.now(KST)
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=KST)
        now = ref_dt.astimezone(KST).isoformat(timespec="milliseconds")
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
                details=self._with_replay(None),
            )
            logger.info("Event created %s (%s %.2f)", event.event_id, event.class_name, event.confidence)
            events.append(event)
        self.created_count += len(events)
        return events

    def process_tracks(
        self,
        tracks: Iterable[object],
        inference_ms: float,
        now_mono: Optional[float] = None,
        now_dt: Optional[datetime] = None,
    ) -> List[Event]:
        ref_mono = float(time.monotonic() if now_mono is None else now_mono)
        ref_dt = now_dt if now_dt is not None else datetime.now(KST)
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=KST)
        ref_kst = ref_dt.astimezone(KST)
        captured_at = ref_kst.isoformat(timespec="milliseconds")

        events: List[Event] = []
        for tr in tracks:
            cls_name = tr.class_name
            if self.classes is not None and cls_name not in self.classes:
                continue
            if not tr.confirmed:
                continue
            if tr.meta.get("detected_event_id"):
                self.suppressed_count += 1
                continue
            if tr.best_confidence < self.threshold_for(cls_name):
                continue

            age_sec = max(0.0, ref_mono - float(tr.first_seen))
            first_seen_at = (ref_kst - timedelta(seconds=age_sec)).isoformat(timespec="milliseconds")
            event = Event(
                event_id=str(uuid.uuid4()),
                event_type=event_type_for(cls_name),
                class_name=cls_name,
                confidence=float(tr.best_confidence),
                bbox=list(tr.bbox),
                camera_id=self.camera_id,
                captured_at=captured_at,
                inference_ms=round(float(inference_ms), 2),
                details=self._with_replay({
                    "track_id": int(tr.track_id),
                    "first_seen_at": first_seen_at,
                }),
            )
            tr.meta["detected_event_id"] = event.event_id
            logger.info(
                "Event created %s (%s %.2f track_id=%d)",
                event.event_id,
                event.class_name,
                event.confidence,
                tr.track_id,
            )
            events.append(event)

        self.created_count += len(events)
        return events

    def zone_events_to_events(
        self,
        zone_events: Iterable[object],
        inference_ms: float,
        now_dt: Optional[datetime] = None,
    ) -> List[Event]:
        ref_dt = now_dt if now_dt is not None else datetime.now(KST)
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=KST)
        captured_at = ref_dt.astimezone(KST).isoformat(timespec="milliseconds")

        events: List[Event] = []
        for ze in zone_events:
            tr = ze.track
            z = ze.zone
            ev_type = f"zone_{ze.kind}"
            event = Event(
                event_id=str(uuid.uuid4()),
                event_type=ev_type,
                class_name=tr.class_name,
                confidence=float(tr.best_confidence),
                bbox=list(tr.bbox),
                camera_id=self.camera_id,
                captured_at=captured_at,
                inference_ms=round(float(inference_ms), 2),
                details=self._with_replay({
                    "zone_id": z.id,
                    "zone_name": z.name,
                    "track_id": int(tr.track_id),
                    "dwell_sec": round(float(ze.dwell_sec), 1),
                }),
            )
            logger.info(
                "Event created %s (%s zone=%s %s %.2f track_id=%d dwell=%.1fs)",
                event.event_id,
                ev_type,
                z.id,
                tr.class_name,
                tr.best_confidence,
                tr.track_id,
                float(ze.dwell_sec),
            )
            events.append(event)

        self.created_count += len(events)
        return events

    def line_events_to_events(
        self,
        line_events: Iterable[object],
        inference_ms: float,
        now_dt: Optional[datetime] = None,
    ) -> List[Event]:
        ref_dt = now_dt if now_dt is not None else datetime.now(KST)
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=KST)
        captured_at = ref_dt.astimezone(KST).isoformat(timespec="milliseconds")

        events: List[Event] = []
        for le in line_events:
            tr = le.track
            ln = le.line
            event = Event(
                event_id=str(uuid.uuid4()),
                event_type="line_cross",
                class_name=tr.class_name,
                confidence=float(tr.best_confidence),
                bbox=list(tr.bbox),
                camera_id=self.camera_id,
                captured_at=captured_at,
                inference_ms=round(float(inference_ms), 2),
                details=self._with_replay({
                    "line_id": ln.id,
                    "line_name": ln.name,
                    "direction": le.direction,
                    "track_id": int(tr.track_id),
                }),
            )
            logger.info(
                "Event created %s (line_cross line=%s dir=%s %s %.2f track_id=%d)",
                event.event_id,
                ln.id,
                le.direction,
                tr.class_name,
                tr.best_confidence,
                tr.track_id,
            )
            events.append(event)

        self.created_count += len(events)
        return events
