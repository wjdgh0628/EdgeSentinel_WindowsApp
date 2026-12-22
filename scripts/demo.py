#!/usr/bin/env python3
"""One-command dashboard demo: replays recorded NPU detections over a sample clip (no NPU or camera)."""

import argparse
import copy
import hashlib
import logging
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import uvicorn
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_engine.replay import run_replay
from backend.app import create_app
from backend.settings import BackendSettings, load_settings
from scripts.tune_tracker import load_detections_jsonl
from system_monitor.config_check import validate_config

HOST = "127.0.0.1"
DEFAULT_VIDEO = ROOT / "data" / "clips" / "vtest.avi"
DEFAULT_DETS = ROOT / "tests" / "fixtures" / "vtest_dets_yolo26n_w3.jsonl"
DEFAULT_CONFIG = ROOT / "config" / "replay_vtest.yaml"
CLIP_URL = "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/vtest.avi"
CLIP_SHA256 = "45cddc9490be69345cbdab64ca583be65987e864ca408038e648db99e10516cf"


class DemoError(Exception):
    """Startup problem reported to the user as one message with exit code 2."""


class RecordedDetector:
    """Detector stand-in returning recorded detections in frame order."""

    last_inference_ms = 0.0  # no inference happens here

    def __init__(self, records: Sequence[Dict[str, Any]]) -> None:
        self._records = records
        self._index = 0

    def detect(self, frame: Any) -> List[Dict[str, Any]]:
        i = self._index
        self._index += 1
        if i >= len(self._records):
            return []
        return copy.deepcopy(self._records[i].get("dets") or [])


class _NoServices:
    """Keeps service cards 'unknown' even when the demo runs on the device itself."""

    def check(self) -> Optional[Dict[str, str]]:
        return None


def demo_settings(config_path: Path, work_dir: Path, port: int) -> BackendSettings:
    # root must be work_dir too: snapshot paths are resolved against it.
    return replace(
        load_settings(config_path, work_dir),
        root=work_dir,
        db_path=work_dir / "replay.db",
        snapshot_dir=Path("snapshots"),
        shm_dir=work_dir,
        host=HOST,
        port=port,
    )


def build_app(config_path: Path, work_dir: Path, port: int) -> Any:
    return create_app(demo_settings(config_path, work_dir, port), service_checker=_NoServices())


def bind_port(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen(128)
    except (OSError, OverflowError) as exc:
        sock.close()
        raise DemoError(f"{HOST}:{port} 포트를 열 수 없습니다({exc}). --port로 다른 번호를 지정하세요.") from exc
    return sock


def download_clip(target: Path) -> None:
    """Download the OpenCV sample clip, keeping it only if its SHA-256 matches."""
    part = target.with_name(target.name + ".part")
    print(f"영상 내려받기: {CLIP_URL}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with urllib.request.urlopen(CLIP_URL, timeout=30) as resp, part.open("wb") as out:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != CLIP_SHA256:
            raise DemoError("내려받은 영상의 SHA-256이 기대값과 달라 삭제했습니다.")
        os.replace(part, target)
    except OSError as exc:
        raise DemoError(f"영상을 내려받지 못했습니다: {exc}") from exc
    finally:
        part.unlink(missing_ok=True)


def load_inputs(config_path: Path, dets_path: Path) -> tuple:
    try:
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        records = load_detections_jsonl(dets_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise DemoError(f"설정 또는 탐지 기록을 읽을 수 없습니다: {exc}") from exc
    errors = validate_config(cfg)
    if errors:
        raise DemoError("설정 오류: " + "; ".join(str(e) for e in errors))
    return cfg, records


def print_summary(summary: Dict[str, Any]) -> None:
    print(f"재생 완료: {summary['frames']}프레임, 영상 {summary['duration_sec']}초를 {summary['elapsed_sec']}초에 재생")
    for lid, c in summary["lines"].items():
        print(f"  {lid} in {c['in']} / out {c['out']}")
    print(f"  person_detected {summary['events'].get('person_detected', 0)}")
    for zid, c in summary["zones"].items():
        print(f"  {zid} enter {c['enter']} / dwell {c['dwell']}")


def run_demo(args: argparse.Namespace, cfg: Dict[str, Any], records: List[Dict[str, Any]], sock: socket.socket) -> int:
    with tempfile.TemporaryDirectory(prefix="edgesentinel-demo-", ignore_cleanup_errors=True) as tmp:
        work_dir = Path(tmp).resolve()
        server = uvicorn.Server(
            uvicorn.Config(
                build_app(Path(args.config), work_dir, args.port),
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10.0
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    print("백엔드를 시작하지 못했습니다.", file=sys.stderr)
                    return 1
                time.sleep(0.05)
            print(
                "기록된 NPU 탐지를 재생하는 데모이며 실시간 추론이 아닙니다. "
                "NPU·서비스 상태 카드는 unknown이 정상입니다."
            )
            print(f"대시보드: http://{HOST}:{args.port}/  (종료: Ctrl+C)", flush=True)
            summary = run_replay(Path(args.video), work_dir, cfg, RecordedDetector(records), realtime=True)
            print_summary(summary)
            if args.exit_when_done:
                return 0
            print("대시보드는 계속 열려 있습니다. 끝내려면 Ctrl+C를 누르세요.", flush=True)
            while thread.is_alive():
                time.sleep(0.5)
            print("백엔드가 예기치 않게 멈췄습니다.", file=sys.stderr)
            return 1
        except RuntimeError as exc:
            print(f"재생 실패: {exc}", file=sys.stderr)
            return 1
        finally:
            server.should_exit = True
            thread.join(timeout=5.0)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Dashboard demo from recorded NPU detections (no NPU or camera)")
    p.add_argument("--video", default=str(DEFAULT_VIDEO), help="Video file to replay")
    p.add_argument("--dets", default=str(DEFAULT_DETS), help="Recorded detections JSONL")
    p.add_argument("--config", default=str(DEFAULT_CONFIG), help="Zone/line YAML config")
    p.add_argument("--port", type=int, default=8010, help="Dashboard port on 127.0.0.1")
    p.add_argument("--download", action="store_true", help="Download the OpenCV sample clip if the video is missing")
    p.add_argument("--exit-when-done", action="store_true", help="Exit after the replay instead of waiting for Ctrl+C")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # consoles without Korean support must not crash the demo
    logging.basicConfig(level=logging.WARNING, format="[%(levelname)s] %(name)s: %(message)s")
    args = parse_args(argv)
    video = Path(args.video)
    sock = None
    try:
        cfg, records = load_inputs(Path(args.config), Path(args.dets))
        sock = bind_port(args.port)
        if not video.is_file():
            if not args.download:
                raise DemoError(
                    f"영상이 없습니다: {video}\n"
                    "  python3 scripts/demo.py --download 로 받거나, 아래 파일을 그 위치에 두세요.\n"
                    f"  {CLIP_URL}"
                )
            download_clip(video)
        return run_demo(args, cfg, records, sock)
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n데모를 종료했습니다.")
        return 0
    finally:
        if sock is not None:
            sock.close()


if __name__ == "__main__":
    raise SystemExit(main())
