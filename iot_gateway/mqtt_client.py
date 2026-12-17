import json
import logging
import threading
from typing import Any, Callable, Dict

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)

TOPICS: Dict[str, str] = {
    "detection": "edgesentinel/ai/detection",
    "event": "edgesentinel/ai/event",
    "metrics": "edgesentinel/system/metrics",
    "health": "edgesentinel/system/health",
    "recovery": "edgesentinel/system/recovery",
    "gateway_status": "edgesentinel/gateway/status",
}


class MqttClient:
    """Thin Paho MQTT wrapper with auto-reconnect and JSON publishing."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 1883,
        client_id: str = "edgesentinel-client",
        keepalive: int = 60,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.client_id = client_id
        self.keepalive = int(keepalive)

        self._connected_event = threading.Event()
        self._subscribed_event = threading.Event()
        self._client = mqtt.Client(client_id=self.client_id)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)

    def _on_connect(self, client, userdata, flags, rc) -> None:
        if rc == 0:
            self._connected_event.set()
            logger.info("Connected to MQTT broker %s:%s", self.host, self.port)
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

    def connect(self, timeout: float = 5.0) -> bool:
        self._client.connect(self.host, self.port, self.keepalive)
        self._client.loop_start()
        if not self._connected_event.wait(timeout=timeout):
            logger.error("Timed out waiting for MQTT broker %s:%s", self.host, self.port)
            return False
        return True

    def publish_json(self, topic: str, payload: Dict[str, Any], qos: int = 0, retain: bool = False) -> bool:
        if not self.is_connected:
            logger.warning("MQTT not connected; skipping publish to %s", topic)
            return False
        data = json.dumps(payload, ensure_ascii=False)
        info = self._client.publish(topic, data, qos=qos, retain=retain)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def subscribe(self, topic: str, callback: Callable[[str, str], None], qos: int = 0, timeout: float = 5.0) -> bool:
        def _on_message(client, userdata, msg) -> None:
            callback(msg.topic, msg.payload.decode("utf-8", errors="replace"))

        self._subscribed_event.clear()
        self._client.on_message = _on_message
        self._client.subscribe(topic, qos=qos)
        return self._subscribed_event.wait(timeout=timeout)

    def close(self) -> None:
        try:
            self._client.loop_stop()
            self._client.disconnect()
        except Exception as exc:
            logger.warning("Error closing MQTT client: %s", exc)
        finally:
            self._connected_event.clear()
