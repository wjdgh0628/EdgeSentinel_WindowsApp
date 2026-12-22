"""Shared per-frame analytics, event, persistence, and preview pipeline.

Both live execution (``ai_engine/main.py``) and offline video replay
(``ai_engine/replay.py``) delegate per-frame processing to ``FramePipeline``
so behavior stays identical across live, replay, and integration tests.
"""

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from ai_engine.overlay import draw_preview_frame
from analytics.lines import LineCounter, load_lines
from analytics.status import build_analytics_status
from analytics.tracker import IouTracker, Track
from analytics.zones import ZoneMonitor, load_zones
from database.models import Event
from event_manager.event_filter import EventFilter
from event_manager.event_manager import EventManager

KST = timezone(timedelta(hours=9))


class FramePipeline:
    """Unified per-frame tracking, zone/line analytics, event persistence, and preview renderer.

    Args:
        cfg: Parsed ``config.yaml`` dictionary.
        camera_id: Camera identifier written to generated ``Event`` rows (e.g. ``"cam-01"`` or ``"replay"``).
        repo: Repository implementing ``save(event) -> bool``.
        snapshots: Snapshot manager implementing ``save(frame, event_id, captured_at, overlay=...) -> Optional[str]``.
        publisher: Optional MQTT event publisher implementing ``send(event)``. ``None`` disables publishing.
        clock: Monotonic clock callable passed to ``EventFilter`` (defaults to ``time.monotonic``;
            replay mode passes a video-time clock so ``filter`` mode cooldowns follow video time).
        spool: Optional fallback spool implementing ``add(event)`` when ``repo.save(event)`` returns ``False``.
        replay: When ``True``, tags every created event with ``details["replay"] = True``.
        since_iso: Optional ISO-8601 timestamp string for ``analytics.json`` ``since`` field.
    """

    def __init__(
        self,
        cfg: Dict[str, Any],
        camera_id: str,
        repo: Any,
        snapshots: Any,
        publisher: Any = None,
        clock: Callable[[], float] = time.monotonic,
        spool: Any = None,
        replay: bool = False,
        since_iso: Optional[str] = None,
    ) -> None:
        self.cfg = cfg
        self.camera_id = camera_id
        self.repo = repo
        self.snapshots = snapshots
        self.publisher = publisher
        self.spool = spool
        self.replay = bool(replay)
        self.since_iso = since_iso or datetime.now(KST).isoformat(timespec="milliseconds")

        ev_cfg = cfg.get("events") if isinstance(cfg.get("events"), dict) else {}
        an_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}
        tr_cfg = an_cfg.get("tracker") if isinstance(an_cfg.get("tracker"), dict) else {}

        self.configured_classes = ev_cfg.get("classes")
        self.event_mode: str = str(ev_cfg.get("mode", "track"))
        self.zones_cfg = load_zones(an_cfg.get("zones"))
        self.lines_cfg = load_lines(an_cfg.get("lines"))
        self.line_hysteresis: float = float(an_cfg.get("line_hysteresis", 0.02))
        self.line_snapshots: bool = bool(an_cfg.get("line_snapshots", False))

        self.tracker: Optional[IouTracker] = None
        self.zone_monitor: Optional[ZoneMonitor] = None
        self.line_counter: Optional[LineCounter] = None

        if self.event_mode == "track":
            self.tracker = IouTracker(
                iou_threshold=float(tr_cfg.get("iou_threshold", 0.3)),
                max_center_dist_ratio=float(tr_cfg.get("max_center_dist_ratio", 0.5)),
                min_hits=int(tr_cfg.get("min_hits", 3)),
                max_missed_sec=float(tr_cfg.get("max_missed_sec", 1.0)),
            )
            if self.zones_cfg:
                self.zone_monitor = ZoneMonitor(
                    self.zones_cfg,
                    default_classes=self.configured_classes,
                    min_frames=int(an_cfg.get("zone_min_frames", 3)),
                    exit_grace_sec=float(an_cfg.get("zone_exit_grace_sec", 2.0)),
                )
            if self.lines_cfg:
                self.line_counter = LineCounter(
                    self.lines_cfg,
                    default_classes=self.configured_classes,
                    rearm_sec=float(an_cfg.get("line_rearm_sec", 2.0)),
                    max_gap_sec=float(an_cfg.get("line_max_gap_sec", 0.5)),
                    hysteresis=self.line_hysteresis,
                )

        self.events = EventManager(
            camera_id=camera_id,
            event_filter=EventFilter(
                cooldown_sec=float(ev_cfg.get("cooldown_sec", 10.0)),
                iou_threshold=float(ev_cfg.get("iou_threshold", 0.3)),
                clock=clock,
            ),
            min_confidence=float(ev_cfg.get("min_confidence", 0.5)),
            classes=self.configured_classes,
            class_thresholds=ev_cfg.get("class_thresholds"),
            replay=self.replay,
        )

        self.analytics_ms_total: float = 0.0
        self.last_analytics_ms: float = 0.0
        self.last_confirmed_tracks: List[Track] = []
        self.last_detections: List[dict] = []

    def process(
        self,
        frame: Any,
        detections: List[dict],
        inference_ms: float,
        now_mono: float,
        now_dt: Optional[datetime] = None,
    ) -> List[Event]:
        """Process one frame through tracking, zones, lines, snapshots, DB save, spool, and MQTT.

        Args:
            frame: BGR image ndarray from camera or video file.
            detections: Detector output dicts (``class_name``, ``confidence``, ``bbox``).
            inference_ms: Detector inference latency in milliseconds.
            now_mono: Monotonic timestamp in seconds (wall monotonic for live, video time for replay).
            now_dt: Optional timezone-aware datetime for event ``captured_at`` (defaults to current KST).

        Returns:
            List of ``Event`` objects generated for this frame (already persisted/published).
        """
        confirmed_tracks: List[Track] = []
        frame_an_ms = 0.0

        if self.tracker is not None:
            t0 = time.perf_counter()
            confirmed_tracks = self.tracker.update(detections, now=now_mono)
            removed_tracks = self.tracker.removed()
            new_events = self.events.process_tracks(
                confirmed_tracks,
                inference_ms,
                now_mono=now_mono,
                now_dt=now_dt,
            )
            if self.zone_monitor is not None or self.line_counter is not None:
                eligible_tracks = [
                    tr for tr in confirmed_tracks
                    if tr.best_confidence >= self.events.threshold_for(tr.class_name)
                ]
                fsize = (frame.shape[1], frame.shape[0])
                if self.zone_monitor is not None:
                    z_events = self.zone_monitor.update(eligible_tracks, removed_tracks, fsize, now=now_mono)
                    if z_events:
                        new_events.extend(
                            self.events.zone_events_to_events(z_events, inference_ms, now_dt=now_dt)
                        )
                if self.line_counter is not None:
                    l_events = self.line_counter.update(eligible_tracks, fsize, now=now_mono)
                    if l_events:
                        new_events.extend(
                            self.events.line_events_to_events(l_events, inference_ms, now_dt=now_dt)
                        )
            frame_an_ms = (time.perf_counter() - t0) * 1000.0
            self.analytics_ms_total += frame_an_ms
        else:
            new_events = self.events.process(detections, inference_ms, now_dt=now_dt)

        self.last_analytics_ms = frame_an_ms
        self.last_confirmed_tracks = confirmed_tracks
        self.last_detections = list(detections)

        for event in new_events:
            if event.event_type == "line_cross" and not self.line_snapshots:
                event.snapshot_path = None
            else:
                ov = {
                    "zones": self.zones_cfg if self.event_mode == "track" else [],
                    "lines": self.lines_cfg if self.event_mode == "track" else [],
                    "line_hysteresis": self.line_hysteresis,
                    "tracks": confirmed_tracks,
                    "target": {
                        "bbox": event.bbox,
                        "class_name": event.class_name,
                        "confidence": event.confidence,
                        "track_id": (event.details or {}).get("track_id"),
                    },
                }
                event.snapshot_path = self.snapshots.save(
                    frame, event.event_id, event.captured_at, overlay=ov
                )
            if not self.repo.save(event) and self.spool is not None:
                self.spool.add(event)
            if self.publisher is not None:
                self.publisher.send(event)

        return new_events

    def status_payload(
        self,
        fps: float,
        infer_ms_avg: float,
        analytics_ms_avg: float,
        preview_ms: Optional[float],
        updated_at: str,
        instance_id: str,
    ) -> Dict[str, Any]:
        """Build the ``analytics.json`` status dictionary from current pipeline state."""
        return build_analytics_status(
            updated_at=updated_at,
            instance_id=instance_id,
            mode=self.event_mode,
            fps=fps,
            infer_ms_avg=infer_ms_avg,
            analytics_ms_avg=analytics_ms_avg,
            since=self.since_iso,
            configured_classes=self.configured_classes,
            confirmed_tracks=self.last_confirmed_tracks,
            active_tracks=self.tracker.active_tracks() if self.tracker is not None else (),
            zones=self.zones_cfg,
            line_counter=self.line_counter,
            preview_ms=preview_ms,
        )

    def preview_overlay(self) -> Dict[str, Any]:
        """Copy what the preview draws, so another thread can render it while tracking continues."""
        track_mode = self.event_mode == "track"
        if track_mode:
            tracks = [
                {
                    "track_id": tr.track_id,
                    "class_name": tr.class_name,
                    "confidence": tr.confidence,
                    "bbox": tuple(tr.bbox),
                }
                for tr in self.last_confirmed_tracks
            ]
        else:
            tracks = list(self.last_detections)
        return {
            "zones": self.zones_cfg if track_mode else [],
            "lines": self.lines_cfg if track_mode else [],
            "tracks": tracks,
        }

    def draw_preview(
        self,
        frame: Any,
        width: int = 640,
        timestamp_str: str = "",
        fps: float = 0.0,
        overlay: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Render annotated preview image (resized to ``width``) for live preview or annotated video."""
        return draw_preview_frame(
            frame,
            overlay if overlay is not None else self.preview_overlay(),
            width=width,
            timestamp_str=timestamp_str,
            fps=fps,
            line_hysteresis=self.line_hysteresis,
        )
