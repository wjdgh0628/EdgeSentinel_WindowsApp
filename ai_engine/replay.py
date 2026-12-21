"""Isolated video-file replay runner for offline analytics testing (never touches prod DB/shm/MQTT)."""

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import cv2

from ai_engine.overlay import draw_preview_frame, write_preview_atomic
from ai_engine.video_source import VideoFileSource
from analytics.lines import LineCounter, load_lines
from analytics.status import build_analytics_status, write_analytics_status
from analytics.tracker import IouTracker
from analytics.zones import ZoneMonitor, load_zones
from database.event_repository import EventRepository
from event_manager.event_filter import EventFilter
from event_manager.event_manager import EventManager
from event_manager.snapshot_manager import SnapshotManager

KST = timezone(timedelta(hours=9))
DEFAULT_HEARTBEAT_PATH = Path("/dev/shm/edgesentinel/heartbeat.json")
logger = logging.getLogger("edgesentinel.replay")


def check_live_ai_running(heartbeat_path: Path = DEFAULT_HEARTBEAT_PATH) -> Optional[int]:
    """Return live PID if heartbeat.json points to a running process, else None."""
    try:
        data = json.loads(Path(heartbeat_path).read_text(encoding="utf-8"))
        pid = int(data.get("pid", 0))
        if pid <= 0 or pid == os.getpid():
            return None
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError, TypeError):
        return None


def run_replay(
    source_path: Path,
    out_dir: Path,
    cfg: Dict[str, Any],
    detector: Any,
    source_fps: float = 15.0,
    realtime: bool = False,
    save_video: bool = False,
    start_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Run full tracking/zone/line/event pipeline on a video file inside out_dir only."""
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "snapshots").mkdir(parents=True, exist_ok=True)

    ref_start = start_dt if start_dt is not None else datetime.now(KST)
    if ref_start.tzinfo is None:
        ref_start = ref_start.replace(tzinfo=KST)
    ref_start = ref_start.astimezone(KST)

    ev_cfg = cfg.get("events") if isinstance(cfg.get("events"), dict) else {}
    st_cfg = cfg.get("storage") if isinstance(cfg.get("storage"), dict) else {}
    an_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}
    tr_cfg = an_cfg.get("tracker") if isinstance(an_cfg.get("tracker"), dict) else {}
    pv_cfg = an_cfg.get("preview") if isinstance(an_cfg.get("preview"), dict) else {}

    event_mode = str(ev_cfg.get("mode", "track"))
    zones_cfg = load_zones(an_cfg.get("zones"))
    lines_cfg = load_lines(an_cfg.get("lines"))
    line_hyst = float(an_cfg.get("line_hysteresis", 0.02))
    line_snapshots = bool(an_cfg.get("line_snapshots", False))
    status_interval_sec = float(an_cfg.get("status_interval_sec", 1.0))
    preview_enabled = bool(pv_cfg.get("enabled", True))
    preview_interval_sec = float(pv_cfg.get("interval_sec", 2.0))
    preview_width = int(pv_cfg.get("width", 640))
    preview_quality = int(pv_cfg.get("jpeg_quality", 70))

    tracker: Optional[IouTracker] = None
    zone_monitor: Optional[ZoneMonitor] = None
    line_counter: Optional[LineCounter] = None
    if event_mode == "track":
        tracker = IouTracker(
            iou_threshold=float(tr_cfg.get("iou_threshold", 0.3)),
            max_center_dist_ratio=float(tr_cfg.get("max_center_dist_ratio", 0.5)),
            min_hits=int(tr_cfg.get("min_hits", 3)),
            max_missed_sec=float(tr_cfg.get("max_missed_sec", 1.0)),
        )
        if zones_cfg:
            zone_monitor = ZoneMonitor(
                zones_cfg,
                default_classes=ev_cfg.get("classes"),
                min_frames=int(an_cfg.get("zone_min_frames", 3)),
                exit_grace_sec=float(an_cfg.get("zone_exit_grace_sec", 2.0)),
            )
        if lines_cfg:
            line_counter = LineCounter(
                lines_cfg,
                default_classes=ev_cfg.get("classes"),
                rearm_sec=float(an_cfg.get("line_rearm_sec", 2.0)),
                max_gap_sec=float(an_cfg.get("line_max_gap_sec", 0.5)),
                hysteresis=line_hyst,
            )

    events = EventManager(
        camera_id="replay",
        event_filter=EventFilter(ev_cfg.get("cooldown_sec", 10.0), ev_cfg.get("iou_threshold", 0.3)),
        min_confidence=ev_cfg.get("min_confidence", 0.5),
        classes=ev_cfg.get("classes"),
        class_thresholds=ev_cfg.get("class_thresholds"),
    )
    snapshots = SnapshotManager(
        project_root=out_root,
        base_dir="snapshots",
        jpeg_quality=int(st_cfg.get("jpeg_quality", 90)),
        annotate_snapshots=bool(st_cfg.get("annotate_snapshots", True)),
    )
    db_path = out_root / "replay.db"
    if db_path.exists():
        db_path.unlink()
    repo = EventRepository(db_path, busy_timeout_sec=float(st_cfg.get("busy_timeout_sec", 5.0)))

    src = VideoFileSource(source_path, fallback_fps=source_fps, realtime=realtime)
    if not src.open():
        raise RuntimeError(f"Cannot open video source: {source_path}")

    writer: Optional[cv2.VideoWriter] = None
    vid_w, vid_h = 960, 0
    wall_start = time.monotonic()
    frame_count = 0
    total_infer_ms = 0.0
    total_analytics_ms = 0.0
    last_status_t = -status_interval_sec
    last_preview_t = -preview_interval_sec
    last_preview_ms: Optional[float] = None
    since_iso = ref_start.isoformat(timespec="milliseconds")

    events_by_type: Dict[str, int] = {}
    zones_counts: Dict[str, Dict[str, int]] = {z.id: {"enter": 0, "dwell": 0, "exit": 0} for z in zones_cfg}

    try:
        while True:
            ok, frame = src.read_frame()
            if not ok or frame is None:
                break

            now_vid = src.video_time_sec()
            cur_dt = ref_start + timedelta(seconds=now_vid)
            detections = detector.detect(frame)
            infer_ms = float(getattr(detector, "last_inference_ms", 0.0))
            frame_count += 1
            total_infer_ms += infer_ms

            confirmed_tracks = []
            if tracker is not None:
                t0_an = time.perf_counter()
                confirmed_tracks = tracker.update(detections, now=now_vid)
                removed_tracks = tracker.removed()
                new_events = events.process_tracks(confirmed_tracks, infer_ms, now_mono=now_vid, now_dt=cur_dt)
                if zone_monitor is not None or line_counter is not None:
                    eligible = [tr for tr in confirmed_tracks if tr.best_confidence >= events.threshold_for(tr.class_name)]
                    fsize = (frame.shape[1], frame.shape[0])
                    if zone_monitor is not None:
                        z_evs = zone_monitor.update(eligible, removed_tracks, fsize, now=now_vid)
                        if z_evs:
                            new_events.extend(events.zone_events_to_events(z_evs, infer_ms, now_dt=cur_dt))
                    if line_counter is not None:
                        l_evs = line_counter.update(eligible, fsize, now=now_vid)
                        if l_evs:
                            new_events.extend(events.line_events_to_events(l_evs, infer_ms, now_dt=cur_dt))
                total_analytics_ms += (time.perf_counter() - t0_an) * 1000.0
            else:
                new_events = events.process(detections, infer_ms)
                for ev in new_events:
                    ev.captured_at = cur_dt.isoformat(timespec="milliseconds")

            for ev in new_events:
                ev.camera_id = "replay"
                ev.details = {"replay": True} if ev.details is None else {**ev.details, "replay": True}
                events_by_type[ev.event_type] = events_by_type.get(ev.event_type, 0) + 1
                if ev.event_type in ("zone_enter", "zone_dwell", "zone_exit"):
                    zid = ev.details.get("zone_id")
                    kind = ev.event_type.split("_", 1)[1]
                    if zid in zones_counts:
                        zones_counts[zid][kind] = zones_counts[zid].get(kind, 0) + 1

                if ev.event_type == "line_cross" and not line_snapshots:
                    ev.snapshot_path = None
                else:
                    ov = {
                        "zones": zones_cfg if event_mode == "track" else [],
                        "lines": lines_cfg if event_mode == "track" else [],
                        "line_hysteresis": line_hyst,
                        "tracks": confirmed_tracks,
                        "target": {"bbox": ev.bbox, "class_name": ev.class_name, "confidence": ev.confidence, "track_id": (ev.details or {}).get("track_id")},
                    }
                    ev.snapshot_path = snapshots.save(frame, ev.event_id, ev.captured_at, overlay=ov)
                repo.save(ev)

            if save_video:
                if writer is None:
                    oh, ow = frame.shape[:2]
                    target_w = min(vid_w, ow) if ow > 0 else vid_w
                    vid_h = max(16, int(round(oh * (target_w / float(ow))))) if ow > 0 else 540
                    vid_w = target_w
                    writer = cv2.VideoWriter(str(out_root / "annotated.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), src.fps, (vid_w, vid_h))
                pv_ov = {"zones": zones_cfg if event_mode == "track" else [], "lines": lines_cfg if event_mode == "track" else [], "tracks": confirmed_tracks if event_mode == "track" else detections}
                ann = draw_preview_frame(frame, pv_ov, width=vid_w, timestamp_str=cur_dt.strftime("%H:%M:%S"), fps=src.fps, line_hysteresis=line_hyst)
                if ann.shape[1] != vid_w or ann.shape[0] != vid_h:
                    ann = cv2.resize(ann, (vid_w, vid_h))
                writer.write(ann)

            if preview_enabled and (now_vid - last_preview_t) >= preview_interval_sec:
                t0_pv = time.perf_counter()
                pv_ov = {"zones": zones_cfg if event_mode == "track" else [], "lines": lines_cfg if event_mode == "track" else [], "tracks": confirmed_tracks if event_mode == "track" else detections}
                pv_img = draw_preview_frame(frame, pv_ov, width=preview_width, timestamp_str=cur_dt.strftime("%H:%M:%S"), fps=src.fps, line_hysteresis=line_hyst)
                write_preview_atomic(out_root / "preview.jpg", pv_img, jpeg_quality=preview_quality)
                last_preview_ms = (time.perf_counter() - t0_pv) * 1000.0
                last_preview_t = now_vid

            if (now_vid - last_status_t) >= status_interval_sec:
                an_payload = build_analytics_status(
                    updated_at=cur_dt.isoformat(timespec="milliseconds"),
                    instance_id="replay",
                    mode=event_mode,
                    fps=src.fps,
                    infer_ms_avg=(total_infer_ms / frame_count) if frame_count else 0.0,
                    analytics_ms_avg=(total_analytics_ms / frame_count) if frame_count else 0.0,
                    since=since_iso,
                    configured_classes=ev_cfg.get("classes"),
                    confirmed_tracks=confirmed_tracks,
                    active_tracks=tracker.active_tracks() if tracker is not None else (),
                    zones=zones_cfg,
                    line_counter=line_counter,
                    preview_ms=last_preview_ms,
                )
                write_analytics_status(out_root / "analytics.json", an_payload)
                last_status_t = now_vid
    finally:
        if writer is not None:
            writer.release()
        src.release()

    elapsed_sec = max(0.001, time.monotonic() - wall_start)
    duration_sec = (frame_count / src.fps) if src.fps > 0 else 0.0
    lines_summary: Dict[str, Dict[str, Any]] = {}
    if line_counter is not None:
        for ln in lines_cfg:
            c = line_counter.counts.get(ln.id, {"in": {}, "out": {}})
            lines_summary[ln.id] = {"in": sum(c["in"].values()), "out": sum(c["out"].values()), "by_class": {"in": dict(c["in"]), "out": dict(c["out"])}}

    summary: Dict[str, Any] = {
        "source": str(source_path),
        "mode": event_mode,
        "frames": frame_count,
        "video_fps": round(src.fps, 2),
        "duration_sec": round(duration_sec, 2),
        "elapsed_sec": round(elapsed_sec, 2),
        "process_fps": round(frame_count / elapsed_sec, 1),
        "avg_infer_ms": round((total_infer_ms / frame_count) if frame_count else 0.0, 2),
        "avg_analytics_ms": round((total_analytics_ms / frame_count) if frame_count else 0.0, 2),
        "tracks_created": tracker.tracks_created if tracker is not None else 0,
        "events": events_by_type,
        "lines": lines_summary,
        "zones": zones_counts,
    }
    (out_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "Replay summary: frames=%d duration=%.1fs proc_fps=%.1f avg_infer=%.2fms avg_analytics=%.2fms tracks=%d events=%s lines=%s zones=%s",
        summary["frames"], summary["duration_sec"], summary["process_fps"],
        summary["avg_infer_ms"], summary["avg_analytics_ms"], summary["tracks_created"],
        summary["events"], {k: {"in": v["in"], "out": v["out"]} for k, v in lines_summary.items()}, zones_counts,
    )
    return summary
