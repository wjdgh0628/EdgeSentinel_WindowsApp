import argparse
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from iot_gateway.mqtt_client import MqttClient, TOPICS
from recovery_manager.policy import RestartLimiter
from system_monitor.health import evaluate, read_heartbeat

SERVICE = "edgesentinel-ai.service"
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
        help="Enable SIGKILL on stalled ai_engine (default: dry-run log/MQTT only)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    logger.info("Recovery Manager started (auto_kill=%s)", args.enable_kill)
    heartbeat = Path("/dev/shm/edgesentinel/heartbeat.json")
    limiter = RestartLimiter()
    mqtt = MqttClient(client_id="edgesentinel-recovery")
    last_instance_id = None

    while True:
        mqtt.ensure_connected()
        hb = read_heartbeat(heartbeat)
        pid = main_pid()
        instance_id = hb.get("instance_id") if hb else None

        if instance_id and instance_id != last_instance_id:
            logger.info("Tracking new ai_engine instance (pid=%d, instance_id=%s)", pid, instance_id)
            last_instance_id = instance_id

        if (
            pid > 0
            and hb
            and hb.get("pid") == pid
            and instance_id
            and evaluate(hb, time.monotonic()) == "stalled"
        ):
            if not args.enable_kill:
                action = "dry_run_would_kill"
                logger.warning(
                    "[DRY-RUN] ai_engine stalled (pid=%d, instance_id=%s): auto-kill disabled",
                    pid,
                    instance_id,
                )
                mqtt.publish_json(
                    TOPICS["recovery"],
                    {
                        "service": SERVICE,
                        "pid": pid,
                        "instance_id": instance_id,
                        "reason": "loop_stalled",
                        "action": action,
                        "time": time.time(),
                    },
                )
            else:
                allowed = limiter.allow(time.monotonic())
                action = "kill_for_restart" if allowed else "limit_reached"
                logger.warning(
                    "ai_engine stalled (pid=%d, instance_id=%s): %s",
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
                        "reason": "loop_stalled",
                        "action": action,
                        "time": time.time(),
                    },
                )
                if allowed:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError as exc:
                        logger.error("Kill failed: %s", exc)
        time.sleep(5.0)


if __name__ == "__main__":
    main()
