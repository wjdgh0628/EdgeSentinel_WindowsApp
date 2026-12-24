"""PC version: temperature and CPU, GPU, NPU, RAM, and SSD use."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from system_monitor import pc_hardware
from system_monitor.pc_hardware import adapter_usage, disk_usage, hottest_celsius
from system_monitor.pc_status import build_pc_status


def engine(pid, luid, eng, kind):
    return f"pid_{pid}_luid_0x00000000_0x{luid}_phys_0_eng_{eng}_engtype_{kind}"


class CalculationTests(unittest.TestCase):
    def test_gpu_is_busiest_engine_and_npu_is_separate(self):
        gpu, npu = adapter_usage([
            (engine(1, "0000AAAA", 0, "3D"), 20.0),
            (engine(2, "0000AAAA", 0, "3D"), 15.0),
            (engine(1, "0000AAAA", 1, "VideoDecode"), 30.0),
            (engine(1, "0000BBBB", 0, "Compute"), 40.0),
            (engine(2, "0000BBBB", 0, "Compute"), 5.5),
            (engine(1, "0000CCCC", 0, "3D"), 0.0),
        ])
        self.assertEqual((gpu, npu), (35.0, 45.5))

    def test_missing_and_excess_values(self):
        self.assertEqual(adapter_usage([]), (None, None))
        self.assertEqual(adapter_usage([("strange", 5.0), (engine(1, "0000AAAA", 0, "3D"), 130.0)]), (100.0, None))

    def test_temperature(self):
        self.assertEqual(hottest_celsius([("TZ00", 3402.0), ("TZ01", 3202.0), ("TZ02", 0.0)]), 67.1)
        self.assertIsNone(hottest_celsius([("TZ00", 0.0)]))
        self.assertIsNone(hottest_celsius([]))

    def test_disks(self):
        def usage(path):
            if path == "E:\\":
                raise OSError("not ready")
            return mock.Mock(total=100 * 1024**3, used=25 * 1024**3)

        out = disk_usage([("_Total", 90.0), ("0 C: D:", 87.0), ("1 E:", 100.0), ("2", 100.0)], usage)
        self.assertEqual([d["number"] for d in out], [0, 1])
        self.assertEqual((out[0]["active_percent"], out[0]["used_gb"], out[0]["used_percent"]), (13.0, 50.0, 25.0))
        self.assertIsNone(out[1]["used_percent"])


class StatusTests(unittest.TestCase):
    def test_in_status_only_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = (Path(tmp), Path(tmp) / "x.db", "windows-pc", 0, True)
            self.assertNotIn("hardware", build_pc_status(*args))
            self.assertEqual(build_pc_status(*args, hardware={"cpu": {}})["hardware"], {"cpu": {}})

    def test_other_systems_have_none(self):
        with mock.patch.object(pc_hardware.sys, "platform", "linux"):
            self.assertIsNone(pc_hardware.open_hardware())


@unittest.skipUnless(sys.platform == "win32", "Windows counters")
class WindowsTests(unittest.TestCase):
    def test_real_values(self):
        hw = pc_hardware.open_hardware()
        self.addCleanup(hw.close)
        time.sleep(1.0)
        out = hw.read()
        json.dumps(out)
        self.assertTrue(0 <= out["cpu"]["percent"] <= 100)
        self.assertTrue(0 < out["ram"]["percent"] <= 100)
        self.assertTrue(any("C:" in d["drives"] for d in out["disks"]))


if __name__ == "__main__":
    unittest.main()
