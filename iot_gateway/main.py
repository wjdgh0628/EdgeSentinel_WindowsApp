import collections
import logging
import os
import queue
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.event_repository import EventRepository
from iot_gateway.mqtt_client import MqttClient
from iot_gateway.sensors import SensorIngestor
from iot_gateway.shm import write_json_atomic
from iot_gateway.uplink import UplinkBridge
from system_monitor.config_check import validate_config

KST = timezone(timedelta(hours=9))
UPLINK_SHM_PATH = Path("/dev/shm/edgesentinel/uplink.json")
SENSORS_SHM_PATH = Path("/dev/shm/edgesentinel/sensors.json")


def load_config(config_path: Path) -> Dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


class SensorInboxProcessor:
    """Persists incoming MQTT sensor payloads to DB inbox with bounded in-memory fallback."""

    def __init__(
        self,
        repo: EventRepository,
        ingestor: SensorIngestor,
        fallback_maxsize: int = 1000,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(KST),
    ) -> None:
        self.repo = repo
        self.ingestor = ingestor
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._received: int = 0
        self._queue_dropped: int = 0
        self._last_drop_log_ts: Optional[float] = None
        self.fallback_queue: "queue.Queue[Tuple[str, str, str]]" = queue.Queue(maxsize=fallback_maxsize)
        self.retry_deque: Deque[Tuple[str, str, str]] = collections.deque()
        self._logger = logging.getLogger("edgesentinel.gateway")

    @property
    def received(self) -> int:
        with self._lock:
            return self._received

    @property
    def queue_dropped(self) -> int:
        with self._lock:
            return self._queue_dropped

    def on_message(self, topic: str, payload: str) -> None:
        now_dt = self._wall_clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        received_at = now_dt.astimezone(KST).isoformat(timespec="milliseconds")

        with self._lock:
            self._received += 1

        # Exception to the "no DB writes in MQTT callback" rule:
        # paho-mqtt 1.5.1 sends QoS 1 PUBACK before invoking on_message (no manual_ack),
        # so we persist the raw payload via a single short INSERT into sensor_inbox immediately.
        if self.repo.inbox_put(topic, payload, received_at):
            return

        try:
            self.fallback_queue.put_nowait((topic, payload, received_at))
        except queue.Full:
            now_mono = self._clock()
            should_log = False
            with self._lock:
                self._queue_dropped += 1
                dropped_total = self._queue_dropped
                if self._last_drop_log_ts is None or (now_mono - self._last_drop_log_ts) >= 60.0:
                    self._last_drop_log_ts = now_mono
                    should_log = True
            if should_log:
                self._logger.warning(
                    "Sensor fallback queue full; dropping message on %s (queue_dropped=%d)",
                    topic,
                    dropped_total,
                )

    def _next_memory_item(self) -> Optional[Tuple[str, str, str]]:
        if self.retry_deque:
            return self.retry_deque.popleft()
        try:
            return self.fallback_queue.get_nowait()
        except queue.Empty:
            return None

    def drain_memory(self) -> Tuple[int, bool]:
        """Process in-memory retry deque and fallback queue. Returns (processed_count, db_blocked)."""
        processed = 0
        while True:
            item = self._next_memory_item()
            if item is None:
                return processed, False
            topic, payload, received_at = item
            try:
                res = self.ingestor.handle_message(topic, payload, received_at=received_at)
            except Exception:
                self._logger.exception("Unexpected error processing sensor message on %s", topic)
                self.ingestor.rejected["internal_error"] = self.ingestor.rejected.get("internal_error", 0) + 1
                processed += 1
                continue
            if res.get("reason") == "database_error":
                self.retry_deque.appendleft(item)
                return processed, True
            processed += 1

    def drain(self, batch_limit: int = 200) -> int:
        """Process memory fallback items first, then up to batch_limit rows from sensor_inbox."""
        processed, blocked = self.drain_memory()
        if blocked:
            return processed

        rows = self.repo.inbox_fetch(limit=batch_limit)
        if not rows:
            return processed

        done_ids: List[int] = []
        for row in rows:
            try:
                res = self.ingestor.handle_message(
                    row["topic"],
                    row["payload"],
                    received_at=row["received_at"],
                )
            except Exception:
                self._logger.exception("Unexpected error processing inbox id=%s on %s", row["id"], row["topic"])
                self.ingestor.rejected["internal_error"] = self.ingestor.rejected.get("internal_error", 0) + 1
                done_ids.append(row["id"])
                processed += 1
                continue

            if res.get("reason") == "database_error":
                # Keep this row (and subsequent rows) in sensor_inbox for retry on next tick.
                break

            done_ids.append(row["id"])
            processed += 1

        if done_ids:
            self.repo.inbox_delete(done_ids)

        return processed


def main(config_path: Path = ROOT / "config" / "config.yaml") -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger = logging.getLogger("edgesentinel.gateway")

    cfg = load_config(config_path)
    cfg_errors = validate_config(cfg)
    if cfg_errors:
        for err in cfg_errors:
            logger.error("Invalid config: %s", err)
        return 2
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
    local_mqtt: Optional[MqttClient] = None
    ingestor: Optional[SensorIngestor] = None
    processor: Optional[SensorInboxProcessor] = None
    if sensors_enabled:
        ingestor = SensorIngestor(repo, sen_cfg)
        processor = SensorInboxProcessor(repo, ingestor, fallback_maxsize=1000)
        local_mqtt = MqttClient(
            host=mqtt_cfg.get("host", "127.0.0.1"),
            port=int(mqtt_cfg.get("port", 1883)),
            client_id="edgesentinel-gateway-local",
            clean_session=False,
            qos=1,
        )
        local_mqtt.subscribe(sen_cfg.get("topic", "edgesentinel/sensor/+/data"), processor.on_message, qos=1)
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
            max_backlog_age_hours=float(up_cfg.get("max_backlog_age_hours", 72.0)),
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

            if ingestor is not None and processor is not None:
                processor.drain(batch_limit=200)
                try:
                    write_json_atomic(
                        SENSORS_SHM_PATH,
                        ingestor.snapshot_status(
                            received=processor.received,
                            queue_dropped=processor.queue_dropped,
                            inbox_backlog=repo.inbox_count(),
                        ),
                    )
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
                now_dt = datetime.now(KST)
                stamp = now_dt.isoformat(timespec="seconds")
                max_age_h = float(up_cfg.get("max_backlog_age_hours", 72.0))
                min_cap = (
                    (now_dt - timedelta(hours=max_age_h)).isoformat(timespec="milliseconds")
                    if max_age_h > 0
                    else None
                )
                up_stats = repo.uplink_stats(min_captured_at=min_cap)
                try:
                    write_json_atomic(
                        UPLINK_SHM_PATH,
                        {
                            "timestamp": stamp,
                            "uplink_enabled": False,
                            "uplink_backlog": up_stats["uplink_backlog"],
                            "expired": up_stats["uplink_expired"],
                            "last_uplinked_at": up_stats["last_uplinked_at"],
                        },
                    )
                except OSError as exc:
                    logger.warning("Failed to write uplink standby file: %s", exc)
                last_standby_write = now_mono

            time.sleep(poll_interval)
    finally:
        # Disconnect local MQTT first, then flush any remaining in-memory fallback items once.
        # Unprocessed sensor_inbox rows remain in SQLite for the next startup.
        if local_mqtt is not None:
            local_mqtt.close()
        if processor is not None:
            processor.drain_memory()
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

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
