"""PC version: built-in MQTT sensor listener, accounts, alerts, and status."""

import json
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import paho.mqtt.client as paho
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.settings import BackendSettings
from database.event_repository import EventRepository
from iot_gateway import sensor_listener
from iot_gateway.pc_sensors import PcSensorService, send_test_reading
from iot_gateway.sensor_listener import SensorListener, SensorUsers
from system_monitor.pc_status import build_pc_status

TOPIC = "edgesentinel/sensor/{}/data"


def reading(sid, value=24.0, **extra):
    return json.dumps({"schema_version": 1, "sensor_id": sid, "type": "temperature", "value": value, "unit": "C", **extra})


def wait_until(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


class Client:
    """Real paho client, as used by sensors."""

    def __init__(self, port, user=None, password=None):
        self.rc = None
        self.granted = None
        self.c = paho.Client(client_id="t")
        if user:
            self.c.username_pw_set(user, password)
        self.c.on_connect = lambda c, u, f, rc: setattr(self, "rc", rc)
        self.c.on_subscribe = lambda c, u, mid, granted: setattr(self, "granted", granted)
        self.c.connect("127.0.0.1", port, keepalive=30)
        self.c.loop_start()
        wait_until(lambda: self.rc is not None)

    def send(self, topic, payload, qos=1):
        info = self.c.publish(topic, payload, qos=qos)
        return wait_until(info.is_published)

    def close(self):
        self.c.disconnect()
        self.c.loop_stop()


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.got = []
        patcher = mock.patch.object(sensor_listener, "AUTH_FAIL_DELAY_SEC", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def listen(self, users=None):
        srv = SensorListener("127.0.0.1", 0, lambda t, p: self.got.append((t, p)), users=users)
        self.addCleanup(srv.close)
        return srv

    def client(self, *args):
        c = Client(*args)
        self.addCleanup(c.close)
        return c

    def users(self):
        return SensorUsers(Path(self._tmp.name) / "users.json")

    def raw(self, srv, data):
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5) as s:
            s.sendall(data)
            out = b""
            try:
                while chunk := s.recv(100):
                    out += chunk
            except ConnectionError:
                pass
            return out

    def test_all_qos_levels_delivered_once(self):
        c = self.client(self.listen().port)
        for qos in (0, 1, 2):
            self.assertTrue(c.send("a/b", f"q{qos}", qos))
        self.assertTrue(wait_until(lambda: len(self.got) == 3))
        self.assertEqual([p for _, p in self.got], ["q0", "q1", "q2"])

    def test_large_message_and_subscription_refused(self):
        c = self.client(self.listen().port)
        self.assertTrue(c.send("a", "x" * 5000))
        c.c.subscribe("#")
        self.assertTrue(wait_until(lambda: c.granted is not None))
        self.assertEqual(tuple(c.granted), (0x80,))

    def test_password_required_and_topic_limited(self):
        users = self.users()
        password = users.add("room-1")
        srv = self.listen(users)
        self.assertEqual(self.client(srv.port).rc, 5)
        self.assertEqual(self.client(srv.port, "room-1", "wrong").rc, 5)
        self.assertEqual(self.client(srv.port, "nobody", password).rc, 5)
        c = self.client(srv.port, "room-1", password)
        self.assertEqual(c.rc, 0)
        self.assertTrue(c.send(TOPIC.format("room-2"), "other"))  # acknowledged but dropped
        self.assertTrue(c.send(TOPIC.format("room-1"), "own"))
        self.assertEqual(self.got, [(TOPIC.format("room-1"), "own")])

    def test_removed_sensor_is_cut_off(self):
        users = self.users()
        c = self.client(self.listen(users).port, "s", users.add("s"))
        users.remove("s")
        self.assertFalse(self._sent(c))
        self.assertEqual(self.got, [])

    def _sent(self, c):
        info = c.c.publish(TOPIC.format("s"), "late", qos=1)
        return wait_until(info.is_published, timeout=1.0)

    def test_accounts_kept_as_hash_only(self):
        users = self.users()
        password = users.add("s")
        self.assertNotIn(password, users.path.read_text(encoding="utf-8"))
        self.assertTrue(SensorUsers(users.path).verify("s", password))
        for bad in ("", "a/b", "+", "x" * 33, "a\n", None):
            with self.assertRaises(ValueError):
                users.add(bad)

    def test_bad_traffic_closes_only_that_connection(self):
        srv = self.listen()
        good = self.client(srv.port)
        self.assertEqual(self.raw(srv, b"GET / HTTP/1.1\r\n\r\n"), b"")
        self.assertEqual(self.raw(srv, b"\x10\xff\xff\xff\x7f"), b"")  # announces 256 MB
        mqtt5 = b"\x00\x04MQTT\x05\x02\x00\x3c\x00\x00\x00"
        self.assertEqual(self.raw(srv, bytes([0x10, len(mqtt5)]) + mqtt5), b"\x20\x02\x00\x01")
        self.assertTrue(good.send("a", "still here"))

    def test_silent_connection_times_out(self):
        with mock.patch.object(sensor_listener, "CONNECT_TIMEOUT_SEC", 0.3):
            t0 = time.monotonic()
            self.assertEqual(self.raw(self.listen(), b"\x10"), b"")
            self.assertLess(time.monotonic() - t0, 3.0)

    def test_open_listener_must_be_local(self):
        with self.assertRaises(ValueError):
            SensorListener("0.0.0.0", 0, print)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.cfg = yaml.safe_load((ROOT / "config" / "windows.yaml").read_text(encoding="utf-8"))["sensors"]
        self.cfg.update(local_port=0, lan_port=0)
        self.repo = EventRepository(self.dir / "x.db")

    def service(self):
        s = PcSensorService(self.repo, self.cfg, self.dir, self.dir / "users.json", lan_host="127.0.0.1")
        self.addCleanup(s.close)
        s.start()
        return s

    def status(self):
        return json.loads((self.dir / "sensors.json").read_text(encoding="utf-8"))

    def test_test_button_opens_and_clears_alert(self):
        s = self.service()
        self.assertTrue(send_test_reading(s.local_port))
        self.assertTrue(wait_until(lambda: len(self.repo.recent()) == 2))
        self.assertEqual({e.event_type for e in self.repo.recent()}, {"sensor_alert", "sensor_alert_cleared"})
        self.assertTrue(wait_until(lambda: self.status()["stats"]["saved"] == 7))
        self.assertFalse(self.status()["sensors"]["test-sensor"]["stale"])

    def test_lan_port_follows_registration(self):
        s = self.service()
        self.assertFalse(s.lan_open())
        password = s.users.add("room-1")
        s.refresh_lan()
        self.assertTrue(s.lan_open())
        c = Client(s.lan_port, "room-1", password)
        self.addCleanup(c.close)
        self.assertTrue(c.send(TOPIC.format("room-1"), reading("room-1", 21.5)))
        self.assertTrue(wait_until(lambda: (self.dir / "sensors.json").exists() and "room-1" in self.status()["sensors"]))
        s.users.remove("room-1")
        s.refresh_lan()
        self.assertFalse(s.lan_open())

    def test_busy_port_reported_and_retried(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            self.cfg["local_port"] = other.getsockname()[1]
            s = self.service()
            self.assertEqual(len(s.problems()), 1)
        with s._lock:
            s._open("local")
        self.assertEqual(s.problems(), [])

    def test_unprocessed_messages_survive_restart(self):
        first = PcSensorService(self.repo, self.cfg, self.dir, self.dir / "users.json")
        first.processor.on_message(TOPIC.format("s"), reading("s"))  # stored, app ends before processing
        second = PcSensorService(self.repo, self.cfg, self.dir, self.dir / "users.json")
        second.tick()
        self.assertEqual(self.status()["sensors"]["s"]["value"], 24.0)

    def test_dashboard_status(self):
        s = self.service()
        s.processor.on_message(TOPIC.format("s"), reading("s"))
        s.tick()
        kw = dict(status_dir=self.dir, db_path=self.dir / "x.db", device_id="pc", camera_index=0, ai_alive=True)
        out = build_pc_status(**kw, sensors_enabled=True)
        self.assertEqual((out["components"]["sensors"]["status"], out["components"]["sensors"]["count"]), ("ok", 1))
        out = build_pc_status(**kw, sensors_enabled=True, sensor_problems=["1883 busy"])
        self.assertEqual((out["components"]["sensors"]["status"], out["components"]["sensors"]["reason"]), ("error", "1883 busy"))
        out = build_pc_status(**kw)
        self.assertEqual(out["components"]["sensors"], {"status": "disabled"})


class TestSilentSensors(unittest.TestCase):
    def test_only_expected_sensors_count_as_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = PcSensorService(EventRepository(Path(tmp) / "t.db"), {}, Path(tmp), Path(tmp) / "users.json")
            now = svc._started_at
            svc.ingestor._sensors = {
                k: {"_last_seen_mono": now + d}
                for k, d in {"test-sensor": 1, "old": -99, "local": 1, "known": -99, "gone": 1}.items()
            }
            svc._registered, svc._removed = {"known"}, {"gone"}
            self.assertEqual([k for k in svc.ingestor._sensors if svc._expected(k)], ["local", "known"])

    def test_silent_test_sensor_is_unknown_not_ok(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Path(tmp) / "t.db"
            svc = PcSensorService(EventRepository(db), {"stale_sec": 0.2, "allowed_types": {"temperature": {"unit": "C", "min": -40, "max": 125}}}, Path(tmp), Path(tmp) / "users.json")
            svc.processor.on_message(TOPIC.format("test-sensor"), reading("test-sensor"))
            svc.tick()
            time.sleep(0.4)
            svc.tick()
            client = TestClient(create_app(BackendSettings(root=Path(tmp), db_path=db, snapshot_dir=Path(tmp), shm_dir=Path(tmp))))
            self.assertIsNone(client.get("/api/sensors").json()["items"][0]["stale"])


if __name__ == "__main__":
    unittest.main()
