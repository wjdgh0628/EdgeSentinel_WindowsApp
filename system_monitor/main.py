import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.event_repository import EventRepository
from iot_gateway.mqtt_client import MqttClient, TOPICS
from iot_gateway.shm import write_json_atomic
from iot_gateway.status import GATEWAY_WILL_PAYLOAD, build_gateway_status
from system_monitor.diagnostics import (
    DEFAULT_NPU_CLI_INTERVAL_SEC,
    NpuChecker,
    aggregate_health,
    check_camera,
    check_mqtt,
    check_sensors,
)
from system_monitor.config_check import validate_config
from system_monitor.health import evaluate, read_heartbeat
from system_monitor.metrics import collect, read_cpu_times
from system_monitor.retention import cleanup_snapshots, db_size_mb, remove_snapshot_files, resolve_storage_retention
from system_monitor.system_status import ServiceChecker, build_system_status, read_json_file

KST = timezone(timedelta(hours=9))
SHM_DIR = Path("/dev/shm/edgesentinel")
HEARTBEAT_PATH = SHM_DIR / "heartbeat.json"
HEALTH_SHM_PATH = SHM_DIR / "health.json"
GATEWAY_SHM_PATH = SHM_DIR / "gateway_status.json"
SENSORS_SHM_PATH = SHM_DIR / "sensors.json"
UPLINK_SHM_PATH = SHM_DIR / "uplink.json"
ANALYTICS_SHM_PATH = SHM_DIR / "analytics.json"
SYSTEM_STATUS_SHM_PATH = SHM_DIR / "system_status.json"


def load_monitor_config(config_path: Path) -> Dict[str, Any]:
    try:
        with config_path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except OSError:
        return {}


def main(config_path: Path = ROOT / "config" / "config.yaml") -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    cfg = load_monitor_config(config_path)
    cfg_errors = validate_config(cfg)
    if cfg_errors:
        for err in cfg_errors:
            logging.error("Invalid config: %s", err)
        return 2
    camera_index = int(cfg.get("camera", {}).get("device_index", 0))
    npu_cli_interval = float(cfg.get("monitor", {}).get("npu_cli_interval_sec", DEFAULT_NPU_CLI_INTERVAL_SEC))
    sensor_retention_days = int(cfg.get("sensors", {}).get("retention_days", 30))
    sensor_stale_sec = float(cfg.get("sensors", {}).get("stale_sec", 60.0))
    device_id = str(cfg.get("device_id", "orangepi-01"))

    st_cfg = cfg.get("storage", {})
    up_cfg = cfg.get("uplink", {})
    ret_cfg = resolve_storage_retention(st_cfg)
    event_retention_days = ret_cfg["event_retention_days"]
    snapshot_retention_days = ret_cfg["snapshot_retention_days"]
    snapshot_max_total_mb = ret_cfg["snapshot_max_total_mb"]
    db_warn_mb = ret_cfg["db_warn_mb"]
    snapshot_dir_rel = str(st_cfg.get("snapshot_dir", "data/events"))
    uplink_max_backlog_age_hours = float(up_cfg.get("max_backlog_age_hours", 72.0))
    db_rel = st_cfg.get("db_path", "data/edgesentinel.db")
    db_path = Path(db_rel) if Path(db_rel).is_absolute() else (ROOT / db_rel)
    repo = EventRepository(
        db_path,
        busy_timeout_sec=float(st_cfg.get("busy_timeout_sec", 5.0)),
    )
    spool_dir = ROOT / "data" / "spool"
    mqtt = MqttClient(
        client_id="edgesentinel-monitor",
        will=(TOPICS["health"], {"monitor": "offline", "ai_engine": "unknown"}),
    )
    gw_mqtt = MqttClient(
        client_id="edgesentinel-gateway-status",
        will=(TOPICS["gateway_status"], GATEWAY_WILL_PAYLOAD),
    )
    npu_checker = NpuChecker(cli_interval_sec=npu_cli_interval)
    service_checker = ServiceChecker(interval_sec=30.0)
    prev = read_cpu_times()
    next_cleanup = 0.0
    prev_mqtt_status = None
    last_cleanup = None

    while True:
        time.sleep(5.0)
        mqtt.ensure_connected()
        gw_mqtt.ensure_connected()
        now_mono = time.monotonic()
        metrics, prev = collect(prev, ROOT)
        stamp = datetime.now(KST).isoformat(timespec="seconds")
        hb = read_heartbeat(HEARTBEAT_PATH)
        ai_status = evaluate(hb, now_mono)
        npu_diag = npu_checker.check()
        cam_diag = check_camera(device_index=camera_index, hb=hb, now=now_mono)
        mqtt_diag = check_mqtt(mqtt)
        sensors_diag = check_sensors(SENSORS_SHM_PATH, stale_sec=sensor_stale_sec)
        overall = aggregate_health(ai_status, metrics["disk_percent"], npu_diag, cam_diag, mqtt_diag)

        if mqtt_diag["status"] != prev_mqtt_status:
            if mqtt_diag["status"] != "ok":
                logging.warning("MQTT broker status changed: %s -> %s", prev_mqtt_status, mqtt_diag["status"])
            elif prev_mqtt_status is not None:
                logging.info("MQTT broker status recovered: %s -> ok", prev_mqtt_status)
            prev_mqtt_status = mqtt_diag["status"]

        health_payload = {
            "timestamp": stamp,
            "monitor": "online",
            "status": overall,
            "ai_engine": ai_status,
            "instance_id": hb.get("instance_id") if hb else None,
            "components": {
                "npu": npu_diag,
                "camera": cam_diag,
                "disk": {
                    "status": "degraded" if metrics["disk_percent"] >= 90 else "ok",
                    "percent": metrics["disk_percent"],
                },
                "storage": {
                    "db_size_mb": db_size_mb(db_path),
                    "db_warn_mb": db_warn_mb,
                    "last_cleanup": last_cleanup,
                },
                "mqtt": mqtt_diag,
                "sensors": sensors_diag,
            },
        }
        gw_payload = build_gateway_status(
            repo,
            spool_dir,
            gw_mqtt.is_connected,
            stamp,
            max_backlog_age_hours=uplink_max_backlog_age_hours,
        )

        system_status_payload = build_system_status(
            sources={
                "health": health_payload,
                "gateway_status": gw_payload,
                "uplink": read_json_file(UPLINK_SHM_PATH),
                "sensors": read_json_file(SENSORS_SHM_PATH),
                "analytics": read_json_file(ANALYTICS_SHM_PATH),
            },
            services=service_checker.check(),
            now_dt=datetime.now(KST),
            device_id=device_id,
            stale_sec=30.0,
            sensors_stale_sec=sensor_stale_sec + 30.0,
            db_warn_mb=db_warn_mb,
        )

        try:
            write_json_atomic(HEALTH_SHM_PATH, health_payload)
            write_json_atomic(GATEWAY_SHM_PATH, gw_payload)
            write_json_atomic(SYSTEM_STATUS_SHM_PATH, system_status_payload)
        except OSError as exc:
            logging.warning("Failed to write /dev/shm status files: %s", exc)

        if mqtt.is_connected:
            mqtt.publish_json(TOPICS["metrics"], {"timestamp": stamp, **metrics}, qos=0)
            mqtt.publish_json(TOPICS["health"], health_payload, retain=True)
            mqtt.publish_json(TOPICS["system_status"], system_status_payload, qos=1, retain=True)
        if gw_mqtt.is_connected:
            gw_mqtt.publish_json(TOPICS["gateway_status"], gw_payload, qos=1, retain=True)

        if now_mono >= next_cleanup:
            removed = cleanup_snapshots(
                ROOT,
                snapshot_dir_rel,
                max_age_days=snapshot_retention_days,
                max_total_mb=snapshot_max_total_mb,
                repo=repo,
            )
            if removed:
                logging.info("Removed %d old snapshots", len(removed))
            ev_cutoff_iso = (datetime.now(KST) - timedelta(days=event_retention_days)).isoformat(
                timespec="milliseconds"
            )
            ev_res = repo.delete_events_before(ev_cutoff_iso)
            extra_snaps = remove_snapshot_files(ROOT, ev_res["snapshot_paths"])
            if ev_res["deleted"] > 0:
                logging.info(
                    "Removed %d old events (unforwarded=%d, unpublished=%d, extra_snapshots=%d)",
                    ev_res["deleted"],
                    ev_res["deleted_unforwarded"],
                    ev_res["deleted_unpublished"],
                    extra_snaps,
                )
            cutoff_iso = (datetime.now(KST) - timedelta(days=sensor_retention_days)).isoformat(
                timespec="milliseconds"
            )
            deleted_readings = repo.delete_readings_before(cutoff_iso)
            if deleted_readings:
                logging.info("Removed %d old sensor readings", deleted_readings)
            if (ev_res["deleted"] + deleted_readings) >= 1000:
                repo.wal_checkpoint_truncate()
            last_cleanup = {
                "at": datetime.now(KST).isoformat(timespec="seconds"),
                "events_deleted": int(ev_res["deleted"]),
                "readings_deleted": int(deleted_readings),
                "snapshots_deleted": len(removed) + extra_snaps,
            }
            next_cleanup = now_mono + 600


if __name__ == "__main__":
    raise SystemExit(main())
