"""PC version: status builder, camera selection, path handling, and Windows-safe file replacement."""

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from ai_engine.camera import CameraManager
from ai_engine import main as ai_main
from ai_engine.main import resolve_project_path
from backend.app import create_app
from backend.settings import load_settings
from scripts import run_windows, windows_app
from system_monitor import fileutil
from system_monitor.config_check import validate_config
from system_monitor.health import write_heartbeat
from system_monitor.pc_status import build_pc_status


class CameraApiTests(unittest.TestCase):
    def _opened_with(self, **kwargs):
        with mock.patch("ai_engine.camera.cv2.VideoCapture") as cap:
            cap.return_value.isOpened.return_value = False
            CameraManager(device_index=1, **kwargs).open()
        return cap.call_args.args

    def test_default_stays_v4l2(self):
        self.assertEqual(self._opened_with(), (1, cv2.CAP_V4L2))

    def test_windows_apis(self):
        self.assertEqual(self._opened_with(api="dshow"), (1, cv2.CAP_DSHOW))
        self.assertEqual(self._opened_with(api="MSMF"), (1, cv2.CAP_MSMF))

    def test_flip_only_when_set(self):
        frame = np.zeros((2, 4, 3), np.uint8)
        frame[:, 0] = 255
        for flip, column in ((False, 0), (True, 3)):
            with mock.patch("ai_engine.camera.cv2.VideoCapture") as cap:
                cap.return_value.get.return_value = 30.0
                cap.return_value.read.return_value = (True, frame)
                ok, out = CameraManager(flip_horizontal=flip).read_frame()
            self.assertTrue(ok)
            self.assertEqual(int(out[0, :, 0].argmax()), column)

    def test_unknown_api_rejected(self):
        with self.assertRaises(ValueError):
            CameraManager(api="nope")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.device = yaml.safe_load((ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        self.pc = yaml.safe_load((ROOT / "config" / "windows.yaml").read_text(encoding="utf-8"))

    def test_windows_config_valid_and_local_only(self):
        self.assertEqual(validate_config(self.pc), [])
        self.assertEqual(self.pc["backend"]["host"], "127.0.0.1")
        self.assertFalse(self.pc["detector"]["require_npu"])
        for section in ("mqtt", "uplink"):
            self.assertFalse(self.pc[section]["enabled"])

    def test_bad_camera_api_reported(self):
        self.pc["camera"]["api"] = "usb"
        self.assertTrue(any("camera.api" in e for e in validate_config(self.pc)))

    def test_bad_sensor_ports_and_recovery_reported(self):
        self.pc["sensors"].update(local_port=1885, lan_port=1885)
        self.pc["recovery"]["enabled"] = "yes"
        text = " ".join(validate_config(self.pc))
        self.assertIn("must differ", text)
        self.assertIn("recovery.enabled", text)

    def test_device_config_paths_unchanged(self):
        self.assertNotIn("api", self.device["camera"])
        self.assertEqual(self.device["backend"]["shm_dir"], "/dev/shm/edgesentinel")
        self.assertTrue(self.device["detector"]["require_npu"])

    def test_relative_paths_use_project_folder(self):
        self.assertEqual(resolve_project_path("data/run"), ROOT / "data" / "run")
        absolute = Path(tempfile.gettempdir()).resolve()
        self.assertEqual(resolve_project_path(absolute), absolute)

    def test_launcher_refuses_lan_host(self):
        self.pc["backend"]["host"] = "0.0.0.0"
        self.pc["backend"]["token_env"] = "X"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.yaml"
            path.write_text(yaml.safe_dump(self.pc), encoding="utf-8")
            with self.assertRaises(run_windows.LaunchError):
                run_windows.load_config(path)


class PcStatusTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _status(self, alive=True, **kwargs):
        disk = mock.Mock(used=10, total=100)
        with mock.patch("system_monitor.pc_status.shutil.disk_usage", return_value=disk):
            return build_pc_status(self.dir, self.dir / "x.db", "windows-pc", 0, alive, **kwargs)

    def _beat(self, frames, age=0.0, phase="running"):
        write_heartbeat(self.dir / "heartbeat.json", frames, time.monotonic() - age, "abc", phase=phase)

    def test_running(self):
        self._beat(100)
        out = self._status()
        self.assertEqual((out["overall"], out["profile"], out["warnings"]), ("ok", "pc", []))
        self.assertEqual(out["components"]["camera"]["status"], "ok")
        for name in ("mqtt", "uplink", "sensors", "services"):
            self.assertEqual(out["components"][name], {"status": "disabled"})

    def test_starting_until_first_frame(self):
        self.assertEqual(self._status()["overall"], "starting")
        self._beat(0)
        self.assertEqual(self._status()["overall"], "starting")
        self._beat(0, age=60)
        self.assertEqual(self._status()["overall"], "degraded")

    def test_webcam_stops(self):
        self._beat(100, age=15)
        out = self._status()
        self.assertEqual((out["overall"], out["components"]["camera"]["status"]), ("degraded", "degraded"))

    def test_ai_stopped(self):
        self._beat(100)
        out = self._status(alive=False)
        self.assertEqual((out["overall"], out["components"]["ai_engine"]["status"]), ("error", "error"))

    def test_served_by_backend(self):
        from fastapi.testclient import TestClient

        self._beat(5)
        (self.dir / "system_status.json").write_text(json.dumps(self._status()), encoding="utf-8")
        settings = load_settings(ROOT / "config" / "windows.yaml", self.dir)
        settings.shm_dir = self.dir
        data = TestClient(create_app(settings)).get("/api/status").json()
        self.assertEqual((data["profile"], data["served_from"]), ("pc", "system_status"))


class ReplaceFileTests(unittest.TestCase):
    def test_retries_while_reader_holds_file(self):
        calls = []

        def flaky(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")

        with mock.patch.object(fileutil, "os", mock.Mock(replace=flaky)) as fake:
            fake.name = "nt"
            fileutil.replace_file("a", "b")
        self.assertEqual(len(calls), 3)

    def test_other_systems_do_not_retry(self):
        with mock.patch.object(fileutil, "os", mock.Mock(replace=mock.Mock(side_effect=PermissionError))) as fake:
            fake.name = "posix"
            with self.assertRaises(PermissionError):
                fileutil.replace_file("a", "b")
            self.assertEqual(fake.replace.call_count, 1)

    def test_replace_under_constant_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst, src = Path(tmp) / "f", Path(tmp) / "f.tmp"
            dst.write_bytes(b"0")
            stop = threading.Event()

            def read():
                while not stop.is_set():
                    try:
                        dst.read_bytes()
                    except PermissionError:
                        pass
                    time.sleep(0.001)

            reader = threading.Thread(target=read)
            reader.start()
            try:
                for i in range(200):
                    src.write_bytes(str(i).encode())
                    fileutil.replace_file(src, dst)
            finally:
                stop.set()
                reader.join()
            self.assertEqual(dst.read_bytes(), b"199")


class StdinWatchTests(unittest.TestCase):
    def test_ai_side_notices_closed_stdin(self):
        code = (
            "import threading\nfrom ai_engine.main import watch_stdin_close\n"
            "e = threading.Event()\nwatch_stdin_close(e.set)\nprint('up', flush=True)\n"
            "raise SystemExit(0 if e.wait(20) else 1)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), b"up")
            self.assertIsNone(proc.poll())
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=20), 0)
        finally:
            proc.kill()
            proc.stdout.close()


class DesktopAppTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_data_folder(self):
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.dir)}):
            windows_app.os.environ.pop("EDGESENTINEL_DATA_DIR", None)
            self.assertEqual(windows_app.data_dir(), ROOT)
            with mock.patch.object(sys, "frozen", True, create=True):
                self.assertEqual(windows_app.data_dir(), self.dir / "EdgeSentinel")

    def test_settings_created_once_and_kept(self):
        path = windows_app.ensure_settings(self.dir / "new")
        self.assertEqual(path.read_bytes(), (ROOT / "config" / "windows.yaml").read_bytes())
        path.write_text("changed", encoding="utf-8")
        self.assertEqual(windows_app.ensure_settings(self.dir / "new").read_text(encoding="utf-8"), "changed")

    def test_unedited_old_settings_replaced(self):
        target = self.dir / "settings.yaml"
        target.write_bytes(b"old")
        digest = windows_app.hashlib.sha256(b"old").hexdigest()
        with mock.patch.object(windows_app, "OLD_SETTINGS_SHA256", {digest}):
            windows_app.ensure_settings(self.dir)
        self.assertEqual(target.read_bytes(), (ROOT / "config" / "windows.yaml").read_bytes())

    def test_message_page_escapes_text(self):
        self.assertIn("&lt;b&gt;", windows_app.page("t", "<b>"))

    def test_shipped_model_used_until_user_adds_one(self):
        code, data = self.dir / "code", self.dir / "data"
        for root in (code, data):
            root.mkdir()
        (code / "m.pt").write_bytes(b"x")
        with mock.patch.object(ai_main, "CODE_ROOT", code), mock.patch.object(
            ai_main, "resolve_project_path", lambda raw, root=data: root / raw
        ):
            self.assertEqual(ai_main.resolve_model_path("m.pt"), code / "m.pt")
            (data / "m.pt").write_bytes(b"y")
            self.assertEqual(ai_main.resolve_model_path("m.pt"), data / "m.pt")

    def test_packaged_app_starts_itself_for_ai(self):
        for frozen, expected in ((True, ["--ai-engine"]), (False, ["-m", "scripts.windows_app", "--ai-engine"])):
            with mock.patch.object(sys, "frozen", frozen, create=True), mock.patch.object(
                run_windows.subprocess, "Popen"
            ) as popen:
                run_windows.start_ai(Path("c.yaml"), None)
            self.assertEqual(popen.call_args.args[0][1:1 + len(expected)], expected)
            self.assertEqual(popen.call_args.kwargs["env"]["YOLO_OFFLINE"], "true")


if __name__ == "__main__":
    unittest.main()
