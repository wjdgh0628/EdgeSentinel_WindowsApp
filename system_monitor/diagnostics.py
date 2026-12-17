import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, Optional


def check_npu(
    device_path: Path = Path("/dev/dxrt0"),
    cli_runner: Optional[Callable[[list], subprocess.CompletedProcess]] = None,
) -> Dict[str, Any]:
    """Check DX-M1 device node presence and dxcli/dxrt-cli responsiveness."""
    dev_present = Path(device_path).exists()
    cli = shutil.which("dxcli") or shutil.which("dxrt-cli")
    if cli_runner is None:
        if not cli:
            return {
                "status": "error",
                "device_present": dev_present,
                "cli_ok": False,
                "detail": "dxcli/dxrt-cli not found",
            }
        runner = lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
        cmd = [cli, "-s"]
    else:
        runner = cli_runner
        cmd = [cli or "dxcli", "-s"]

    try:
        proc = runner(cmd)
        cli_ok = proc.returncode == 0 and ("Device 0" in (proc.stdout or ""))
        detail = "DX-M1 ready" if (dev_present and cli_ok) else f"rc={proc.returncode}"
    except Exception as exc:
        cli_ok = False
        detail = str(exc)

    ok = dev_present and cli_ok
    return {
        "status": "ok" if ok else "error",
        "device_present": dev_present,
        "cli_ok": cli_ok,
        "detail": detail,
    }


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
    """Combine component diagnostics into overall health without turning non-stall faults into stalled."""
    if ai_status in ("stalled", "starting", "unknown"):
        return ai_status
    if (
        ai_status == "degraded"
        or disk_percent >= 90.0
        or npu.get("status") != "ok"
        or camera.get("status") != "ok"
        or mqtt.get("status") != "ok"
    ):
        return "degraded"
    return "ok"
