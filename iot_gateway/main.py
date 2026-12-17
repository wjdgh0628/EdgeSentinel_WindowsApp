import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.event_repository import EventRepository
from iot_gateway.mqtt_client import MqttClient
from iot_gateway.uplink import UplinkBridge

KST = timezone(timedelta(hours=9))
UPLINK_SHM_PATH = Path("/dev/shm/edgesentinel/uplink.json")


def write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_config(config_path: Path) -> Dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger = logging.getLogger("edgesentinel.gateway")

    cfg = load_config(ROOT / "config" / "config.yaml")
    device_id = cfg.get("device_id", "orangepi-01")
    st_cfg = cfg.get("storage", {})
    up_cfg = cfg.get("uplink", {})

    running = True

    def _handle_signal(signum, frame) -> None:
        nonlocal running
        logger.info("Received signal %s; shutting down gateway...", signum)
        running = False

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    if not bool(up_cfg.get("enabled", False)):
        logger.info("Uplink disabled in config.yaml; running in standby mode.")
        last_write = 0.0
        while running:
            now = time.monotonic()
            if now - last_write >= 60.0 or last_write == 0.0:
                stamp = datetime.now(KST).isoformat(timespec="seconds")
                try:
                    write_json_atomic(UPLINK_SHM_PATH, {"timestamp": stamp, "uplink_enabled": False})
                except OSError as exc:
                    logger.warning("Failed to write uplink standby file: %s", exc)
                last_write = now
            time.sleep(1.0)
        return 0

    repo = EventRepository(
        ROOT / st_cfg.get("db_path", "data/edgesentinel.db"),
        busy_timeout_sec=float(st_cfg.get("busy_timeout_sec", 5.0)),
    )
    password_env = up_cfg.get("password_env") or "EDGESENTINEL_UPLINK_PASSWORD"
    password = os.environ.get(password_env) if password_env else None
    batch_size = int(up_cfg.get("batch_size", 20))
    poll_interval = float(up_cfg.get("poll_interval_sec", 1.0))

    mqtt = MqttClient(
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
        mqtt_client=mqtt,
        repository=repo,
        topic_prefix=up_cfg.get("topic_prefix", "edgesentinel/{device_id}"),
        device_id=device_id,
        batch_size=batch_size,
        max_per_sec=float(up_cfg.get("max_per_sec", 10)),
        ack_timeout_sec=float(up_cfg.get("ack_timeout_sec", 30)),
    )

    mqtt.connect(timeout=5.0, blocking=False)
    prev_connected = None
    logger.info("Uplink gateway started (host=%s:%s, topic=%s)", mqtt.host, mqtt.port, bridge.topic)

    try:
        while running:
            bridge.step()
            connected = mqtt.is_connected
            if connected != prev_connected:
                if connected:
                    logger.info("Uplink broker connected (%s:%s)", mqtt.host, mqtt.port)
                else:
                    logger.warning("Uplink broker disconnected (%s:%s)", mqtt.host, mqtt.port)
                prev_connected = connected

            stamp = datetime.now(KST).isoformat(timespec="seconds")
            try:
                write_json_atomic(UPLINK_SHM_PATH, {"timestamp": stamp, **bridge.status()})
            except OSError as exc:
                logger.warning("Failed to write %s: %s", UPLINK_SHM_PATH, exc)

            time.sleep(poll_interval)
    finally:
        time.sleep(0.1)
        bridge.poll()
        mqtt.close()
        logger.info(
            "Uplink gateway stopped (sent=%d confirmed=%d timeout=%d failed=%d)",
            bridge.sent_count,
            bridge.confirmed_count,
            bridge.timeout_count,
            bridge.failed_count,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
