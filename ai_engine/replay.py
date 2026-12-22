"""Isolated video-file replay runner for offline analytics testing (never touches prod DB/shm/MQTT)."""

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import cv2

from ai_engine.overlay import write_preview_atomic
from ai_engine.pipeline import FramePipeline
from ai_engine.video_source import VideoFileSource
from analytics.status import write_analytics_status
from database.event_repository import EventRepository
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
    dump_detections: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run full tracking/zone/line/event pipeline on a video file inside out_dir only."""
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "snapshots").mkdir(parents=True, exist_ok=True)

    ref_start = start_dt if start_dt is not None else datetime.now(KST)
    if ref_start.tzinfo is None:
        ref_start = ref_start.replace(tzinfo=KST)
    ref_start = ref_start.astimezone(KST)
    since_iso = ref_start.isoformat(timespec="milliseconds")

    st_cfg = cfg.get("storage") if isinstance(cfg.get("storage"), dict) else {}
    an_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}
    pv_cfg = an_cfg.get("preview") if isinstance(an_cfg.get("preview"), dict) else {}

    status_interval_sec = float(an_cfg.get("status_interval_sec", 1.0))
    preview_enabled = bool(pv_cfg.get("enabled", True))
    preview_interval_sec = float(pv_cfg.get("interval_sec", 2.0))
    preview_width = int(pv_cfg.get("width", 640))
    preview_quality = int(pv_cfg.get("jpeg_quality", 70))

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

    vid_now = [0.0]
    pipeline = FramePipeline(
        cfg=cfg,
        camera_id="replay",
        repo=repo,
        snapshots=snapshots,
        publisher=None,
        clock=lambda: vid_now[0],
        spool=None,
        replay=True,
        since_iso=since_iso,
    )

    src = VideoFileSource(source_path, fallback_fps=source_fps)
    if not src.open():
        raise RuntimeError(f"Failed to open video source: {source_path}")

    writer = None
    vid_w = 960
    vid_h = 540
    wall_start = time.monotonic()
    frame_count = 0
    total_infer_ms = 0.0
    last_preview_t = -preview_interval_sec
    last_status_t = -status_interval_sec
    last_preview_ms: Optional[float] = None
    events_by_type: Dict[str, int] = {}
    zones_counts: Dict[str, Dict[str, int]] = {
        z.id: {"enter": 0, "dwell": 0, "exit": 0} for z in pipeline.zones_cfg
    }
    dump_fp = None
    if dump_detections is not None:
        dp = Path(dump_detections)
        dp.parent.mkdir(parents=True, exist_ok=True)
        dump_fp = dp.open("w", encoding="utf-8")

    try:
        while True:
            ok, frame = src.read_frame()
            if not ok or frame is None:
                break
            now_vid = frame_count / src.fps
            vid_now[0] = now_vid
            cur_dt = ref_start + timedelta(seconds=now_vid)
            if realtime:
                sleep_s = (wall_start + now_vid) - time.monotonic()
                if sleep_s > 0:
                    time.sleep(sleep_s)

            detections = detector.detect(frame)
            if dump_fp is not None:
                oh_d, ow_d = frame.shape[:2]
                clean_dets = [
                    {
                        "class_name": str(d["class_name"]),
                        "confidence": round(float(d["confidence"]), 4),
                        "bbox": [round(float(x), 2) for x in d["bbox"]],
                    }
                    for d in detections
                ]
                dump_fp.write(
                    json.dumps(
                        {"i": frame_count, "t": round(now_vid, 4), "w": int(ow_d), "h": int(oh_d), "dets": clean_dets},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            infer_ms = float(getattr(detector, "last_inference_ms", 0.0))
            total_infer_ms += infer_ms
            frame_count += 1

            new_events = pipeline.process(
                frame=frame,
                detections=detections,
                inference_ms=infer_ms,
                now_mono=now_vid,
                now_dt=cur_dt,
            )

            for ev in new_events:
                events_by_type[ev.event_type] = events_by_type.get(ev.event_type, 0) + 1
                if ev.event_type in ("zone_enter", "zone_dwell", "zone_exit"):
                    zid = (ev.details or {}).get("zone_id")
                    kind = ev.event_type.split("_", 1)[1]
                    if zid in zones_counts and kind in zones_counts[zid]:
                        zones_counts[zid][kind] += 1

            if save_video:
                if writer is None:
                    oh, ow = frame.shape[:2]
                    target_w = min(vid_w, ow) if ow > 0 else vid_w
                    vid_h = max(16, int(round(oh * (target_w / float(ow))))) if ow > 0 else 540
                    vid_w = target_w
                    writer = cv2.VideoWriter(
                        str(out_root / "annotated.mp4"),
                        cv2.VideoWriter_fourcc(*"mp4v"),
                        src.fps,
                        (vid_w, vid_h),
                    )
                ann = pipeline.draw_preview(
                    frame, width=vid_w, timestamp_str=cur_dt.strftime("%H:%M:%S"), fps=src.fps
                )
                if ann.shape[1] != vid_w or ann.shape[0] != vid_h:
                    ann = cv2.resize(ann, (vid_w, vid_h))
                writer.write(ann)

            if preview_enabled and (now_vid - last_preview_t) >= preview_interval_sec:
                t0_pv = time.perf_counter()
                pv_img = pipeline.draw_preview(
                    frame, width=preview_width, timestamp_str=cur_dt.strftime("%H:%M:%S"), fps=src.fps
                )
                write_preview_atomic(out_root / "preview.jpg", pv_img, jpeg_quality=preview_quality)
                last_preview_ms = (time.perf_counter() - t0_pv) * 1000.0
                last_preview_t = now_vid

            if (now_vid - last_status_t) >= status_interval_sec:
                an_payload = pipeline.status_payload(
                    fps=src.fps,
                    infer_ms_avg=(total_infer_ms / frame_count) if frame_count else 0.0,
                    analytics_ms_avg=(pipeline.analytics_ms_total / frame_count) if frame_count else 0.0,
                    preview_ms=last_preview_ms,
                    updated_at=cur_dt.isoformat(timespec="milliseconds"),
                    instance_id="replay",
                )
                write_analytics_status(out_root / "analytics.json", an_payload)
                last_status_t = now_vid
    finally:
        if dump_fp is not None:
            dump_fp.close()
        if writer is not None:
            writer.release()
        src.release()

    elapsed_sec = max(0.001, time.monotonic() - wall_start)
    duration_sec = (frame_count / src.fps) if src.fps > 0 else 0.0
    lines_summary: Dict[str, Dict[str, Any]] = {}
    if pipeline.line_counter is not None:
        for ln in pipeline.lines_cfg:
            c = pipeline.line_counter.counts.get(ln.id, {"in": {}, "out": {}})
            lines_summary[ln.id] = {
                "in": sum(c["in"].values()),
                "out": sum(c["out"].values()),
                "by_class": {"in": dict(c["in"]), "out": dict(c["out"])},
            }

    summary: Dict[str, Any] = {
        "source": str(source_path),
        "mode": pipeline.event_mode,
        "frames": frame_count,
        "video_fps": round(src.fps, 2),
        "duration_sec": round(duration_sec, 2),
        "elapsed_sec": round(elapsed_sec, 2),
        "process_fps": round(frame_count / elapsed_sec, 1),
        "avg_infer_ms": round((total_infer_ms / frame_count) if frame_count else 0.0, 2),
        "avg_analytics_ms": round((pipeline.analytics_ms_total / frame_count) if frame_count else 0.0, 2),
        "tracks_created": pipeline.tracker.tracks_created if pipeline.tracker is not None else 0,
        "events": events_by_type,
        "lines": lines_summary,
        "zones": zones_counts,
    }
    (out_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "Replay summary: frames=%d duration=%.1fs proc_fps=%.1f avg_infer=%.2fms avg_analytics=%.2fms tracks=%d events=%s lines=%s zones=%s",
        summary["frames"],
        summary["duration_sec"],
        summary["process_fps"],
        summary["avg_infer_ms"],
        summary["avg_analytics_ms"],
        summary["tracks_created"],
        summary["events"],
        {k: {"in": v["in"], "out": v["out"]} for k, v in lines_summary.items()},
        zones_counts,
    )
    return summary
