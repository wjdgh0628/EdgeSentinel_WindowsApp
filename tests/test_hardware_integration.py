import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_engine.camera import CameraManager
from ai_engine.main import build_event_payload
from ai_engine.npu_adapter import NpuDetector
from database.event_repository import EventRepository
from event_manager.event_filter import EventFilter
from event_manager.event_manager import EventManager
from event_manager.publisher import EventPublisher
from event_manager.snapshot_manager import SnapshotManager
from iot_gateway.mqtt_client import MqttClient


class TestHardwareIntegration(unittest.TestCase):
    """Real-hardware integration test for Orange Pi 5 Plus + USB Camera + DX-M1 + Mosquitto."""

    @classmethod
    def setUpClass(cls):
        cfg_path = PROJECT_ROOT / "config" / "config.yaml"
        with cfg_path.open("r", encoding="utf-8") as f:
            cls.cfg = yaml.safe_load(f)

    def test_camera_dxm1_yolo26n_and_mqtt_end_to_end(self):
        cam_cfg = self.cfg["camera"]
        det_cfg = self.cfg["detector"]
        mqtt_cfg = self.cfg["mqtt"]

        with CameraManager(
            device_index=cam_cfg["device_index"],
            width=cam_cfg["width"],
            height=cam_cfg["height"],
            fourcc=cam_cfg["fourcc"],
            fps=cam_cfg["fps"],
        ) as cam:
            self.assertTrue(cam.is_opened(), "USB camera failed to open")
            ok, frame = cam.read_frame()
            self.assertTrue(ok and frame is not None, "Failed to read live frame")
            stats = cam.get_stats()
            self.assertEqual(stats["actual"]["width"], cam_cfg["width"])
            self.assertEqual(stats["actual"]["height"], cam_cfg["height"])
            self.assertIsNotNone(stats["last_frame_timestamp"])

        detector = NpuDetector(
            model_path=det_cfg["model_path"],
            conf_threshold=det_cfg["confidence"],
            image_size=det_cfg["image_size"],
        )
        try:
            _ = detector.detect(frame)
            detections = detector.detect(frame)
            backend_info = detector.get_backend_info()
            self.assertTrue(backend_info["using_dx_m1_npu"], f"DX-M1 NPU not verified: {backend_info}")
            self.assertFalse(backend_info["cpu_fallback"])
            self.assertEqual(backend_info["format"], "deepx")
            self.assertIn("DeepXBackend", backend_info["backend"])
            self.assertIn("dx_engine", backend_info["engine"])
        finally:
            detector.close()

        topic = mqtt_cfg["detection_topic"]
        qos = mqtt_cfg.get("qos", 1)
        received = []
        done = threading.Event()

        sub = MqttClient(host=mqtt_cfg["host"], port=mqtt_cfg["port"], client_id="hw-test-sub", qos=qos)
        pub = MqttClient(host=mqtt_cfg["host"], port=mqtt_cfg["port"], client_id="hw-test-pub", qos=qos)
        try:
            self.assertTrue(sub.connect(timeout=5.0, blocking=False))
            self.assertTrue(pub.connect(timeout=5.0, blocking=False))
            self.assertTrue(sub.subscribe(topic, lambda t, p: (received.append((t, json.loads(p))), done.set()), qos=qos))

            payload = build_event_payload(self.cfg["device_id"], detections, detector.last_inference_ms)
            self.assertTrue(pub.publish_json(topic, payload, qos=qos))
            self.assertTrue(done.wait(timeout=5.0), "Timed out waiting for live MQTT event")

            rx_topic, rx_payload = received[0]
            self.assertEqual(rx_topic, topic)
            self.assertEqual(rx_payload["device_id"], self.cfg["device_id"])
            self.assertIn("inference_ms", rx_payload)
            self.assertIsInstance(rx_payload["detections"], list)
        finally:
            pub.close()
            sub.close()

    def test_event_is_persisted_and_published(self):
        cam_cfg = self.cfg["camera"]
        det_cfg = self.cfg["detector"]
        mqtt_cfg = self.cfg["mqtt"]
        ev_cfg = self.cfg.get("events", {})

        detector = NpuDetector(det_cfg["model_path"], det_cfg["confidence"], det_cfg["image_size"])
        events = []
        frame = None
        manager = EventManager(
            cam_cfg.get("id", "cam-01"),
            EventFilter(),
            min_confidence=ev_cfg.get("min_confidence", 0.5),
            classes=ev_cfg.get("classes"),
        )
        try:
            with CameraManager(
                device_index=cam_cfg["device_index"],
                width=cam_cfg["width"],
                height=cam_cfg["height"],
                fourcc=cam_cfg["fourcc"],
                fps=cam_cfg["fps"],
            ) as cam:
                for _ in range(30):
                    ok, f = cam.read_frame()
                    if ok and f is not None:
                        frame = f
                        events = manager.process(detector.detect(frame), detector.last_inference_ms)
                    if events:
                        break
        finally:
            detector.close()

        self.assertTrue(events, "No target event detected in live camera frames")
        event = events[0]
        topic = ev_cfg.get("topic", "edgesentinel/ai/event")

        with tempfile.TemporaryDirectory() as tmp:
            event.snapshot_path = SnapshotManager(tmp).save(frame, event.event_id, event.captured_at)
            self.assertIsNotNone(event.snapshot_path)
            self.assertTrue((Path(tmp) / event.snapshot_path).is_file())

            repo = EventRepository(Path(tmp) / "t.db")
            self.assertTrue(repo.save(event))
            self.assertEqual(repo.get(event.event_id), event)

            received = []
            done = threading.Event()
            sub = MqttClient(host=mqtt_cfg["host"], port=mqtt_cfg["port"], client_id="hw-ev-sub", qos=1)
            pub_client = MqttClient(host=mqtt_cfg["host"], port=mqtt_cfg["port"], client_id="hw-ev-pub", qos=1)
            try:
                self.assertTrue(sub.connect(timeout=5.0, blocking=False))
                self.assertTrue(pub_client.connect(timeout=5.0, blocking=False))
                self.assertTrue(
                    sub.subscribe(topic, lambda t, p: (received.append((t, json.loads(p))), done.set()), qos=1)
                )

                publisher = EventPublisher(pub_client, repo, topic, self.cfg["device_id"])
                publisher.send(event)
                self.assertTrue(done.wait(timeout=5.0), "Timed out waiting for event MQTT message")
                for _ in range(20):
                    publisher.poll()
                    if publisher.confirmed_count >= 1:
                        break
                    time.sleep(0.05)

                self.assertEqual(publisher.confirmed_count, 1)
                self.assertEqual(repo.unpublished(), [])
                rx_topic, rx_payload = received[0]
                self.assertEqual(rx_topic, topic)
                self.assertEqual(rx_payload["event_id"], event.event_id)
                self.assertEqual(rx_payload["schema_version"], 1)
                self.assertEqual(rx_payload["snapshot_path"], event.snapshot_path)
            finally:
                pub_client.close()
                sub.close()


if __name__ == "__main__":
    unittest.main()
