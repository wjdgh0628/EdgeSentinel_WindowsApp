"""Dashboard status for the PC version, which has no NPU, MQTT broker, uplink, or systemd services."""

import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from system_monitor.diagnostics import aggregate_health
from system_monitor.health import evaluate, inference_failing, read_heartbeat
from system_monitor.retention import db_size_mb
from system_monitor.system_status import build_system_status, read_json_file

KST = timezone(timedelta(hours=9))
FRAME_TIMEOUT_SEC = 10.0
STARTUP_TIMEOUT_SEC = 20.0
UNUSED_COMPONENTS = ("mqtt", "uplink", "services")


def build_pc_status(
    status_dir: Path,
    db_path: Path,
    device_id: str,
    camera_index: int,
    ai_alive: bool,
    db_warn_mb: float = 1024.0,
    last_cleanup: Optional[Dict[str, Any]] = None,
    recovery: Optional[Dict[str, Any]] = None,
    sensors_enabled: bool = False,
    sensor_problems: Optional[List[str]] = None,
    hardware: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build system_status.json content in the same format the edge device's monitor writes."""
    now = time.monotonic() if now is None else now
    now_dt = datetime.now(KST) if now_dt is None else now_dt
    hb = read_heartbeat(Path(status_dir) / "heartbeat.json")

    # Until the first analysed frame, "frame" holds the start time; opening a webcam takes a moment.
    starting = ai_alive and (
        hb is None
        or hb.get("phase") == "starting"
        or (hb.get("frames", 0) == 0 and now - float(hb.get("frame", 0.0)) <= STARTUP_TIMEOUT_SEC)
    )
    if not ai_alive:
        ai_status = "error"
    elif starting:
        ai_status = "starting"
    else:
        ai_status = evaluate(hb, now, frame_timeout=FRAME_TIMEOUT_SEC)
        if inference_failing(hb, now):
            ai_status = "degraded"

    fresh = bool(
        ai_alive and hb and hb.get("frames", 0) > 0 and now - float(hb.get("frame", 0.0)) <= FRAME_TIMEOUT_SEC
    )
    camera = {
        "status": "ok" if fresh else ("starting" if starting else "degraded"),
        "device": f"웹캠 {camera_index}번",
        "frames_fresh": fresh,
    }

    disk = shutil.disk_usage(Path(db_path).parent)
    disk_percent = round(100.0 * disk.used / disk.total, 1)
    if ai_status == "error":
        overall = "error"
    else:
        overall = aggregate_health(ai_status, disk_percent, {"status": "unknown"}, camera, {"status": "ok"})

    health = {
        "timestamp": now_dt.isoformat(timespec="seconds"),
        "status": overall,
        "ai_engine": ai_status,
        "instance_id": hb.get("instance_id") if hb else None,
        "components": {
            "npu": {"status": "ok" if ai_status == "ok" else ai_status, "detail": "CPU (NPU 없이 실행)"},
            "camera": camera,
            "disk": {"status": "degraded" if disk_percent >= 90 else "ok", "percent": disk_percent},
            "storage": {
                "db_size_mb": db_size_mb(db_path),
                "db_warn_mb": db_warn_mb,
                "last_cleanup": last_cleanup,
            },
        },
    }
    status = build_system_status(
        sources={
            "health": health,
            "analytics": read_json_file(Path(status_dir) / "analytics.json"),
            "sensors": read_json_file(Path(status_dir) / "sensors.json") if sensors_enabled else None,
        },
        services=None,
        now_dt=now_dt,
        device_id=device_id,
        db_warn_mb=db_warn_mb,
    )
    status["profile"] = "pc"
    for name in UNUSED_COMPONENTS:
        status["components"][name] = {"status": "disabled"}
    shown = {"health", "analytics"}
    if sensors_enabled:
        shown.add("sensors")
        if sensor_problems:
            status["components"]["sensors"].update(status="error", reason=", ".join(sensor_problems))
    else:
        status["components"]["sensors"] = {"status": "disabled"}
    status["sources"] = {k: v for k, v in status["sources"].items() if k in shown}
    if hardware is not None:
        status["hardware"] = hardware
    if recovery is not None:
        status["components"]["ai_engine"]["recovery"] = recovery
        if recovery.get("limited"):
            status["warnings"].append("ai_restart_limited")
    return status
