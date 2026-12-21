import argparse
import logging
import logging.handlers
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_engine.camera import CameraManager
from ai_engine.detector import Detection
from ai_engine.npu_adapter import NpuDetector
from ai_engine.overlay import draw_preview_frame, write_preview_atomic
from ai_engine.replay import check_live_ai_running, run_replay
from analytics.tracker import IouTracker
from analytics.lines import LineCounter, load_lines
from analytics.status import build_analytics_status, write_analytics_status
from analytics.zones import ZoneMonitor, load_zones
from database.event_repository import EventRepository
from event_manager.event_filter import EventFilter
from event_manager.event_manager import EventManager, event_type_for_classes
from event_manager.publisher import EventPublisher
from event_manager.snapshot_manager import SnapshotManager
from event_manager.spool import EventSpool
from iot_gateway.mqtt_client import MqttClient
from system_monitor.config_check import validate_config
from system_monitor.health import new_instance_id, write_heartbeat

KST = timezone(timedelta(hours=9))


def load_config(config_path: Path) -> Dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def check_startup_config(cfg: Any, logger: logging.Logger) -> int:
    errors = validate_config(cfg)
    if errors:
        for err in errors:
            logger.error("Invalid config: %s", err)
        return 2
    return 0


def setup_logging(log_cfg: Dict[str, Any], project_root: Path = PROJECT_ROOT) -> logging.Logger:
    level_name = str(log_cfg.get("level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)
    log_rel = Path(log_cfg.get("file", "logs/edgesentinel.log"))
    log_file = log_rel if log_rel.is_absolute() else (Path(project_root) / log_rel)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    max_bytes = int(log_cfg.get("max_bytes", 10 * 1024 * 1024))
    backup_count = int(log_cfg.get("backup_count", 5))

    handlers: List[logging.Handler] = [
        logging.StreamHandler(sys.stdout),
        logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        ),
    ]
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    return logging.getLogger("edgesentinel.main")


def build_event_payload(
    device_id: str,
    detections: List[Detection],
    inference_ms: float,
) -> Dict[str, Any]:
    event_type = event_type_for_classes(d["class_name"] for d in detections)

    return {
        "device_id": device_id,
        "event_type": event_type,
        "timestamp": datetime.now(KST).isoformat(timespec="seconds"),
        "inference_ms": round(float(inference_ms), 2),
        "detections": detections,
    }


def verify_npu_requirement(backend_info: Dict[str, Any], require_npu: bool, logger: logging.Logger) -> bool:
    """Validate NPU execution state. Returns True if pipeline may proceed, False if it must abort."""
    using_npu = bool(backend_info.get("using_dx_m1_npu"))
    logger.info(
        "Detector backend summary: model=%s, imgsz=%s, classes=%s, backend=%s, engine=%s, using_dx_m1_npu=%s, cpu_fallback=%s",
        backend_info.get("model_path"),
        backend_info.get("image_size"),
        backend_info.get("class_count"),
        backend_info.get("backend"),
        backend_info.get("engine"),
        using_npu,
        backend_info.get("cpu_fallback"),
    )
    if using_npu:
        return True
    if require_npu:
        logger.error(
            "require_npu=true but DX-M1 NPU execution was NOT verified (%s). Aborting pipeline.",
            backend_info,
        )
        return False
    logger.warning(
        "DX-M1 NPU execution was NOT verified; continuing in CPU/fallback mode because require_npu=false."
    )
    return True


def draw_detections(frame, detections: List[Detection]) -> None:
    for det in detections:
        x1, y1, x2, y2 = det["bbox"]
        label = f"{det['class_name']} {det['confidence']:.2f}"
        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 220, 0), 2)
        cv2.putText(
            frame,
            label,
            (x1, max(20, y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (0, 220, 0),
            2,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EdgeSentinel AI Engine (Camera -> DX-M1 YOLO -> Events/DB/MQTT)")
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config" / "config.yaml",
        help="Path to config.yaml",
    )
    parser.add_argument("--show", action="store_true", help="Show OpenCV display window")
    parser.add_argument("--no-show", action="store_true", help="Disable OpenCV display window")
    parser.add_argument("--allow-cpu", action="store_true", help="Allow CPU fallback even if require_npu=true")
    parser.add_argument("--duration", type=float, default=0.0, help="Run for N seconds then exit (0 = infinite)")
    parser.add_argument("--conf", type=float, default=None, help="Override confidence threshold")
    parser.add_argument("--source", type=Path, default=None, help="Video file path for offline replay mode")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory for replay mode (required with --source)")
    parser.add_argument("--source-fps", type=float, default=15.0, help="Fallback FPS if video metadata FPS is invalid")
    parser.add_argument("--realtime", action="store_true", help="Pace replay to video FPS")
    parser.add_argument("--save-video", action="store_true", help="Save annotated.mp4 in out-dir during replay")
    parser.add_argument("--start-time", type=str, default=None, help="Override replay start KST ISO timestamp")
    parser.add_argument("--force", action="store_true", help="Allow replay even if live ai_engine heartbeat PID is running")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config)
    logger = setup_logging(cfg.get("logging", {}))
    if check_startup_config(cfg, logger) != 0:
        return 2

    if args.source is not None:
        if args.out_dir is None:
            logger.error("--out-dir is required when using --source")
            return 2
        if not args.force:
            live_pid = check_live_ai_running()
            if live_pid is not None:
                logger.error(
                    "Live edgesentinel-ai appears to be running (pid=%d). "
                    "Stop it first ('sudo systemctl stop edgesentinel-ai') or pass --force.",
                    live_pid,
                )
                return 2
        det_cfg_r = cfg.get("detector", {})
        model_path_r = det_cfg_r.get("model_path")
        if not model_path_r:
            logger.error("detector.model_path is missing in %s", args.config)
            return 1
        conf_r = (
            args.conf
            if args.conf is not None
            else float(det_cfg_r.get("confidence", det_cfg_r.get("conf_threshold", 0.25)))
        )
        detector_r = NpuDetector(
            model_path=model_path_r,
            conf_threshold=conf_r,
            image_size=int(det_cfg_r.get("image_size", 640)),
            target_classes=det_cfg_r.get("target_classes"),
        )
        start_dt_r = datetime.fromisoformat(args.start_time) if args.start_time else None
        try:
            run_replay(
                source_path=args.source,
                out_dir=args.out_dir,
                cfg=cfg,
                detector=detector_r,
                source_fps=args.source_fps,
                realtime=args.realtime,
                save_video=args.save_video,
                start_dt=start_dt_r,
            )
        finally:
            detector_r.close()
        return 0

    device_id = cfg.get("device_id", "orangepi-01")
    cam_cfg = cfg.get("camera", {})
    det_cfg = cfg.get("detector", {})
    ev_cfg = cfg.get("events", {})
    st_cfg = cfg.get("storage", {})
    mqtt_cfg = cfg.get("mqtt", {})
    disp_cfg = cfg.get("display", {})

    model_path = det_cfg.get("model_path")
    if not model_path:
        logger.error("detector.model_path is missing in %s", args.config)
        return 1

    conf_threshold = (
        args.conf
        if args.conf is not None
        else float(det_cfg.get("confidence", det_cfg.get("conf_threshold", 0.25)))
    )
    image_size = int(det_cfg.get("image_size", 640))
    require_npu = bool(det_cfg.get("require_npu", True)) and (not args.allow_cpu)

    show_window = bool(disp_cfg.get("show_window", False))
    if args.show:
        show_window = True
    if args.no_show:
        show_window = False
    if show_window and not os.environ.get("DISPLAY"):
        logger.warning("DISPLAY is not set; disabling OpenCV window (headless mode).")
        show_window = False

    window_name = disp_cfg.get("window_name", "EdgeSentinel - DX-M1")

    mqtt_enabled = bool(mqtt_cfg.get("enabled", True))
    continue_without_mqtt = bool(mqtt_cfg.get("continue_without_mqtt", True))
    detection_topic = mqtt_cfg.get("detection_topic", "edgesentinel/ai/detection")
    publish_empty = bool(mqtt_cfg.get("publish_empty", False))
    min_publish_interval = float(mqtt_cfg.get("min_publish_interval_sec", 0.5))

    running = True

    def _handle_signal(signum, frame) -> None:
        nonlocal running
        logger.info("Received signal %s; shutting down gracefully...", signum)
        running = False

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    camera = CameraManager(
        device_index=cam_cfg.get("device_index", 0),
        width=cam_cfg.get("width", 1280),
        height=cam_cfg.get("height", 720),
        fourcc=cam_cfg.get("fourcc", "MJPG"),
        fps=cam_cfg.get("fps", 30),
        reconnect_interval_sec=cam_cfg.get("reconnect_interval_sec", 3.0),
        max_consecutive_failures=cam_cfg.get("max_consecutive_failures", 10),
    )
    heartbeat_path = Path("/dev/shm/edgesentinel/heartbeat.json")
    instance_id = new_instance_id()
    last_frame = time.monotonic()
    try:
        write_heartbeat(heartbeat_path, 0, last_frame, instance_id, phase="starting")
    except OSError as exc:
        logger.warning("Startup heartbeat write failed: %s", exc)

    detector = NpuDetector(
        model_path=model_path,
        conf_threshold=conf_threshold,
        image_size=image_size,
        target_classes=det_cfg.get("target_classes"),
    )
    mqtt_client: Optional[MqttClient] = None
    if mqtt_enabled:
        mqtt_client = MqttClient(
            host=mqtt_cfg.get("host", "127.0.0.1"),
            port=mqtt_cfg.get("port", 1883),
            client_id=mqtt_cfg.get("client_id", "edgesentinel-ai-engine"),
            connect_retry_interval_sec=mqtt_cfg.get("connect_retry_interval_sec", 3.0),
            connect_max_retries=mqtt_cfg.get("connect_max_retries", 0),
            qos=mqtt_cfg.get("qos", 1),
        )

    event_mode = str(ev_cfg.get("mode", "track"))
    if event_mode not in ("track", "filter"):
        logger.error("Invalid events.mode: %r (expected 'track' or 'filter')", event_mode)
        return 2

    an_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}
    tr_cfg = an_cfg.get("tracker") if isinstance(an_cfg.get("tracker"), dict) else {}
    zones_cfg = load_zones(an_cfg.get("zones"))
    lines_cfg = load_lines(an_cfg.get("lines"))
    line_snapshots = bool(an_cfg.get("line_snapshots", False))
    status_interval_sec = float(an_cfg.get("status_interval_sec", 1.0))
    analytics_shm_path = Path("/dev/shm/edgesentinel/analytics.json")
    preview_shm_path = Path("/dev/shm/edgesentinel/preview.jpg")
    pv_cfg = an_cfg.get("preview") if isinstance(an_cfg.get("preview"), dict) else {}
    preview_enabled = bool(pv_cfg.get("enabled", True))
    preview_interval_sec = float(pv_cfg.get("interval_sec", 2.0))
    preview_width = int(pv_cfg.get("width", 640))
    preview_quality = int(pv_cfg.get("jpeg_quality", 70))
    line_hyst_val = float(an_cfg.get("line_hysteresis", 0.02))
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
                hysteresis=float(an_cfg.get("line_hysteresis", 0.02)),
            )
    else:
        if zones_cfg:
            logger.warning("events.mode='filter' ignores %d configured analytics.zones", len(zones_cfg))
        if lines_cfg:
            logger.warning("events.mode='filter' ignores %d configured analytics.lines", len(lines_cfg))

    events = EventManager(
        cam_cfg.get("id", "cam-01"),
        EventFilter(ev_cfg.get("cooldown_sec", 10.0), ev_cfg.get("iou_threshold", 0.3)),
        ev_cfg.get("min_confidence", 0.5),
        ev_cfg.get("classes"),
        ev_cfg.get("class_thresholds"),
    )
    snapshots = SnapshotManager(
        PROJECT_ROOT,
        st_cfg.get("snapshot_dir", "data/events"),
        st_cfg.get("jpeg_quality", 90),
        annotate_snapshots=bool(st_cfg.get("annotate_snapshots", True)),
    )
    repo = EventRepository(
        PROJECT_ROOT / st_cfg.get("db_path", "data/edgesentinel.db"),
        busy_timeout_sec=float(st_cfg.get("busy_timeout_sec", 5.0)),
    )
    spool = EventSpool(PROJECT_ROOT / "data" / "spool")
    publisher: Optional[EventPublisher] = None
    if mqtt_client is not None:
        publisher = EventPublisher(
            mqtt_client,
            repo,
            ev_cfg.get("topic", "edgesentinel/ai/event"),
            device_id,
        )

    frame_count = 0
    error_count = 0
    published_count = 0
    total_infer_ms = 0.0
    total_analytics_ms = 0.0
    since_iso = datetime.now(KST).isoformat(timespec="milliseconds")
    win_start_mono = time.monotonic()
    win_frames = 0
    win_infer_ms = 0.0
    win_analytics_ms = 0.0
    last_analytics_write = 0.0
    last_preview_write = 0.0
    last_preview_ms: Optional[float] = None
    win_preview_ms = 0.0
    last_publish_ts = 0.0
    last_resend_ts = 0.0
    npu_verified = False
    exit_code = 0
    last_beat = 0.0
    start_ts = time.monotonic()

    try:
        if not camera.open():
            logger.error("Initial camera open failed; will retry in loop.")

        if mqtt_client is not None:
            connected = mqtt_client.connect(
                timeout=5.0,
                blocking=not continue_without_mqtt,
                stop_check=lambda: not running,
            )
            if not connected:
                if not continue_without_mqtt:
                    logger.error("MQTT connection required (continue_without_mqtt=false); exiting.")
                    return 1
                logger.warning(
                    "Initial MQTT connection failed; continuing camera/NPU loop and retrying periodically."
                )

        logger.info(
            "EdgeSentinel pipeline started (device_id=%s, instance_id=%s, model=%s, require_npu=%s, mqtt_enabled=%s)",
            device_id,
            instance_id,
            model_path,
            require_npu,
            mqtt_enabled,
        )

        while running:
            now_mono = time.monotonic()
            if args.duration > 0 and (now_mono - start_ts) >= args.duration:
                logger.info("Reached requested duration (%.1fs); stopping.", args.duration)
                break

            if now_mono - last_beat >= 1.0:
                try:
                    write_heartbeat(heartbeat_path, frame_count, last_frame, instance_id, phase="running")
                except OSError as exc:
                    logger.warning("Heartbeat write failed: %s", exc)
                last_beat = now_mono

            if mqtt_client is not None and not mqtt_client.is_connected:
                mqtt_client.ensure_connected(timeout=2.0)

            if publisher is not None:
                publisher.poll()
                if now_mono - last_resend_ts >= float(ev_cfg.get("resend_interval_sec", 5.0)):
                    spool.flush(repo)
                    publisher.retry_unmarked()
                    publisher.resend_unpublished()
                    last_resend_ts = now_mono
            elif now_mono - last_resend_ts >= float(ev_cfg.get("resend_interval_sec", 5.0)):
                spool.flush(repo)
                last_resend_ts = now_mono

            ok, frame = camera.read_frame()
            if not ok or frame is None:
                error_count += 1
                continue

            try:
                detections = detector.detect(frame)
            except Exception as exc:
                error_count += 1
                logger.exception("Inference error: %s", exc)
                continue

            frame_count += 1
            last_frame = time.monotonic()
            total_infer_ms += detector.last_inference_ms

            if not npu_verified:
                backend_info = detector.get_backend_info()
                if not verify_npu_requirement(backend_info, require_npu, logger):
                    exit_code = 2
                    break
                npu_verified = True

            confirmed_tracks = []
            frame_an_ms = 0.0
            if tracker is not None:
                t0_an = time.perf_counter()
                confirmed_tracks = tracker.update(detections, now=last_frame)
                removed_tracks = tracker.removed()
                new_events = events.process_tracks(
                    confirmed_tracks,
                    detector.last_inference_ms,
                    now_mono=last_frame,
                )
                if zone_monitor is not None or line_counter is not None:
                    eligible_tracks = [
                        tr for tr in confirmed_tracks if tr.best_confidence >= events.threshold_for(tr.class_name)
                    ]
                    fsize = (frame.shape[1], frame.shape[0])
                    if zone_monitor is not None:
                        z_events = zone_monitor.update(eligible_tracks, removed_tracks, fsize, now=last_frame)
                        if z_events:
                            new_events.extend(events.zone_events_to_events(z_events, detector.last_inference_ms))
                    if line_counter is not None:
                        l_events = line_counter.update(eligible_tracks, fsize, now=last_frame)
                        if l_events:
                            new_events.extend(events.line_events_to_events(l_events, detector.last_inference_ms))
                frame_an_ms = (time.perf_counter() - t0_an) * 1000.0
                total_analytics_ms += frame_an_ms
            else:
                new_events = events.process(detections, detector.last_inference_ms)

            win_frames += 1
            win_infer_ms += detector.last_inference_ms
            win_analytics_ms += frame_an_ms

            if preview_enabled and (last_frame - last_preview_write) >= preview_interval_sec:
                t0_pv = time.perf_counter()
                pv_ov = {
                    "zones": zones_cfg if event_mode == "track" else [],
                    "lines": lines_cfg if event_mode == "track" else [],
                    "tracks": confirmed_tracks if event_mode == "track" else detections,
                }
                cur_fps = win_frames / max(0.001, last_frame - win_start_mono)
                pv_img = draw_preview_frame(
                    frame,
                    pv_ov,
                    width=preview_width,
                    timestamp_str=datetime.now(KST).strftime("%H:%M:%S"),
                    fps=cur_fps,
                    line_hysteresis=line_hyst_val,
                )
                write_preview_atomic(preview_shm_path, pv_img, jpeg_quality=preview_quality)
                last_preview_ms = (time.perf_counter() - t0_pv) * 1000.0
                win_preview_ms += last_preview_ms
                last_preview_write = last_frame
                if win_frames > 0 and (win_preview_ms / win_frames) > 1.0:
                    logger.warning(
                        "Preview average overhead %.2fms/frame exceeds 1.0ms (last=%.2fms)",
                        win_preview_ms / win_frames,
                        last_preview_ms,
                    )

            if (last_frame - last_analytics_write) >= status_interval_sec:
                win_elapsed = max(0.001, last_frame - win_start_mono)
                an_payload = build_analytics_status(
                    updated_at=datetime.now(KST).isoformat(timespec="milliseconds"),
                    instance_id=instance_id,
                    mode=event_mode,
                    fps=win_frames / win_elapsed,
                    infer_ms_avg=(win_infer_ms / win_frames) if win_frames else 0.0,
                    analytics_ms_avg=(win_analytics_ms / win_frames) if win_frames else 0.0,
                    since=since_iso,
                    configured_classes=ev_cfg.get("classes"),
                    confirmed_tracks=confirmed_tracks,
                    active_tracks=tracker.active_tracks() if tracker is not None else (),
                    zones=zones_cfg,
                    line_counter=line_counter,
                    preview_ms=last_preview_ms,
                )
                write_analytics_status(analytics_shm_path, an_payload)
                last_analytics_write = last_frame
                win_start_mono = last_frame
                win_frames = 0
                win_infer_ms = 0.0
                win_analytics_ms = 0.0
                win_preview_ms = 0.0

            for event in new_events:
                if event.event_type == "line_cross" and not line_snapshots:
                    event.snapshot_path = None
                else:
                    ov = {
                        "zones": zones_cfg if event_mode == "track" else [],
                        "lines": lines_cfg if event_mode == "track" else [],
                        "tracks": confirmed_tracks,
                        "target": {
                            "bbox": event.bbox,
                            "class_name": event.class_name,
                            "confidence": event.confidence,
                            "track_id": (event.details or {}).get("track_id"),
                        },
                    }
                    event.snapshot_path = snapshots.save(frame, event.event_id, event.captured_at, overlay=ov)
                if not repo.save(event):
                    spool.add(event)
                if publisher is not None:
                    publisher.send(event)

            if mqtt_client is not None:
                now = time.monotonic()
                should_publish = (bool(detections) or publish_empty) and (
                    (now - last_publish_ts) >= min_publish_interval
                )
                if should_publish:
                    payload = build_event_payload(device_id, detections, detector.last_inference_ms)
                    if mqtt_client.publish_json(detection_topic, payload):
                        published_count += 1
                        last_publish_ts = now
                        if published_count <= 3 or published_count % 20 == 0:
                            logger.info(
                                "Queued detection MQTT #%d (%s, %d objs, %.1fms)",
                                published_count,
                                payload["event_type"],
                                len(detections),
                                detector.last_inference_ms,
                            )
                    else:
                        error_count += 1

            if show_window:
                draw_detections(frame, detections)
                cv2.imshow(window_name, frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    logger.info("Quit key pressed; stopping.")
                    break

    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt received; stopping.")
    finally:
        if publisher is not None:
            time.sleep(0.2)
            publisher.poll()
        spool.flush(repo)
        elapsed = max(0.001, time.monotonic() - start_ts)
        avg_ms = (total_infer_ms / frame_count) if frame_count else 0.0
        avg_an_ms = (total_analytics_ms / frame_count) if frame_count else 0.0
        tracks_created = tracker.tracks_created if tracker is not None else 0
        logger.info(
            "Pipeline summary: elapsed=%.1fs, frames=%d (%.1f fps), avg_infer=%.2fms, avg_analytics=%.2fms, tracks_created=%d, mode=%s, queued_detection_mqtt=%d, errors=%d, camera_stats=%s",
            elapsed,
            frame_count,
            frame_count / elapsed,
            avg_ms,
            avg_an_ms,
            tracks_created,
            event_mode,
            published_count,
            error_count,
            camera.get_stats(),
        )
        logger.info(
            "Events: created=%d suppressed=%d snapshot=%d/%d db=%d/%d mqtt=%d/%d (ok/fail)",
            events.created_count,
            events.suppressed_count,
            snapshots.saved_count,
            snapshots.failed_count,
            repo.saved_count,
            repo.failed_count,
            publisher.confirmed_count if publisher else 0,
            publisher.failed_count if publisher else 0,
        )
        camera.release()
        detector.close()
        if mqtt_client is not None:
            mqtt_client.close()
        if show_window:
            cv2.destroyAllWindows()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
