import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iot_gateway import MqttClient, TOPICS


def main() -> None:
    received = []
    done = threading.Event()

    sub = MqttClient(client_id="edgesentinel-verify-sub")
    pub = MqttClient(client_id="edgesentinel-verify-pub")

    try:
        assert sub.connect(), "Subscriber failed to connect"
        assert pub.connect(), "Publisher failed to connect"

        def on_msg(topic: str, payload: str) -> None:
            received.append((topic, json.loads(payload)))
            done.set()

        test_topic = TOPICS["detection"]
        sub.subscribe(test_topic, on_msg)

        sample = {
            "device_id": "orangepi-01",
            "event_type": "mqtt_self_test",
            "detections": [
                {"class_name": "person", "confidence": 0.95, "bbox": [100, 50, 300, 400]}
            ],
        }
        assert pub.publish_json(test_topic, sample), "Publish failed"
        assert done.wait(timeout=5.0), "Timed out waiting for MQTT message"

        topic, payload = received[0]
        assert topic == test_topic
        assert payload["device_id"] == "orangepi-01"
        print("PYTHON_MQTT_OK:", json.dumps({"topic": topic, "payload": payload}, ensure_ascii=False))
    finally:
        pub.close()
        sub.close()


if __name__ == "__main__":
    main()
