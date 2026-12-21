import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from iot_gateway.mqtt_client import MqttClient

KST = timezone(timedelta(hours=9))

DEFAULT_UNITS = {
    "temperature": "C",
    "humidity": "%",
}

CONNACK_REASONS = {
    1: "Unacceptable protocol version",
    2: "Identifier rejected",
    3: "Server unavailable",
    4: "Bad user name or password",
    5: "Not authorized",
}


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="EdgeSentinel MQTT Sensor Simulator")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=1883)
    p.add_argument("--sensor-id", default=None)
    p.add_argument("--username", default=None)
    p.add_argument("--password-env", default="EDGESENTINEL_SENSOR_PASSWORD")
    p.add_argument("--type", dest="sensor_type", default="temperature")
    p.add_argument("--interval", type=float, default=2.0)
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--base", type=float, default=24.0)
    p.add_argument("--spike-at", type=int, default=0)
    p.add_argument("--spike-value", type=float, default=45.0)
    p.add_argument("--spike-count", type=int, default=0)
    p.add_argument("--bad-every", type=int, default=0)
    p.add_argument("--skew-sec", type=float, default=0.0)
    args = p.parse_args(argv)
    if args.sensor_id is None:
        args.sensor_id = args.username if args.username else "env-01"
    return args


def resolve_password(args: argparse.Namespace, env: Mapping[str, str] = os.environ) -> Optional[str]:
    if not args.username:
        return None
    if not args.password_env:
        return None
    return env.get(args.password_env)


def _wait_pub(info, timeout: float = 2.0) -> None:
    if info is None:
        return
    deadline = time.monotonic() + timeout
    while not info.is_published() and time.monotonic() < deadline:
        time.sleep(0.02)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    topic = f"edgesentinel/sensor/{args.sensor_id}/data"
    unit = DEFAULT_UNITS.get(args.sensor_type, "C")
    password = resolve_password(args)

    client = MqttClient(
        host=args.host,
        port=args.port,
        client_id=f"sim-sensor-{args.sensor_id}",
        username=args.username,
        password=password,
        qos=1,
    )
    if not client.connect(timeout=5.0, blocking=False):
        rc = getattr(client, "last_connect_rc", None)
        if rc is not None and rc != 0:
            reason = CONNACK_REASONS.get(rc, "Unknown error")
            print(
                f"MQTT connection refused by {args.host}:{args.port} (rc={rc}: {reason})",
                file=sys.stderr,
            )
        else:
            print(f"Failed to connect to MQTT broker {args.host}:{args.port}", file=sys.stderr)
        client.close()
        return 1

    sent_good = 0
    sent_bad = 0
    bad_idx = 0
    try:
        for i in range(1, args.count + 1):
            ts_dt = datetime.now(KST) + timedelta(seconds=args.skew_sec)
            ts_str = ts_dt.isoformat(timespec="milliseconds")

            if args.bad_every > 0 and (i % args.bad_every == 0):
                mode = bad_idx % 3
                bad_idx += 1
                if mode == 0:
                    raw = json.dumps({
                        "schema_version": 1,
                        "sensor_id": args.sensor_id,
                        "type": args.sensor_type,
                        "value": 999.9,
                        "unit": unit,
                        "ts": ts_str,
                    })
                elif mode == 1:
                    raw = json.dumps({
                        "schema_version": 1,
                        "sensor_id": args.sensor_id,
                        "type": args.sensor_type,
                        "value": args.base,
                        "unit": "WRONG",
                        "ts": ts_str,
                    })
                else:
                    raw = "{corrupt_json"
                info = client._client.publish(topic, raw, qos=1)
                _wait_pub(info)
                sent_bad += 1
            else:
                in_spike = (
                    args.spike_at > 0
                    and i >= args.spike_at
                    and (args.spike_count <= 0 or i < args.spike_at + args.spike_count)
                )
                val = args.spike_value if in_spike else args.base
                payload = {
                    "schema_version": 1,
                    "sensor_id": args.sensor_id,
                    "type": args.sensor_type,
                    "value": val,
                    "unit": unit,
                    "ts": ts_str,
                }
                info = client.publish_tracked(topic, payload)
                _wait_pub(info)
                sent_good += 1

            if i < args.count and args.interval > 0:
                time.sleep(args.interval)
    finally:
        client.close()

    print(
        f"sim_sensor done: topic={topic} total={sent_good + sent_bad} good={sent_good} bad={sent_bad} "
        "(note: PUBACK confirms broker receipt only; ACL-denied publishes are silently dropped)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
