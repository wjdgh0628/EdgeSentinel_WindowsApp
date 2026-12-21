#!/usr/bin/env python3
"""Display unified EdgeSentinel system status directly from /dev/shm files."""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from system_monitor.system_status import ServiceChecker, build_system_status, read_shm_sources

KST = timezone(timedelta(hours=9))


def _load_device_and_stale(config_path: Path):
    device_id = "orangepi-01"
    sensors_stale_sec = 90.0
    try:
        import yaml  # optional; fallback to defaults if unavailable

        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        device_id = str(cfg.get("device_id", device_id))
        sensors_stale_sec = float(cfg.get("sensors", {}).get("stale_sec", 60.0)) + 30.0
    except Exception:
        pass
    return device_id, sensors_stale_sec


def _summary_line(name: str, comp: dict) -> str:
    if comp.get("reason"):
        return str(comp["reason"])
    if name == "ai_engine":
        base = f"instance={comp.get('instance_id')}"
        an = comp.get("analytics")
        if isinstance(an, dict):
            zones_str = ",".join(f"{k}:{v}" for k, v in (an.get("zones_occupied") or {}).items())
            lines_str = ",".join(
                f"{k}:{v.get('in', 0)}/{v.get('out', 0)}"
                for k, v in (an.get("lines") or {}).items()
                if isinstance(v, dict)
            )
            parts = [base, f"fps={an.get('fps')}", f"tracks={an.get('tracks_total')}"]
            if zones_str:
                parts.append(f"zones={zones_str}")
            if lines_str:
                parts.append(f"lines={lines_str}")
            if an.get("stale"):
                parts.append("stale=True")
            return " ".join(parts)
        return base
    if name == "npu":
        return str(comp.get("detail") or "")
    if name == "camera":
        return f"{comp.get('device')} fresh={comp.get('frames_fresh')}"
    if name == "mqtt":
        return f"broker_connected={comp.get('broker_connected')}"
    if name == "uplink":
        return f"enabled={comp.get('enabled')} backlog={comp.get('backlog')} expired={comp.get('expired')} inflight={comp.get('inflight')}"
    if name == "sensors":
        stats = comp.get("stats") or {}
        return (
            f"count={comp.get('count')} stale={len(comp.get('stale') or [])} "
            f"saved={stats.get('saved', 0)} backlog={stats.get('inbox_backlog', 0)}"
        )
    if name == "storage":
        return (
            f"disk={comp.get('disk_percent')}% db={comp.get('db_size_mb')}MB "
            f"unpub={comp.get('unpublished_count')} spool={comp.get('spool_count')}"
        )
    if name == "services":
        units = comp.get("units") or {}
        return " ".join(f"{k.replace('edgesentinel-', '')}={v}" for k, v in units.items())
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Show unified EdgeSentinel system status.")
    parser.add_argument("--shm-dir", default="/dev/shm/edgesentinel", help="SHM directory path")
    parser.add_argument("--config", default=str(ROOT / "config" / "config.yaml"), help="config.yaml path")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print raw JSON")
    args = parser.parse_args()

    device_id, sensors_stale_sec = _load_device_and_stale(Path(args.config))
    sources = read_shm_sources(Path(args.shm_dir))
    services = ServiceChecker(interval_sec=0.0).check()
    status = build_system_status(
        sources=sources,
        services=services,
        now_dt=datetime.now(KST),
        device_id=device_id,
        sensors_stale_sec=sensors_stale_sec,
    )

    if args.as_json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0

    print(f"EdgeSentinel Status | device={status['device_id']} | overall={status['overall']} | {status['timestamp']}")
    print("-" * 88)
    print(f"{'COMPONENT':<12} {'STATUS':<14} DETAILS")
    print("-" * 88)
    for name, comp in status["components"].items():
        print(f"{name:<12} {str(comp.get('status', 'unknown')):<14} {_summary_line(name, comp)}")
    print("-" * 88)
    warnings = status.get("warnings") or []
    print("WARNINGS:", ", ".join(warnings) if warnings else "(none)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
