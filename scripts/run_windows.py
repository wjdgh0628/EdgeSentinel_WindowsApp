#!/usr/bin/env python3
"""Run webcam, AI detection, sensors, automatic recovery, and dashboard on a PC with one command."""

import argparse
import hashlib
import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

import uvicorn
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app, is_local_host
from backend.settings import load_settings
from database.event_repository import EventRepository
from iot_gateway.pc_sensors import PcSensorService
from iot_gateway.shm import write_json_atomic
from recovery_manager.pc_supervisor import AiSupervisor
from scripts.demo import DemoError, _NoServices, bind_port
from system_monitor.config_check import validate_config
from system_monitor.pc_hardware import PcHardware, open_hardware
from system_monitor.pc_status import build_pc_status
from system_monitor.retention import cleanup_snapshots, remove_snapshot_files, resolve_storage_retention

KST = timezone(timedelta(hours=9))
# Data, logs, and settings. The packaged app points this at the user's own folder.
DATA_ROOT = Path(os.environ.get("EDGESENTINEL_DATA_DIR") or ROOT)
DEFAULT_CONFIG = ROOT / "config" / "windows.yaml"
MODEL_URL = "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26n.pt"
MODEL_SHA256 = "9b09cc8bf347f0fc8a5f7657480587f25db09b34bf33b0652110fb03a8ad4fef"
STATUS_INTERVAL_SEC = 2.0
CLEANUP_INTERVAL_SEC = 3600.0
AI_STOP_TIMEOUT_SEC = 20.0
RUN_FILES = ("heartbeat.json", "analytics.json", "system_status.json", "sensors.json", "preview.jpg", "preview.viewer")


class LaunchError(Exception):
    """Startup problem reported to the user as one message with exit code 2."""


def under_root(raw: Any) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else DATA_ROOT / path


def load_config(path: Path) -> Dict[str, Any]:
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise LaunchError(f"설정 파일을 읽을 수 없습니다: {exc}") from exc
    errors = validate_config(cfg)
    if errors:
        raise LaunchError("설정 오류: " + "; ".join(errors))
    host = str((cfg.get("backend") or {}).get("host", "127.0.0.1"))
    if not is_local_host(host):
        raise LaunchError("PC 버전은 이 컴퓨터에서만 접속할 수 있습니다. backend.host를 127.0.0.1로 두세요.")
    return cfg


def download_model(target: Path) -> None:
    """Download the stock YOLO26n model, keeping it only if its SHA-256 matches."""
    part = target.with_name(target.name + ".part")
    print(f"AI 모델 내려받기(약 6MB): {MODEL_URL}", flush=True)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(MODEL_URL, timeout=30) as resp:
            data = resp.read()
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise LaunchError("내려받은 모델의 SHA-256이 기대값과 달라 저장하지 않았습니다.")
        part.write_bytes(data)
        os.replace(part, target)
    except OSError as exc:
        raise LaunchError(f"AI 모델을 내려받지 못했습니다: {exc}") from exc
    finally:
        part.unlink(missing_ok=True)


def clear_run_files(status_dir: Path) -> None:
    """Remove status files and the last webcam picture of a finished run."""
    for name in RUN_FILES:
        try:
            (status_dir / name).unlink(missing_ok=True)
        except OSError:
            pass


def setup_service_log() -> logging.Handler:
    """Sensor and recovery messages go to logs/service.log; the console shows only warnings."""
    path = DATA_ROOT / "logs" / "service.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    for name in ("edgesentinel.sensors", "edgesentinel.recovery", "iot_gateway.sensors", "edgesentinel.gateway"):
        logging.getLogger(name).setLevel(logging.INFO)
        logging.getLogger(name).addHandler(handler)
    return handler


def remove_service_log(handler: logging.Handler) -> None:
    for name in ("edgesentinel.sensors", "edgesentinel.recovery", "iot_gateway.sensors", "edgesentinel.gateway"):
        logging.getLogger(name).removeHandler(handler)
    handler.close()


def start_ai(config_path: Path, err_file: Any) -> subprocess.Popen:
    env = dict(os.environ)
    # Webcam analysis stays on this PC: no usage reports, update checks, or automatic installs.
    env["YOLO_OFFLINE"] = "true"
    env["YOLO_AUTOINSTALL"] = "false"
    env["EDGESENTINEL_DATA_DIR"] = str(DATA_ROOT)
    # The packaged app has no separate Python, so it starts itself in AI mode.
    frozen = bool(getattr(sys, "frozen", False))
    cmd = [
        sys.executable, *([] if frozen else ["-m", "scripts.windows_app"]), "--ai-engine",
        "--config", str(config_path), "--no-show", "--exit-on-stdin-close",
    ]
    # Own process group: Ctrl+C reaches only this launcher, which then closes stdin so the AI can
    # finish cleanly. The AI also stops, and releases the webcam, if this launcher is killed.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    return subprocess.Popen(
        cmd, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err_file,
        creationflags=flags,
    )


def stop_ai(proc: subprocess.Popen) -> None:
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=AI_STOP_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)


def run_cleanup(repo: EventRepository, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the configured retention, as the edge device's monitor does."""
    st_cfg = cfg.get("storage") or {}
    ret = resolve_storage_retention(st_cfg)
    removed = cleanup_snapshots(
        DATA_ROOT,
        str(st_cfg.get("snapshot_dir", "data/events")),
        max_age_days=ret["snapshot_retention_days"],
        max_total_mb=ret["snapshot_max_total_mb"],
        repo=repo,
    )
    now_dt = datetime.now(KST)
    cutoff = (now_dt - timedelta(days=ret["event_retention_days"])).isoformat(timespec="milliseconds")
    res = repo.delete_events_before(cutoff)
    extra = remove_snapshot_files(DATA_ROOT, res["snapshot_paths"])
    readings_days = int((cfg.get("sensors") or {}).get("retention_days", 30))
    readings = repo.delete_readings_before((now_dt - timedelta(days=readings_days)).isoformat(timespec="milliseconds"))
    return {
        "at": now_dt.isoformat(timespec="seconds"),
        "events_deleted": int(res["deleted"]),
        "readings_deleted": int(readings),
        "snapshots_deleted": len(removed) + extra,
    }


def run(
    args: argparse.Namespace,
    on_ready: Optional[Callable[[str], Any]] = None,
    stop: Optional[threading.Event] = None,
    on_sensors: Optional[Callable[[PcSensorService], Any]] = None,
) -> int:
    """Run until ``stop`` is set or Ctrl+C. ``on_ready(url)`` replaces opening a browser."""
    stop = threading.Event() if stop is None else stop
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    settings = load_settings(config_path, DATA_ROOT)
    settings = replace(settings, shm_dir=under_root(settings.shm_dir), port=settings.port if args.port is None else args.port)
    model_path = under_root((cfg.get("detector") or {}).get("model_path") or "data/models/yolo26n.pt")
    camera_index = int((cfg.get("camera") or {}).get("device_index", 0))
    url = f"http://127.0.0.1:{settings.port}/"

    try:
        sock = bind_port(settings.port)  # also stops a second copy from using the same webcam and DB
    except DemoError as exc:
        raise LaunchError(f"{exc}\n이미 실행 중이면 {url} 을 여세요.") from exc
    if settings.port == 0:  # 0 = any free port
        settings = replace(settings, port=sock.getsockname()[1])
        url = f"http://127.0.0.1:{settings.port}/"

    supervisor: Optional[AiSupervisor] = None
    sensors: Optional[PcSensorService] = None
    service_log: Optional[logging.Handler] = None
    hardware: Optional[PcHardware] = None
    server: Optional[uvicorn.Server] = None
    thread: Optional[threading.Thread] = None
    err_path = DATA_ROOT / "logs" / "ai_stderr.log"
    try:
        shipped = ROOT / ((cfg.get("detector") or {}).get("model_path") or "data/models/yolo26n.pt")
        if not model_path.exists() and not shipped.exists():
            if model_path.name != "yolo26n.pt":
                raise LaunchError(f"AI 모델 파일이 없습니다: {model_path}")
            download_model(model_path)

        settings.shm_dir.mkdir(parents=True, exist_ok=True)
        clear_run_files(settings.shm_dir)
        repo = EventRepository(settings.db_path, busy_timeout_sec=settings.busy_timeout_sec)
        db_warn_mb = resolve_storage_retention(cfg.get("storage") or {})["db_warn_mb"]

        recovery_enabled = bool((cfg.get("recovery") or {}).get("enabled", True))
        sen_cfg = cfg.get("sensors") or {}

        def write_status(last_cleanup: Optional[Dict[str, Any]]) -> None:
            try:
                write_json_atomic(
                    settings.shm_dir / "system_status.json",
                    build_pc_status(
                        settings.shm_dir, settings.db_path, settings.device_id, camera_index, supervisor.alive,
                        db_warn_mb=db_warn_mb, last_cleanup=last_cleanup,
                        recovery=supervisor.status() if recovery_enabled else None,
                        sensors_enabled=sensors is not None,
                        sensor_problems=sensors.problems() if sensors is not None else None,
                        hardware=hardware.read() if hardware is not None else None,
                    ),
                )
            except OSError as exc:
                logging.warning("Failed to write status: %s", exc)

        err_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.write_bytes(b"")
        service_log = setup_service_log()

        def launch() -> subprocess.Popen:
            with err_path.open("ab") as err_file:  # keep the output of the AI that just failed
                return start_ai(config_path, err_file)

        supervisor = AiSupervisor(launch, settings.shm_dir / "heartbeat.json")
        supervisor.start()
        if sen_cfg.get("enabled"):
            sensors = PcSensorService(
                EventRepository(settings.db_path, busy_timeout_sec=settings.busy_timeout_sec),
                sen_cfg, settings.shm_dir, DATA_ROOT / "data" / "sensor_users.json",
            )
            sensors.start()
            if on_sensors is not None:
                on_sensors(sensors)
        hardware = open_hardware()
        write_status(None)

        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings, service_checker=_NoServices()),
                log_level="warning", access_log=False, timeout_graceful_shutdown=2,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10.0
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                print("대시보드를 시작하지 못했습니다.", file=sys.stderr)
                return 1
            time.sleep(0.05)

        print(f"대시보드: {url}")
        print("AI를 준비하는 동안 카메라 화면은 몇 초 뒤에 나옵니다. 끝내려면 Ctrl+C를 누르세요.", flush=True)
        if on_ready is not None:
            on_ready(url)
        elif not args.no_browser:
            webbrowser.open(url)

        started = time.monotonic()
        next_cleanup = 0.0
        last_cleanup: Optional[Dict[str, Any]] = None
        while thread.is_alive():
            if recovery_enabled:
                reason = supervisor.step()
                if reason is not None:
                    print(f"AI를 자동으로 다시 시작했습니다({reason}).", flush=True)
            elif not supervisor.alive:
                write_status(last_cleanup)
                print(
                    f"AI가 멈췄습니다(종료 코드 {supervisor.proc.returncode}). "
                    f"원인은 {DATA_ROOT / 'logs' / 'edgesentinel.log'} 와 {err_path} 에 있습니다.",
                    file=sys.stderr,
                )
                return 1
            if time.monotonic() >= next_cleanup:
                last_cleanup = run_cleanup(repo, cfg)
                next_cleanup = time.monotonic() + CLEANUP_INTERVAL_SEC
            write_status(last_cleanup)
            if args.duration > 0 and time.monotonic() - started >= args.duration:
                return 0
            if stop.wait(STATUS_INTERVAL_SEC):
                return 0
        print("대시보드가 예기치 않게 멈췄습니다.", file=sys.stderr)
        return 1
    finally:
        if supervisor is not None and supervisor.proc is not None:
            print("웹캠과 AI를 끄는 중...", flush=True)
            stop_ai(supervisor.proc)
        if sensors is not None:
            sensors.close()
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5.0)
        sock.close()
        if supervisor is not None:
            clear_run_files(settings.shm_dir)
        if hardware is not None:
            hardware.close()
        if service_log is not None:
            remove_service_log(service_log)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="EdgeSentinel for PC: webcam, AI detection, sensors, dashboard")
    p.add_argument("--config", default=str(DEFAULT_CONFIG), help="YAML config (default: config/windows.yaml)")
    p.add_argument("--port", type=int, default=None, help="Dashboard port on 127.0.0.1 (default: backend.port)")
    p.add_argument("--no-browser", action="store_true", help="Do not open the dashboard in the browser")
    p.add_argument("--duration", type=float, default=0.0, help="Stop after N seconds (0 = until Ctrl+C)")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    logging.basicConfig(level=logging.WARNING, format="[%(levelname)s] %(name)s: %(message)s")
    try:
        return run(parse_args(argv))
    except LaunchError as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("종료했습니다.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
