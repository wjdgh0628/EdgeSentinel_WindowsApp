import json
import os
import time
import uuid
from pathlib import Path
from typing import Optional

from system_monitor.fileutil import replace_file

INFER_FAIL_TIMEOUT_SEC = 30.0


def new_instance_id() -> str:
    return uuid.uuid4().hex[:12]


class InferenceFailureTracker:
    """Tracks one unbroken run of inference failures (monotonic seconds)."""

    def __init__(self, max_gap_sec: float = INFER_FAIL_TIMEOUT_SEC) -> None:
        self.max_gap_sec = max_gap_sec
        self.since: Optional[float] = None
        self.last: Optional[float] = None

    def failure(self, now: float) -> None:
        # Without attempts for a while (e.g. camera unplugged), earlier failures no longer count.
        if self.since is None or now - self.last > self.max_gap_sec:
            self.since = now
        self.last = now

    def success(self) -> None:
        self.since = self.last = None


def write_heartbeat(
    path: Path,
    frames: int,
    last_frame: float,
    instance_id: str,
    phase: str = "running",
    infer_error_since: Optional[float] = None,
    infer_error_last: Optional[float] = None,
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "instance_id": instance_id,
                "phase": phase,
                "loop": time.monotonic(),
                "frame": last_frame,
                "frames": frames,
                "infer_error_since": infer_error_since,
                "infer_error_last": infer_error_last,
            }
        )
    )
    replace_file(tmp, path)


def read_heartbeat(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def evaluate(
    hb,
    now: float,
    loop_timeout: float = 30.0,
    frame_timeout: float = 30.0,
    startup_timeout: float = 120.0,
) -> str:
    """starting / ok / degraded / stalled / unknown."""
    if not hb or hb.get("loop", now + 1) > now:
        return "unknown"
    if hb.get("phase") == "starting":
        if now - hb["loop"] > startup_timeout:
            return "stalled"
        return "starting"
    if now - hb["loop"] > loop_timeout:
        return "stalled"
    if now - hb.get("frame", 0.0) > frame_timeout:
        return "degraded"
    return "ok"


def inference_failing(hb, now: float, timeout: float = INFER_FAIL_TIMEOUT_SEC) -> bool:
    """True when every inference attempt has failed for longer than ``timeout`` and still does."""
    if not hb or hb.get("phase") == "starting":
        return False
    since, last = hb.get("infer_error_since"), hb.get("infer_error_last")
    if since is None or last is None:
        return False
    return last - since > timeout and 0 <= now - last <= timeout
