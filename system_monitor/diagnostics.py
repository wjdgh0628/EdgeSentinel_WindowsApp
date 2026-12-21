import json
import logging
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

DEFAULT_NPU_CLI_INTERVAL_SEC = 60.0


def _default_cli_runner(cmd: list) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)


class NpuChecker:
    """Checks /dev/dxrt0 every call while caching dxcli -s results for cli_interval_sec."""

    def __init__(
        self,
        device_path: Path = Path("/dev/dxrt0"),
        cli_interval_sec: float = DEFAULT_NPU_CLI_INTERVAL_SEC,
        cli_runner: Optional[Callable[[list], subprocess.CompletedProcess]] = None,
        clock: Callable[[], float] = time.monotonic,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
    ) -> None:
        self.device_path = Path(device_path)
        self.cli_interval_sec = float(cli_interval_sec)
        self._cli_runner = cli_runner
        self._clock = clock
        self._which = which_fn
        self._last_cli_ts: Optional[float] = None
        self._cached_cli_ok: Optional[bool] = None
        self._cached_detail: str = ""
        self._cached_cli_missing: bool = False

    def check(self) -> Dict[str, Any]:
        dev_present = self.device_path.exists()
        now = self._clock()
        need_cli = (
            self._last_cli_ts is None
            or (now - self._last_cli_ts) >= self.cli_interval_sec
        )

        if need_cli:
            cli = self._which("dxcli") or self._which("dxrt-cli")
            if self._cli_runner is None and not cli:
                self._last_cli_ts = now
                self._cached_cli_ok = None
                self._cached_cli_missing = True
                self._cached_detail = "cli not found"
            else:
                runner = self._cli_runner or _default_cli_runner
                cmd = [cli or "dxcli", "-s"]
                try:
                    proc = runner(cmd)
                    cli_ok = proc.returncode == 0 and ("Device 0" in (proc.stdout or ""))
                    if cli_ok:
                        self._last_cli_ts = now
                        self._cached_cli_ok = True
                        self._cached_cli_missing = False
                        self._cached_detail = "DX-M1 ready"
                        logger.info("NPU CLI check ok (%s)", cmd[0])
                    else:
                        self._last_cli_ts = None
                        self._cached_cli_ok = False
                        self._cached_cli_missing = False
                        self._cached_detail = f"rc={proc.returncode}"
                        logger.warning("NPU CLI check failed (%s): rc=%s", cmd[0], proc.returncode)
                except Exception as exc:
                    self._last_cli_ts = None
                    self._cached_cli_ok = False
                    self._cached_cli_missing = False
                    self._cached_detail = str(exc)
                    logger.warning("NPU CLI check error (%s): %s", cmd[0], exc)

        if not dev_present:
            status = "error"
            detail = "device missing"
        elif self._cached_cli_missing:
            status = "unknown"
            detail = "cli not found"
        elif self._cached_cli_ok:
            status = "ok"
            detail = self._cached_detail
        else:
            status = "error"
            detail = self._cached_detail

        return {
            "status": status,
            "device_present": dev_present,
            "cli_ok": self._cached_cli_ok,
            "detail": detail,
        }


def check_npu(
    device_path: Path = Path("/dev/dxrt0"),
    cli_runner: Optional[Callable[[list], subprocess.CompletedProcess]] = None,
) -> Dict[str, Any]:
    """One-shot NPU check helper."""
    return NpuChecker(device_path=device_path, cli_runner=cli_runner).check()


def check_camera(
    device_index: int = 0,
    hb: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
    frame_timeout: float = 30.0,
    dev_root: Path = Path("/dev"),
    sysfs_root: Path = Path("/sys/class/video4linux"),
) -> Dict[str, Any]:
    """Non-invasively check /dev/videoN presence, sysfs name, and heartbeat frame freshness."""
    dev_path = Path(dev_root) / f"video{device_index}"
    present = dev_path.exists()
    name_path = Path(sysfs_root) / f"video{device_index}" / "name"
    cam_name = None
    if present:
        try:
            cam_name = name_path.read_text(encoding="utf-8").strip()
        except OSError:
            cam_name = None

    if hb is None or now is None:
        frames_fresh = False
    elif hb.get("phase") == "starting":
        frames_fresh = True
    else:
        frames_fresh = (now - float(hb.get("frame", 0.0))) <= frame_timeout

    if not present:
        status = "missing"
    elif not frames_fresh:
        status = "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "device": f"/dev/video{device_index}",
        "present": present,
        "name": cam_name,
        "frames_fresh": frames_fresh,
    }


def check_mqtt(mqtt_client) -> Dict[str, Any]:
    connected = bool(mqtt_client is not None and mqtt_client.is_connected)
    return {
        "status": "ok" if connected else "disconnected",
        "connected": connected,
    }


def aggregate_health(
    ai_status: str,
    disk_percent: float,
    npu: Dict[str, Any],
    camera: Dict[str, Any],
    mqtt: Dict[str, Any],
) -> str:
    """Combine component diagnostics into overall health. npu='unknown' does not degrade."""
    if ai_status in ("stalled", "starting", "unknown"):
        return ai_status
    npu_degraded = npu.get("status") not in ("ok", "unknown")
    if (
        ai_status == "degraded"
        or disk_percent >= 90.0
        or npu_degraded
        or camera.get("status") != "ok"
        or mqtt.get("status") != "ok"
    ):
        return "degraded"
    return "ok"


def check_sensors(
    shm_path: Path = Path("/dev/shm/edgesentinel/sensors.json"),
    stale_sec: float = 60.0,
    grace_sec: float = 30.0,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Summarize sensor freshness from gateway's /dev/shm/edgesentinel/sensors.json."""
    try:
        data = json.loads(Path(shm_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"status": "none"}
    if not isinstance(data, dict):
        return {"status": "none"}

    ts_raw = data.get("timestamp")
    if isinstance(ts_raw, str) and ts_raw.strip():
        try:
            kst = timezone(timedelta(hours=9))
            ts_dt = datetime.fromisoformat(ts_raw.strip())
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=kst)
            ref = now_dt if now_dt is not None else datetime.now(kst)
            if ref.tzinfo is None:
                ref = ref.replace(tzinfo=kst)
            if (ref.astimezone(timezone.utc) - ts_dt.astimezone(timezone.utc)).total_seconds() > (
                float(stale_sec) + float(grace_sec)
            ):
                return {"status": "gateway_stale"}
        except ValueError:
            pass

    sensors = data.get("sensors")
    if not isinstance(sensors, dict) or not sensors:
        return {"status": "none"}
    stale_ids = sorted(
        sid for sid, info in sensors.items()
        if isinstance(info, dict) and bool(info.get("stale"))
    )
    if stale_ids:
        return {"status": "stale", "stale": stale_ids}
    return {"status": "ok", "count": len(sensors)}
