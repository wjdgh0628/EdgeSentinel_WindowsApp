import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.event_repository import EventRepository
from iot_gateway.mqtt_client import MqttClient, TOPICS
from iot_gateway.status import GATEWAY_WILL_PAYLOAD, build_gateway_status
from system_monitor.diagnostics import aggregate_health, check_camera, check_mqtt, check_npu
from system_monitor.health import evaluate, read_heartbeat
from system_monitor.metrics import collect, read_cpu_times
from system_monitor.retention import cleanup_snapshots

KST = timezone(timedelta(hours=9))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    repo = EventRepository(ROOT / "data" / "edgesentinel.db")
    spool_dir = ROOT / "data" / "spool"
    mqtt = MqttClient(
        client_id="edgesentinel-monitor",
        will=(TOPICS["health"], {"monitor": "offline", "ai_engine": "unknown"}),
    )
    gw_mqtt = MqttClient(
        client_id="edgesentinel-gateway-status",
        will=(TOPICS["gateway_status"], GATEWAY_WILL_PAYLOAD),
    )
    heartbeat = Path("/dev/shm/edgesentinel/heartbeat.json")
    prev = read_cpu_times()
    next_cleanup = 0.0
    while True:
        time.sleep(5.0)
        mqtt.ensure_connected()
        gw_mqtt.ensure_connected()
        now_mono = time.monotonic()
        metrics, prev = collect(prev, ROOT)
        stamp = datetime.now(KST).isoformat(timespec="seconds")
        hb = read_heartbeat(heartbeat)
        ai_status = evaluate(hb, now_mono)
        npu_diag = check_npu()
        cam_diag = check_camera(device_index=0, hb=hb, now=now_mono)
        mqtt_diag = check_mqtt(mqtt)
        overall = aggregate_health(ai_status, metrics["disk_percent"], npu_diag, cam_diag, mqtt_diag)

        if overall != "ok":
            logging.warning(
                "Health=%s (ai=%s npu=%s camera=%s disk=%.1f%% mqtt=%s)",
                overall,
                ai_status,
                npu_diag["status"],
                cam_diag["status"],
                metrics["disk_percent"],
                mqtt_diag["status"],
            )

        mqtt.publish_json(TOPICS["metrics"], {"timestamp": stamp, **metrics}, qos=0)
        mqtt.publish_json(
            TOPICS["health"],
            {
                "timestamp": stamp,
                "monitor": "online",
                "status": overall,
                "ai_engine": overall,
                "instance_id": hb.get("instance_id") if hb else None,
                "components": {
                    "ai_engine": ai_status,
                    "npu": npu_diag,
                    "camera": cam_diag,
                    "disk": {
                        "status": "degraded" if metrics["disk_percent"] >= 90 else "ok",
                        "percent": metrics["disk_percent"],
                    },
                    "mqtt": mqtt_diag,
                },
            },
            retain=True,
        )

        gw_payload = build_gateway_status(repo, spool_dir, gw_mqtt.is_connected, stamp)
        gw_mqtt.publish_json(TOPICS["gateway_status"], gw_payload, qos=1, retain=True)

        if now_mono >= next_cleanup:
            removed = cleanup_snapshots(ROOT, "data/events", max_age_days=7, max_total_mb=2000, repo=repo)
            if removed:
                logging.info("Removed %d old snapshots", len(removed))
            next_cleanup = now_mono + 600


if __name__ == "__main__":
    main()
