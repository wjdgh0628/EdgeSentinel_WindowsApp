import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_engine.camera import CameraManager
from ai_engine.detector import make_detection
from ai_engine.main import build_event_payload
from ai_engine.npu_adapter import NpuDetector
from iot_gateway.mqtt_client import MqttClient


class TestEdgeSentinelResilience(unittest.TestCase):
    def test_camera_open_failure(self):
        cam = CameraManager(device_index=99, reconnect_interval_sec=0.01)
        with patch("ai_engine.camera.cv2.VideoCapture") as mock_vc:
            mock_cap = MagicMock()
            mock_cap.isOpened.return_value = False
            mock_vc.return_value = mock_cap

            self.assertFalse(cam.open())
            ok, frame = cam.read_frame()
            self.assertFalse(ok)
            self.assertIsNone(frame)
            cam.release()

    def test_camera_frame_read_failure_triggers_reconnect(self):
        cam = CameraManager(device_index=0, reconnect_interval_sec=0.01, max_consecutive_failures=2)
        with patch("ai_engine.camera.cv2.VideoCapture") as mock_vc:
            mock_cap = MagicMock()
            mock_cap.isOpened.return_value = True
            mock_cap.read.return_value = (False, None)
            mock_vc.return_value = mock_cap

            self.assertTrue(cam.open())
            ok1, f1 = cam.read_frame()
            self.assertFalse(ok1)
            self.assertIsNone(f1)
            ok2, f2 = cam.read_frame()
            self.assertFalse(ok2)
            self.assertIsNone(f2)
            # open() called initially + once again after 2 consecutive failures
            self.assertGreaterEqual(mock_vc.call_count, 2)
            cam.release()

    def test_camera_context_manager_releases(self):
        with patch("ai_engine.camera.cv2.VideoCapture") as mock_vc:
            mock_cap = MagicMock()
            mock_cap.isOpened.return_value = True
            mock_vc.return_value = mock_cap

            with CameraManager(device_index=0) as cam:
                self.assertTrue(cam.is_opened())
            mock_cap.release.assert_called_once()

    def test_detector_missing_model_and_empty_frame(self):
        with self.assertRaises(FileNotFoundError):
            NpuDetector(model_path="/nonexistent/model/path")

        with patch("ai_engine.npu_adapter.os.path.exists", return_value=True), patch(
            "ai_engine.npu_adapter.YOLO"
        ):
            det = NpuDetector(model_path="/fake/model")
            with self.assertRaises(ValueError):
                det.detect(None)
            with self.assertRaises(ValueError):
                det.detect(np.array([]))
            det.close()

    def test_mqtt_publish_when_disconnected_returns_false(self):
        client = MqttClient(host="localhost", port=1883, client_id="test-disconnected")
        self.assertFalse(client.is_connected)
        self.assertFalse(client.publish_json("edgesentinel/ai/detection", {"ok": True}))
        client.close()

    def test_event_payload_format(self):
        det = make_detection("person", 0.91234, [10.4, 20.6, 100.2, 200.8])
        self.assertEqual(det, {"class_name": "person", "confidence": 0.9123, "bbox": [10, 21, 100, 201]})
        payload = build_event_payload("orangepi-01", [det], 58.456)
        self.assertEqual(payload["device_id"], "orangepi-01")
        self.assertEqual(payload["event_type"], "person_detected")
        self.assertEqual(payload["inference_ms"], 58.46)
        self.assertIn("+09:00", payload["timestamp"])
        self.assertEqual(len(payload["detections"]), 1)


if __name__ == "__main__":
    unittest.main()
