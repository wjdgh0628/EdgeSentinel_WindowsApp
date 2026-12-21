"""Lightweight pure-Python IoU + center-distance multi-object tracker (stdlib-only)."""

from collections import deque
from dataclasses import dataclass, field
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

from .geometry import bbox_bottom_center, bbox_center, bbox_diagonal, bbox_iou, point_distance


@dataclass
class Track:
    track_id: int
    class_name: str
    bbox: List[int]
    confidence: float
    best_confidence: float
    first_seen: float
    last_seen: float
    hits: int = 1
    streak: int = 1
    confirmed: bool = False
    history: Deque[Tuple[float, float, float]] = field(default_factory=lambda: deque(maxlen=30))
    meta: Dict[str, Any] = field(default_factory=dict)


def _extract_det(det: Any) -> Tuple[str, float, List[int]]:
    if isinstance(det, dict):
        return str(det["class_name"]), float(det["confidence"]), [int(v) for v in det["bbox"]]
    return str(det.class_name), float(det.confidence), [int(v) for v in det.bbox]


class IouTracker:
    """Greedy IoU tracker with center-distance fallback, time-based expiry, and cumulative hit confirmation while alive."""

    def __init__(
        self,
        iou_threshold: float = 0.3,
        max_center_dist_ratio: float = 0.5,
        min_hits: int = 3,
        max_missed_sec: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.iou_threshold = float(iou_threshold)
        self.max_center_dist_ratio = float(max_center_dist_ratio)
        self.min_hits = max(1, int(min_hits))
        self.max_missed_sec = float(max_missed_sec)
        self._clock = clock

        self._next_id = 1
        self._tracks: Dict[int, Track] = {}
        self._last_removed: List[Track] = []
        self.tracks_created = 0

    def update(self, detections: Sequence[Any], now: Optional[float] = None) -> List[Track]:
        t = float(self._clock() if now is None else now)
        parsed = [_extract_det(d) for d in detections]

        unmatched_track_ids = set(self._tracks.keys())
        unmatched_det_idxs = set(range(len(parsed)))
        matched_pairs: List[Tuple[int, int]] = []

        # 1. Greedy IoU matching within the same class (highest IoU first)
        iou_candidates: List[Tuple[float, int, int]] = []
        for tid in unmatched_track_ids:
            tr = self._tracks[tid]
            for di in unmatched_det_idxs:
                cls_name, _, det_box = parsed[di]
                if cls_name != tr.class_name:
                    continue
                score = bbox_iou(tr.bbox, det_box)
                if score >= self.iou_threshold:
                    iou_candidates.append((score, tid, di))
        iou_candidates.sort(key=lambda item: item[0], reverse=True)
        for _, tid, di in iou_candidates:
            if tid in unmatched_track_ids and di in unmatched_det_idxs:
                matched_pairs.append((tid, di))
                unmatched_track_ids.remove(tid)
                unmatched_det_idxs.remove(di)

        # 2. Center-distance fallback matching within the same class (closest first)
        if unmatched_track_ids and unmatched_det_idxs and self.max_center_dist_ratio > 0.0:
            dist_candidates: List[Tuple[float, int, int]] = []
            for tid in unmatched_track_ids:
                tr = self._tracks[tid]
                tr_center = bbox_center(tr.bbox)
                max_dist = self.max_center_dist_ratio * bbox_diagonal(tr.bbox)
                if max_dist <= 0.0:
                    continue
                for di in unmatched_det_idxs:
                    cls_name, _, det_box = parsed[di]
                    if cls_name != tr.class_name:
                        continue
                    dist = point_distance(tr_center, bbox_center(det_box))
                    if dist <= max_dist:
                        dist_candidates.append((dist, tid, di))
            dist_candidates.sort(key=lambda item: item[0])
            for _, tid, di in dist_candidates:
                if tid in unmatched_track_ids and di in unmatched_det_idxs:
                    matched_pairs.append((tid, di))
                    unmatched_track_ids.remove(tid)
                    unmatched_det_idxs.remove(di)

        # 3. Update matched tracks
        matched_confirmed: List[Track] = []
        for tid, di in matched_pairs:
            tr = self._tracks[tid]
            _, conf, det_box = parsed[di]
            tr.bbox = det_box
            tr.confidence = conf
            if conf > tr.best_confidence:
                tr.best_confidence = conf
            tr.last_seen = t
            tr.hits += 1
            tr.streak += 1
            if tr.hits >= self.min_hits:
                tr.confirmed = True
            bx, by = bbox_bottom_center(det_box)
            tr.history.append((t, bx, by))
            if tr.confirmed:
                matched_confirmed.append(tr)

        # 4. Create new tracks for unmatched detections
        for di in sorted(unmatched_det_idxs):
            cls_name, conf, det_box = parsed[di]
            tid = self._next_id
            self._next_id += 1
            self.tracks_created += 1
            tr = Track(
                track_id=tid,
                class_name=cls_name,
                bbox=det_box,
                confidence=conf,
                best_confidence=conf,
                first_seen=t,
                last_seen=t,
                hits=1,
                streak=1,
                confirmed=(self.min_hits <= 1),
            )
            bx, by = bbox_bottom_center(det_box)
            tr.history.append((t, bx, by))
            self._tracks[tid] = tr
            if tr.confirmed:
                matched_confirmed.append(tr)

        # 5. Age unmatched existing tracks and remove expired ones (time-based)
        removed_confirmed: List[Track] = []
        for tid in list(unmatched_track_ids):
            tr = self._tracks[tid]
            tr.streak = 0
            if (t - tr.last_seen) > self.max_missed_sec:
                del self._tracks[tid]
                if tr.confirmed:
                    removed_confirmed.append(tr)
        self._last_removed = removed_confirmed

        matched_confirmed.sort(key=lambda tr: tr.track_id)
        return matched_confirmed

    def removed(self) -> List[Track]:
        return list(self._last_removed)

    def active_tracks(self) -> List[Track]:
        return sorted((tr for tr in self._tracks.values() if tr.confirmed), key=lambda tr: tr.track_id)
