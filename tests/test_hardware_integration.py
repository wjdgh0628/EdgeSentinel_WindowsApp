import json
import sys
import threading
import unittest
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_engine.camera import CameraManager
from ai_engine.main import build_event_payload
from ai_engine.npu_adapter import NpuDetector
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

        # 1. Capture real frame from USB camera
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

        # 2. Run YOLO26n inference on DX-M1 NPU
        detector = NpuDetector(
            model_path=det_cfg["model_path"],
            conf_threshold=det_cfg["confidence"],
            image_size=det_cfg["image_size"],
        )
        try:
            _ = detector.detect(frame)  # warmup
            detections = detector.detect(frame)
            backend_info = detector.get_backend_info()
            self.assertTrue(backend_info["using_dx_m1_npu"], f"DX-M1 NPU not verified: {backend_info}")
            self.assertFalse(backend_info["cpu_fallback"])
            self.assertEqual(backend_info["format"], "deepx")
            self.assertIn("DeepXBackend", backend_info["backend"])
            self.assertIn("dx_engine", backend_info["engine"])
        finally:
            detector.close()

        # 3. Publish detection JSON to local Mosquitto broker and verify receipt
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


if __name__ == "__main__":
    unittest.main()
