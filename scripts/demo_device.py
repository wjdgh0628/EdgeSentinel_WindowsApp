#!/usr/bin/env python3
"""Live recovery demo on the device: kill or freeze the AI process, or send a sensor spike, and time what follows."""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.db import connect_ro
from system_monitor.health import read_heartbeat
from system_monitor.system_status import ServiceChecker, build_system_status, read_shm_sources

KST = timezone(timedelta(hours=9))
CONFIG = ROOT / "config" / "config.yaml"
SHM_DIR = Path("/dev/shm/edgesentinel")
UNITS = tuple(f"edgesentinel-{n}" for n in ("ai", "monitor", "recovery", "gateway", "backend"))
TIMEOUTS = {"kill": 60.0, "stall": 150.0, "sensor": 60.0}
POLL_SEC = 0.2
SIM_ARGS = "--count 8 --interval 1 --spike-at 3 --spike-count 4 --spike-value 43".split()

LIMITS = (
    "재시작 제한: Recovery Manager는 10분에 3회, systemd는 10분에 5회까지만 AI를 다시 살립니다. "
    "kill과 stall을 짧은 간격으로 되풀이하지 마세요. 제한을 넘으면 AI가 멈춘 채로 남습니다."
)
PLANS = {
    "kill": "AI 프로세스에 SIGKILL을 보내고, systemd가 새 프로세스를 띄워 프레임이 다시 늘 때까지 잽니다(최대 60초).",
    "stall": "AI 프로세스에 SIGSTOP을 보내 멈춘 상황을 만들고, Recovery Manager가 약 30초 뒤 강제 종료해 "
    "새 프로세스가 뜰 때까지 잽니다(최대 150초). 실패하거나 중단하면 SIGCONT로 되돌립니다.",
}


class PrecheckError(Exception):
    """The device is not in a state where the demo may start (exit code 2)."""


class SceneError(Exception):
    """The scene started but did not reach its success condition (exit code 1)."""


def main_pid(unit: str) -> int:
    try:
        out = subprocess.run(
            ["systemctl", "show", "-p", "MainPID", "--value", unit],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout
        return int(out.strip() or 0)
    except (subprocess.SubprocessError, OSError, ValueError):
        return 0


def process_start(pid: int) -> Optional[str]:
    """Kernel start time of a live process; tells a process from a later one that reuses its PID."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] in ("Z", "X") else fields[19]


def recovery_kill_enabled() -> bool:
    try:
        raw = Path(f"/proc/{main_pid('edgesentinel-recovery')}/cmdline").read_bytes()
    except OSError:
        return False
    return b"--enable-kill" in raw.split(b"\0")


def device_problems() -> List[str]:
    services = ServiceChecker(interval_sec=0.0).check() or {}
    problems = [f"{u}: {services.get(u, 'unknown')}" for u in UNITS if services.get(u) != "active"]
    status = build_system_status(read_shm_sources(SHM_DIR), services, datetime.now(KST), "demo")
    ai = status["components"]["ai_engine"].get("status")
    if ai != "ok":
        problems.append(f"ai_engine: {ai}")
    return problems


def count_sensor_events(sensor_id: str) -> Dict[str, int]:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    with connect_ro(ROOT / cfg["storage"]["db_path"]) as conn:
        rows = conn.execute(
            "SELECT event_type, COUNT(*) FROM events WHERE source = 'sensor' AND camera_id = ? GROUP BY event_type",
            (sensor_id,),
        ).fetchall()
    return {r[0]: r[1] for r in rows}


def start_simulator(sensor_id: str) -> Any:
    return subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "sim_sensor.py"), "--sensor-id", sensor_id, *SIM_ARGS],
        stdout=subprocess.DEVNULL,
    )


class Timer:
    """Records and prints seconds since the scene started."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._t0 = clock()
        self.steps: Dict[str, float] = {}

    def elapsed(self) -> float:
        return self._clock() - self._t0

    def mark(self, key: str, text: str) -> None:
        self.steps[key] = round(self.elapsed(), 1)
        print(f"  {self.steps[key]:6.1f}초  {text}", flush=True)


def find_target(
    read_hb: Callable[[], Optional[Dict[str, Any]]],
    get_pid: Callable[[str], int],
    get_start: Callable[[int], Optional[str]],
) -> Tuple[int, str, str]:
    """Return (pid, instance_id, start time) only if systemd and the heartbeat name the same live process."""
    hb = read_hb() or {}
    pid = get_pid("edgesentinel-ai")
    start = get_start(pid) if pid > 0 else None
    if pid <= 0 or hb.get("pid") != pid or not hb.get("instance_id") or start is None:
        raise PrecheckError(f"AI 프로세스를 확정할 수 없습니다(systemd PID {pid}, heartbeat PID {hb.get('pid')}).")
    return pid, hb["instance_id"], start


def run_recovery_scene(
    scene: str,
    result: Dict[str, Any],
    kill_fn: Callable[[int, int], None] = os.kill,
    read_hb: Callable[[], Optional[Dict[str, Any]]] = lambda: read_heartbeat(SHM_DIR / "heartbeat.json"),
    get_pid: Callable[[str], int] = main_pid,
    get_start: Callable[[int], Optional[str]] = process_start,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    pid, instance_id, start = find_target(read_hb, get_pid, get_start)
    result["before"] = {"pid": pid, "instance_id": instance_id}
    sig = signal.SIGKILL if scene == "kill" else signal.SIGSTOP
    timer = Timer(clock)
    result["steps"] = timer.steps
    done = False
    try:
        kill_fn(pid, sig)
        timer.mark("signal_sent", f"{sig.name} 보냄 (pid {pid}, instance {instance_id})")
        first_frames = None
        while timer.elapsed() < TIMEOUTS[scene]:
            if "old_exited" not in timer.steps and get_start(pid) != start:
                timer.mark("old_exited", "이전 프로세스 종료")
            hb = read_hb() or {}
            if hb.get("instance_id") not in (None, instance_id) and hb.get("pid") != pid:
                if "new_instance" not in timer.steps:
                    result["after"] = {"pid": hb["pid"], "instance_id": hb["instance_id"]}
                    timer.mark("new_instance", f"새 프로세스 (pid {hb['pid']}, instance {hb['instance_id']})")
                if hb.get("phase") == "running":
                    if first_frames is None:
                        first_frames = hb.get("frames", 0)
                    elif hb.get("frames", 0) > first_frames:
                        timer.mark("frames_increasing", f"프레임 증가 ({first_frames} → {hb['frames']})")
                        done = True
                        return
            sleep(POLL_SEC)
        raise SceneError(f"{TIMEOUTS[scene]:.0f}초 안에 복구되지 않았습니다.")
    finally:
        # Never leave the original process frozen, whatever ended the wait.
        if scene == "stall" and not done and get_start(pid) == start:
            kill_fn(pid, signal.SIGCONT)
            result["sigcont_sent"] = True
            print("  멈춰 둔 프로세스에 SIGCONT를 보내 되돌렸습니다.", file=sys.stderr)


def run_sensor_scene(
    result: Dict[str, Any],
    start_sim: Callable[[str], Any] = start_simulator,
    count_events: Callable[[str], Dict[str, int]] = count_sensor_events,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    sensor_id = "demo-" + datetime.now(KST).strftime("%Y%m%d-%H%M%S")
    result["sensor_id"] = sensor_id
    timer = Timer(clock)
    result["steps"] = timer.steps
    sim = start_sim(sensor_id)
    try:
        timer.mark("sim_started", f"센서 {sensor_id} 전송 시작 (정상 2 → 43°C 4 → 정상 2)")
        labels = {"sensor_alert": "센서 알림", "sensor_alert_cleared": "센서 알림 해제"}
        while timer.elapsed() < TIMEOUTS["sensor"]:
            code = sim.poll()  # read before the DB so the last count covers every message sent
            counts = count_events(sensor_id)
            result["events"] = counts
            for key, label in labels.items():
                if counts.get(key) and key not in timer.steps:
                    timer.mark(key, label)
            if code not in (None, 0):
                raise SceneError(f"sim_sensor.py가 종료 코드 {code}로 끝났습니다.")
            if code == 0 and all(counts.get(k) for k in labels):
                timer.mark("sim_done", "전송 완료")
                if any(counts[k] != 1 for k in labels):
                    raise SceneError(f"알림과 해제가 1건씩이어야 하는데 {counts}입니다.")
                return
            sleep(POLL_SEC)
        raise SceneError(f"60초 안에 알림과 해제가 1건씩 기록되지 않았습니다: {result['events']}")
    finally:
        if sim.poll() is None:
            sim.terminate()


def _interrupt(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="실기기 복구 시연. orangepi 사용자로 sudo 없이 실행합니다.",
        epilog=LIMITS + " 종료 코드: 0 성공, 1 실패, 2 시작 조건이 안 맞아 아무것도 하지 않음.",
    )
    p.add_argument("scene", choices=("kill", "stall", "sensor"), help="강제 종료 / 멈춤 / 센서 알림")
    p.add_argument("--yes", action="store_true", help="kill, stall을 실제로 실행(없으면 할 일만 출력)")
    p.add_argument("--json", type=Path, metavar="PATH", help="마지막 한 줄 JSON 요약을 파일로도 저장")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.scene in PLANS and not args.yes:
        print(f"{PLANS[args.scene]}\n{LIMITS}\n실행하려면 --yes를 붙이세요. 지금은 아무것도 하지 않았습니다.")
        return 0

    result: Dict[str, Any] = {"scene": args.scene, "ok": False}
    result["started_at"] = datetime.now(KST).isoformat(timespec="seconds")
    code = 1
    try:
        problems = device_problems()
        if args.scene == "stall" and not recovery_kill_enabled():
            problems.append("edgesentinel-recovery가 --enable-kill로 실행 중이 아님")
        if problems:
            raise PrecheckError("시작 조건이 맞지 않습니다: " + ", ".join(problems))
        # A dropped SSH session must run the same clean-up as Ctrl+C.
        for sig in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, _interrupt)
        if args.scene == "sensor":
            run_sensor_scene(result)
        else:
            run_recovery_scene(args.scene, result)
        result["ok"] = True
        code = 0
    except PrecheckError as exc:
        result["error"] = str(exc)
        code = 2
    except KeyboardInterrupt:
        result["error"] = "사용자가 중단함"
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    if "error" in result:
        print(result["error"], file=sys.stderr)
    line = json.dumps(result, ensure_ascii=False)
    print(line)
    if args.json:
        args.json.write_text(line + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
