import logging
import os
import queue
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.event_repository import EventRepository
from iot_gateway.mqtt_client import MqttClient
from iot_gateway.sensors import SensorIngestor
from iot_gateway.shm import write_json_atomic
from iot_gateway.uplink import UplinkBridge

KST = timezone(timedelta(hours=9))
UPLINK_SHM_PATH = Path("/dev/shm/edgesentinel/uplink.json")
SENSORS_SHM_PATH = Path("/dev/shm/edgesentinel/sensors.json")


def load_config(config_path: Path) -> Dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger = logging.getLogger("edgesentinel.gateway")

    cfg = load_config(ROOT / "config" / "config.yaml")
    device_id = cfg.get("device_id", "orangepi-01")
    st_cfg = cfg.get("storage", {})
    mqtt_cfg = cfg.get("mqtt", {})
    up_cfg = cfg.get("uplink", {})
    sen_cfg = cfg.get("sensors", {})

    running = True

    def _handle_signal(signum, frame) -> None:
        nonlocal running
        logger.info("Received signal %s; shutting down gateway...", signum)
        running = False

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    repo = EventRepository(
        ROOT / st_cfg.get("db_path", "data/edgesentinel.db"),
        busy_timeout_sec=float(st_cfg.get("busy_timeout_sec", 5.0)),
    )

    # Local MQTT subscriber for external sensors (runs even if uplink.enabled is False)
    sensors_enabled = bool(sen_cfg.get("enabled", False))
    sensor_queue: queue.Queue = queue.Queue(maxsize=1000)
    local_mqtt: Optional[MqttClient] = None
    ingestor: Optional[SensorIngestor] = None
    if sensors_enabled:
        ingestor = SensorIngestor(repo, sen_cfg)
        local_mqtt = MqttClient(
            host=mqtt_cfg.get("host", "127.0.0.1"),
            port=int(mqtt_cfg.get("port", 1883)),
            client_id="edgesentinel-gateway-local",
            qos=1,
        )

        def _enqueue_sensor(topic: str, payload: str) -> None:
            try:
                sensor_queue.put_nowait((topic, payload))
            except queue.Full:
                logger.warning("Sensor queue full; dropping message on %s", topic)

        local_mqtt.subscribe(sen_cfg.get("topic", "edgesentinel/sensor/+/data"), _enqueue_sensor, qos=1)
        local_mqtt.connect(timeout=5.0, blocking=False)
        logger.info("Sensor ingestion enabled on topic %s", sen_cfg.get("topic", "edgesentinel/sensor/+/data"))

    # Optional upstream uplink bridge
    uplink_enabled = bool(up_cfg.get("enabled", False))
    up_mqtt: Optional[MqttClient] = None
    bridge: Optional[UplinkBridge] = None
    if uplink_enabled:
        password_env = up_cfg.get("password_env") or "EDGESENTINEL_UPLINK_PASSWORD"
        password = os.environ.get(password_env) if password_env else None
        batch_size = int(up_cfg.get("batch_size", 20))
        up_mqtt = MqttClient(
            host=up_cfg.get("host", "127.0.0.1"),
            port=int(up_cfg.get("port", 1883)),
            client_id=up_cfg.get("client_id", f"edgesentinel-uplink-{device_id}"),
            clean_session=False,
            username=up_cfg.get("username"),
            password=password,
            tls=bool(up_cfg.get("tls", False)),
            ca_certs=up_cfg.get("ca_certs"),
            max_inflight=batch_size,
            qos=1,
        )
        bridge = UplinkBridge(
            mqtt_client=up_mqtt,
            repository=repo,
            topic_prefix=up_cfg.get("topic_prefix", "edgesentinel/{device_id}"),
            device_id=device_id,
            batch_size=batch_size,
            max_per_sec=float(up_cfg.get("max_per_sec", 10)),
            ack_timeout_sec=float(up_cfg.get("ack_timeout_sec", 30)),
        )
        up_mqtt.connect(timeout=5.0, blocking=False)
        logger.info("Uplink gateway enabled (host=%s:%s, topic=%s)", up_mqtt.host, up_mqtt.port, bridge.topic)
    else:
        logger.info("Uplink disabled in config.yaml; running uplink in standby mode.")

    poll_interval = float(up_cfg.get("poll_interval_sec", 1.0))
    prev_up_connected = None
    last_standby_write = 0.0

    try:
        while running:
            now_mono = time.monotonic()

            if local_mqtt is not None and not local_mqtt.is_connected:
                local_mqtt.ensure_connected(timeout=2.0)

            if ingestor is not None:
                while True:
                    try:
                        topic, payload = sensor_queue.get_nowait()
                    except queue.Empty:
                        break
                    ingestor.handle_message(topic, payload)
                try:
                    write_json_atomic(SENSORS_SHM_PATH, ingestor.snapshot_status())
                except OSError as exc:
                    logger.warning("Failed to write %s: %s", SENSORS_SHM_PATH, exc)

            if bridge is not None and up_mqtt is not None:
                bridge.step()
                connected = up_mqtt.is_connected
                if connected != prev_up_connected:
                    if connected:
                        logger.info("Uplink broker connected (%s:%s)", up_mqtt.host, up_mqtt.port)
                    else:
                        logger.warning("Uplink broker disconnected (%s:%s)", up_mqtt.host, up_mqtt.port)
                    prev_up_connected = connected
                stamp = datetime.now(KST).isoformat(timespec="seconds")
                try:
                    write_json_atomic(UPLINK_SHM_PATH, {"timestamp": stamp, **bridge.status()})
                except OSError as exc:
                    logger.warning("Failed to write %s: %s", UPLINK_SHM_PATH, exc)
            elif now_mono - last_standby_write >= 10.0 or last_standby_write == 0.0:
                stamp = datetime.now(KST).isoformat(timespec="seconds")
                try:
                    write_json_atomic(UPLINK_SHM_PATH, {"timestamp": stamp, "uplink_enabled": False})
                except OSError as exc:
                    logger.warning("Failed to write uplink standby file: %s", exc)
                last_standby_write = now_mono

            time.sleep(poll_interval)
    finally:
        if bridge is not None and up_mqtt is not None:
            time.sleep(0.1)
            bridge.poll()
            up_mqtt.close()
            logger.info(
                "Uplink gateway stopped (sent=%d confirmed=%d timeout=%d failed=%d)",
                bridge.sent_count,
                bridge.confirmed_count,
                bridge.timeout_count,
                bridge.failed_count,
            )
        if local_mqtt is not None:
            local_mqtt.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
