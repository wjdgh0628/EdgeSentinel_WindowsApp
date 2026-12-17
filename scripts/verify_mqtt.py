import argparse
import json
import sys
import threading
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from iot_gateway import MqttClient, TOPICS


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Verify EdgeSentinel Python Paho MQTT pub/sub.")
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config" / "config.yaml",
        help="Path to config.yaml",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    with args.config.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    mqtt_cfg = cfg.get("mqtt", {})
    host = mqtt_cfg.get("host", "127.0.0.1")
    port = int(mqtt_cfg.get("port", 1883))
    qos = int(mqtt_cfg.get("qos", 1))
    test_topic = mqtt_cfg.get("detection_topic", TOPICS["detection"])

    received = []
    done = threading.Event()

    sub = MqttClient(host=host, port=port, client_id="edgesentinel-verify-sub", qos=qos)
    pub = MqttClient(host=host, port=port, client_id="edgesentinel-verify-pub", qos=qos)

    try:
        assert sub.connect(timeout=5.0, blocking=False), f"Subscriber failed to connect to {host}:{port}"
        assert pub.connect(timeout=5.0, blocking=False), f"Publisher failed to connect to {host}:{port}"

        def on_msg(topic: str, payload: str) -> None:
            received.append((topic, json.loads(payload)))
            done.set()

        assert sub.subscribe(test_topic, on_msg, qos=qos), "Subscribe ack timed out"

        sample = {
            "device_id": cfg.get("device_id", "orangepi-01"),
            "event_type": "mqtt_self_test",
            "inference_ms": 50.0,
            "detections": [
                {"class_name": "person", "confidence": 0.95, "bbox": [100, 50, 300, 400]}
            ],
        }
        assert pub.publish_json(test_topic, sample, qos=qos), "Publish failed"
        assert done.wait(timeout=5.0), "Timed out waiting for MQTT message"

        topic, payload = received[0]
        assert topic == test_topic
        assert payload["device_id"] == sample["device_id"]
        print("PYTHON_MQTT_OK:", json.dumps({"topic": topic, "qos": qos, "payload": payload}, ensure_ascii=False))
        return 0
    finally:
        pub.close()
        sub.close()


if __name__ == "__main__":
    raise SystemExit(main())
