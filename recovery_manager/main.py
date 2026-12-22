import argparse
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from iot_gateway.mqtt_client import MqttClient, TOPICS
from recovery_manager.policy import RestartLimiter
from system_monitor.health import evaluate, inference_failing, read_heartbeat

SERVICE = "edgesentinel-ai.service"
KILL_VERIFY_TIMEOUT_SEC = 30.0
logger = logging.getLogger("edgesentinel.recovery")


def main_pid() -> int:
    try:
        out = subprocess.run(
            ["systemctl", "show", "-p", "MainPID", "--value", SERVICE],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout
        return int(out.strip() or 0)
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        logger.error("Cannot query %s: %s", SERVICE, exc)
        return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EdgeSentinel Recovery Manager")
    parser.add_argument(
        "--enable-kill",
        action="store_true",
        help="Enable SIGKILL on stalled or inference-failing ai_engine (default: dry-run log/MQTT only)",
    )
    return parser.parse_args()


def evaluate_recovery_step(
    hb,
    pid: int,
    now_mono: float,
    enable_kill: bool,
    limiter: RestartLimiter,
    mqtt,
    reported: Set[Tuple[str, str]],
    last_instance_id: Optional[str],
    kill_fn=os.kill,
    wall_time: Optional[float] = None,
    kill_times: Optional[Dict[str, float]] = None,
) -> Optional[str]:
    instance_id = hb.get("instance_id") if hb else None

    if instance_id and instance_id != last_instance_id:
        logger.info("Tracking new ai_engine instance (pid=%d, instance_id=%s)", pid, instance_id)
        reported.clear()
        if kill_times is not None:
            kill_times.clear()
        last_instance_id = instance_id

    reason: Optional[str] = None
    if pid > 0 and hb and hb.get("pid") == pid and instance_id:
        if evaluate(hb, now_mono) == "stalled":
            reason = "loop_stalled"
        elif inference_failing(hb, now_mono):
            reason = "inference_failing"

    if reason is not None:
        action: Optional[str] = None
        should_kill = False

        if not enable_kill:
            action = "dry_run_would_kill"
        elif (instance_id, "kill_for_restart") in reported:
            if (
                kill_times is not None
                and instance_id in kill_times
                and (now_mono - kill_times[instance_id]) >= KILL_VERIFY_TIMEOUT_SEC
            ):
                action = "kill_failed"
        elif (instance_id, "limit_reached") in reported:
            action = None
        else:
            allowed = limiter.allow(now_mono)
            action = "kill_for_restart" if allowed else "limit_reached"
            should_kill = allowed

        if action is not None:
            key = (instance_id, action)
            if key not in reported:
                reported.add(key)
                if not enable_kill:
                    logger.warning(
                        "[DRY-RUN] ai_engine %s (pid=%d, instance_id=%s): auto-kill disabled",
                        reason,
                        pid,
                        instance_id,
                    )
                else:
                    logger.warning(
                        "ai_engine %s (pid=%d, instance_id=%s): %s",
                        reason,
                        pid,
                        instance_id,
                        action,
                    )
                mqtt.publish_json(
                    TOPICS["recovery"],
                    {
                        "service": SERVICE,
                        "pid": pid,
                        "instance_id": instance_id,
                        "reason": reason,
                        "action": action,
                        "time": time.time() if wall_time is None else wall_time,
                    },
                )
                if should_kill:
                    if kill_times is not None:
                        kill_times[instance_id] = now_mono
                    try:
                        kill_fn(pid, signal.SIGKILL)
                    except OSError as exc:
                        logger.error("Kill failed: %s", exc)

    return last_instance_id


def main() -> None:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    logger.info("Recovery Manager started (auto_kill=%s)", args.enable_kill)
    heartbeat = Path("/dev/shm/edgesentinel/heartbeat.json")
    limiter = RestartLimiter()
    mqtt = MqttClient(client_id="edgesentinel-recovery")
    last_instance_id: Optional[str] = None
    reported: Set[Tuple[str, str]] = set()
    kill_times: Dict[str, float] = {}

    while True:
        mqtt.ensure_connected()
        hb = read_heartbeat(heartbeat)
        pid = main_pid()
        last_instance_id = evaluate_recovery_step(
            hb=hb,
            pid=pid,
            now_mono=time.monotonic(),
            enable_kill=args.enable_kill,
            limiter=limiter,
            mqtt=mqtt,
            reported=reported,
            last_instance_id=last_instance_id,
            kill_times=kill_times,
        )
        time.sleep(5.0)


if __name__ == "__main__":
    main()
