import json
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)

TOPICS: Dict[str, str] = {
    "detection": "edgesentinel/ai/detection",
    "event": "edgesentinel/ai/event",
    "metrics": "edgesentinel/system/metrics",
    "health": "edgesentinel/system/health",
    "recovery": "edgesentinel/system/recovery",
    "gateway_status": "edgesentinel/gateway/status",
    "system_status": "edgesentinel/system/status",
}


class MqttClient:
    """Paho MQTT wrapper with initial-connect retry, auto-reconnect, and JSON publishing."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        client_id: str = "edgesentinel-client",
        keepalive: int = 60,
        connect_retry_interval_sec: float = 3.0,
        connect_max_retries: int = 0,
        qos: int = 1,
        will: Optional[Tuple[str, Dict[str, Any]]] = None,
        clean_session: bool = True,
        username: Optional[str] = None,
        password: Optional[str] = None,
        tls: bool = False,
        ca_certs: Optional[str] = None,
        max_inflight: Optional[int] = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.client_id = client_id
        self.keepalive = int(keepalive)
        self.connect_retry_interval_sec = float(connect_retry_interval_sec)
        self.connect_max_retries = int(connect_max_retries)
        self.qos = int(qos)

        self._connected_event = threading.Event()
        self.last_connect_rc = None
        self._subscribed_event = threading.Event()
        self._loop_started = False
        self._last_attempt_ts = 0.0
        self.connect_attempts = 0
        self._subscriptions: List[Tuple[str, int]] = []

        self._client = mqtt.Client(client_id=self.client_id, clean_session=clean_session)
        if username is not None:
            self._client.username_pw_set(username, password)
        if tls:
            self._client.tls_set(ca_certs=ca_certs)
        if max_inflight is not None:
            self._client.max_inflight_messages_set(int(max_inflight))
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.reconnect_delay_set(
            min_delay=max(1, int(self.connect_retry_interval_sec)),
            max_delay=30,
        )
        self.will = will
        if self.will is not None:
            will_topic, will_payload = self.will
            self._client.will_set(
                will_topic,
                json.dumps(will_payload, ensure_ascii=False),
                qos=1,
                retain=True,
            )

    def _on_connect(self, client, userdata, flags, rc) -> None:
        self.last_connect_rc = rc
        if rc == 0:
            self._connected_event.set()
            logger.info("Connected to MQTT broker %s:%s", self.host, self.port)
            for topic, qos in self._subscriptions:
                self._client.subscribe(topic, qos=qos)
        else:
            logger.error("MQTT connection failed with rc=%s", rc)

    def _on_disconnect(self, client, userdata, rc) -> None:
        self._connected_event.clear()
        if rc != 0:
            logger.warning("Unexpected MQTT disconnection (rc=%s); will auto-reconnect", rc)

    def _on_subscribe(self, client, userdata, mid, granted_qos) -> None:
        self._subscribed_event.set()

    @property
    def is_connected(self) -> bool:
        return self._connected_event.is_set()

    def _try_connect_once(self, timeout: float = 5.0) -> bool:
        self.connect_attempts += 1
        self._last_attempt_ts = time.monotonic()
        try:
            self._client.connect(self.host, self.port, self.keepalive)
            if not self._loop_started:
                self._client.loop_start()
                self._loop_started = True
        except Exception as exc:
            logger.error(
                "MQTT initial connect attempt #%d to %s:%s failed: %s",
                self.connect_attempts,
                self.host,
                self.port,
                exc,
            )
            return False

        if not self._connected_event.wait(timeout=timeout):
            logger.error(
                "Timed out waiting for MQTT CONNACK from %s:%s (attempt #%d)",
                self.host,
                self.port,
                self.connect_attempts,
            )
            return False
        return True

    def connect(
        self,
        timeout: float = 5.0,
        blocking: bool = True,
        stop_check: Callable[[], bool] = lambda: False,
    ) -> bool:
        """Connect to MQTT broker, retrying initial connection failures according to policy."""
        if self.is_connected:
            return True

        if not blocking:
            return self._try_connect_once(timeout=timeout)

        attempts = 0
        while not stop_check():
            attempts += 1
            if self._try_connect_once(timeout=timeout):
                return True
            if self.connect_max_retries > 0 and attempts >= self.connect_max_retries:
                logger.error(
                    "Exceeded connect_max_retries=%d for MQTT broker %s:%s",
                    self.connect_max_retries,
                    self.host,
                    self.port,
                )
                return False
            logger.info(
                "Retrying MQTT connection to %s:%s in %.1fs...",
                self.host,
                self.port,
                self.connect_retry_interval_sec,
            )
            time.sleep(self.connect_retry_interval_sec)
        return False

    def ensure_connected(self, timeout: float = 2.0) -> bool:
        """Non-blocking periodic retry helper for pipelines running with continue_without_mqtt."""
        if self.is_connected:
            return True
        if self._loop_started:
            return False
        now = time.monotonic()
        if (now - self._last_attempt_ts) < self.connect_retry_interval_sec:
            return False
        if self.connect_max_retries > 0 and self.connect_attempts >= self.connect_max_retries:
            return False
        return self._try_connect_once(timeout=timeout)

    def publish_json(
        self,
        topic: str,
        payload: Dict[str, Any],
        qos: int = None,
        retain: bool = False,
    ) -> bool:
        """Queue JSON payload to local MQTT client (True = queued locally, not broker ACK)."""
        if not self.is_connected:
            logger.warning("MQTT not connected; skipping publish to %s", topic)
            return False
        effective_qos = self.qos if qos is None else int(qos)
        data = json.dumps(payload, ensure_ascii=False)
        info = self._client.publish(topic, data, qos=effective_qos, retain=retain)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def publish_tracked(self, topic: str, payload: Dict[str, Any]):
        """Return MQTTMessageInfo when queued with QoS 1, or None on failure. Check info.is_published() for PUBACK."""
        if not self.is_connected:
            return None
        info = self._client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=1)
        return info if info.rc == mqtt.MQTT_ERR_SUCCESS else None

    def subscribe(self, topic: str, callback: Callable[[str, str], None], qos: int = None, timeout: float = 5.0) -> bool:
        def _on_message(client, userdata, msg) -> None:
            callback(msg.topic, msg.payload.decode("utf-8", errors="replace"))

        effective_qos = self.qos if qos is None else int(qos)
        entry = (topic, effective_qos)
        if entry not in self._subscriptions:
            self._subscriptions.append(entry)
        self._subscribed_event.clear()
        self._client.on_message = _on_message
        if not self.is_connected:
            return False
        self._client.subscribe(topic, qos=effective_qos)
        return self._subscribed_event.wait(timeout=timeout)

    def close(self) -> None:
        try:
            if self._loop_started:
                self._client.loop_stop()
                self._loop_started = False
            self._client.disconnect()
        except Exception as exc:
            logger.warning("Error closing MQTT client: %s", exc)
        finally:
            self._connected_event.clear()
