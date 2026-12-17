import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.event_repository import EventRepository
from iot_gateway.mqtt_client import MqttClient, TOPICS
from system_monitor.health import evaluate, read_heartbeat
from system_monitor.metrics import collect, read_cpu_times
from system_monitor.retention import cleanup_snapshots

KST = timezone(timedelta(hours=9))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    repo = EventRepository(ROOT / "data" / "edgesentinel.db")
    mqtt = MqttClient(
        client_id="edgesentinel-monitor",
        will=(TOPICS["health"], {"monitor": "offline", "ai_engine": "unknown"}),
    )
    heartbeat = Path("/dev/shm/edgesentinel/heartbeat.json")
    prev = read_cpu_times()
    next_cleanup = 0.0
    while True:
        time.sleep(5.0)
        mqtt.ensure_connected()
        metrics, prev = collect(prev, ROOT)
        stamp = datetime.now(KST).isoformat(timespec="seconds")
        hb = read_heartbeat(heartbeat)
        status = evaluate(hb, time.monotonic())
        if status == "ok" and metrics["disk_percent"] >= 90:
            status = "degraded"
        mqtt.publish_json(TOPICS["metrics"], {"timestamp": stamp, **metrics}, qos=0)
        mqtt.publish_json(
            TOPICS["health"],
            {
                "timestamp": stamp,
                "monitor": "online",
                "ai_engine": status,
                "instance_id": hb.get("instance_id") if hb else None,
            },
            retain=True,
        )
        if time.monotonic() >= next_cleanup:
            removed = cleanup_snapshots(ROOT, "data/events", max_age_days=7, max_total_mb=2000, repo=repo)
            if removed:
                logging.info("Removed %d old snapshots", len(removed))
            next_cleanup = time.monotonic() + 600


if __name__ == "__main__":
    main()
