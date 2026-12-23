"""Sensor part of the PC version: listeners, storage, threshold alerts, and sensors.json."""

import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from iot_gateway.main import SensorInboxProcessor
from iot_gateway.sensor_listener import SensorListener, SensorUsers
from iot_gateway.sensors import SensorIngestor
from iot_gateway.shm import write_json_atomic

logger = logging.getLogger("edgesentinel.sensors")
TICK_SEC = 1.0
TEST_SENSOR_ID = "test-sensor"
DEFAULT_LOCAL_PORT = 1883
DEFAULT_LAN_PORT = 1885


class PcSensorService:
    """Receives sensor messages while running.

    Programs on this PC may send without a password. The LAN port opens only once a sensor has been
    registered, and then requires that sensor's password.
    """

    def __init__(self, repo: Any, cfg: Dict[str, Any], status_dir: Path, users_path: Path, lan_host: str = "0.0.0.0"):
        self.repo = repo
        self.users = SensorUsers(users_path)
        self.local_port = int(cfg.get("local_port", DEFAULT_LOCAL_PORT))
        self.lan_port = int(cfg.get("lan_port", DEFAULT_LAN_PORT))
        self.lan_host = lan_host
        self.status_path = Path(status_dir) / "sensors.json"
        self.ingestor = SensorIngestor(repo, cfg)
        self.processor = SensorInboxProcessor(repo, self.ingestor)
        self._listeners: Dict[str, SensorListener] = {}
        self.errors: Dict[str, str] = {}
        self._lock = threading.Lock()
        self._started_at = time.monotonic()
        self._registered = set(self.users.names())
        self._removed: Set[str] = set()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sensors", daemon=True)

    def start(self) -> None:
        self._open("local")
        self.refresh_lan()
        self._thread.start()

    def _open(self, kind: str) -> None:
        if kind in self._listeners:
            return
        local = kind == "local"
        port = self.local_port if local else self.lan_port
        try:
            self._listeners[kind] = SensorListener(
                "127.0.0.1" if local else self.lan_host, port, self.processor.on_message,
                users=None if local else self.users,
            )
            setattr(self, f"{kind}_port", self._listeners[kind].port)  # differs only for port 0
            if self.errors.pop(kind, None):
                logger.info("Sensor port %d is open again", port)
        except OSError as exc:
            if kind not in self.errors:
                logger.warning("Cannot open sensor port %d: %s", port, exc)
            self.errors[kind] = f"{port} 포트를 다른 프로그램이 사용 중"

    def refresh_lan(self) -> None:
        """Open the LAN port when sensors are registered, close it when none are left."""
        with self._lock:
            if self._stop.is_set():
                return
            names = set(self.users.names())
            self._removed = (self._removed | (self._registered - names)) - names
            self._registered = names
            if names:
                self._open("lan")
            else:
                self.errors.pop("lan", None)
                listener = self._listeners.pop("lan", None)
                if listener is not None:
                    listener.close()

    def lan_open(self) -> bool:
        return "lan" in self._listeners

    def problems(self) -> List[str]:
        return list(self.errors.values())

    def _expected(self, sensor_id: str) -> bool:
        """Whether silence of this sensor is worth a warning: not for the test button's sensor,
        a removed sensor, or an unregistered one that has sent nothing since the app started."""
        if sensor_id == TEST_SENSOR_ID or sensor_id in self._removed:
            return False
        if sensor_id in self._registered:
            return True
        return self.ingestor._sensors[sensor_id]["_last_seen_mono"] >= self._started_at

    def tick(self) -> None:
        self.processor.drain()
        status = self.ingestor.snapshot_status(
            received=self.processor.received,
            queue_dropped=self.processor.queue_dropped,
            inbox_backlog=self.repo.inbox_count(),
        )
        for sensor_id, info in status["sensors"].items():
            if info["stale"] and not self._expected(sensor_id):
                info["stale"] = None
        write_json_atomic(self.status_path, status)

    def _run(self) -> None:
        ticks = 0
        while not self._stop.wait(TICK_SEC):
            ticks += 1
            try:
                self.tick()
                if self.errors and ticks % 10 == 0:  # the port may have become free
                    with self._lock:
                        for kind in list(self.errors):
                            self._open(kind)
            except Exception:
                logger.exception("Sensor processing failed; trying again")

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            listeners, self._listeners = list(self._listeners.values()), {}
        for listener in listeners:
            listener.close()
        if self._thread.ident is not None:
            self._thread.join(timeout=10.0)
        self.processor.drain_memory()


def send_test_reading(port: int, sensor_id: str = TEST_SENSOR_ID, stop: Optional[threading.Event] = None) -> bool:
    """Send 24, 24, 43, 43, 43, 24, 24 C over MQTT, which opens and clears a temperature alert."""
    from datetime import datetime, timedelta, timezone

    from iot_gateway.mqtt_client import MqttClient

    stop = threading.Event() if stop is None else stop
    client = MqttClient(host="127.0.0.1", port=port, client_id="edgesentinel-test-sensor")
    try:
        if not client.connect(timeout=5.0, blocking=False):
            return False
        for value in (24.0, 24.0, 43.0, 43.0, 43.0, 24.0, 24.0):
            info = client.publish_tracked(f"edgesentinel/sensor/{sensor_id}/data", {
                "schema_version": 1, "sensor_id": sensor_id, "type": "temperature", "value": value, "unit": "C",
                "ts": datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="milliseconds"),
            })
            if info is None or stop.wait(1.0):
                return False
        return bool(info.is_published())
    finally:
        client.close()
