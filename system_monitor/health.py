import json
import os
import time
import uuid
from pathlib import Path


def new_instance_id() -> str:
    return uuid.uuid4().hex[:12]


def write_heartbeat(path: Path, frames: int, last_frame: float, instance_id: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "instance_id": instance_id,
                "loop": time.monotonic(),
                "frame": last_frame,
                "frames": frames,
            }
        )
    )
    os.replace(tmp, path)


def read_heartbeat(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def evaluate(hb, now: float, loop_timeout: float = 30.0, frame_timeout: float = 30.0) -> str:
    """ok: healthy / degraded: loop alive but no frames / stalled: loop frozen / unknown: no valid data."""
    if not hb or hb.get("loop", now + 1) > now:
        return "unknown"
    if now - hb["loop"] > loop_timeout:
        return "stalled"
    if now - hb.get("frame", 0.0) > frame_timeout:
        return "degraded"
    return "ok"
