"""PC version: automatic restart of the AI process."""

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from recovery_manager.pc_supervisor import AiSupervisor
from system_monitor.health import write_heartbeat
from system_monitor.pc_status import build_pc_status


class FakeProc:
    def __init__(self):
        self.returncode = None
        self.stdin = mock.Mock()

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.hb = Path(self._tmp.name) / "heartbeat.json"
        self.now = 1000.0
        self.procs = []
        self.sup = AiSupervisor(self._start, self.hb, clock=lambda: self.now)
        self.sup.start()

    def _start(self):
        self.procs.append(FakeProc())
        return self.procs[-1]

    def beat(self, **kwargs):
        with mock.patch("system_monitor.health.time.monotonic", return_value=self.now):
            write_heartbeat(self.hb, 10, self.now, "x", **kwargs)

    def run_for(self, sec, beat=False, **kwargs):
        reasons, end = [], self.now + sec
        while self.now < end:
            self.now += 2.0
            if beat:
                self.beat(**{k: v() if callable(v) else v for k, v in kwargs.items()})
            reasons.append(self.sup.step())
        return [r for r in reasons if r]

    def test_healthy_ai_left_alone(self):
        self.assertEqual(self.run_for(600, beat=True), [])
        self.assertEqual(len(self.procs), 1)

    def test_ended_process_restarted(self):
        self.run_for(10, beat=True)
        self.procs[0].returncode = 1
        self.assertEqual(self.run_for(10), ["exited"])
        self.assertEqual(self.sup.status()["count"], 1)
        self.assertFalse(self.hb.exists())  # nothing of the old process is judged again

    def test_stalled_process_killed_and_restarted(self):
        self.run_for(10, beat=True)
        self.assertEqual(self.run_for(28), [])
        self.assertEqual(self.run_for(6), ["loop_stalled"])
        self.assertEqual(self.procs[0].returncode, -9)

    def test_failing_inference_restarted(self):
        since = self.now
        got = self.run_for(40, beat=True, infer_error_since=since, infer_error_last=lambda: self.now)
        self.assertEqual(got[:1], ["inference_failing"])

    def test_start_that_never_reports_restarted(self):
        self.assertEqual(self.run_for(118), [])
        self.assertEqual(self.run_for(6), ["loop_stalled"])

    def test_limit_then_retry(self):
        def crash_loop(sec):
            got, end = [], self.now + sec
            while self.now < end:
                self.procs[-1].returncode = 1
                got += self.run_for(2)
            return got

        self.assertEqual(len(crash_loop(120)), 3)
        self.assertTrue(self.sup.status()["limited"])
        self.assertGreaterEqual(len(crash_loop(600)), 1)

    def test_pc_sleep_is_not_a_stall(self):
        self.run_for(10, beat=True)
        self.now += 3600
        self.assertIsNone(self.sup.step())
        self.assertEqual(self.run_for(60, beat=True), [])

    def test_failed_start_does_not_end_supervision(self):
        self.procs[0].returncode = 1
        with mock.patch.object(self.sup, "_start", side_effect=OSError("no memory")):
            self.assertEqual(self.run_for(8), [])
        self.assertEqual(self.run_for(10), ["exited"])

    def test_limit_shown_on_dashboard(self):
        self.beat()
        out = build_pc_status(
            self.hb.parent, self.hb.parent / "x.db", "pc", 0, False, recovery={**self.sup.status(), "limited": True}
        )
        self.assertIn("ai_restart_limited", out["warnings"])
        self.assertTrue(out["components"]["ai_engine"]["recovery"]["limited"])


class RealProcessTests(unittest.TestCase):
    def test_killed_process_comes_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            sup = AiSupervisor(
                lambda: subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE),
                Path(tmp) / "hb.json",
            )
            with mock.patch("recovery_manager.pc_supervisor.RESTART_DELAY_SEC", 0.0):
                sup.start()
                first = sup.proc
                try:
                    first.kill()
                    first.wait(10)
                    self.assertEqual(sup.step(), "exited")
                    time.sleep(0.2)
                    self.assertTrue(sup.alive)
                finally:
                    sup.proc.kill()
                    sup.proc.wait(10)
                    sup.proc.stdin.close()


if __name__ == "__main__":
    unittest.main()
