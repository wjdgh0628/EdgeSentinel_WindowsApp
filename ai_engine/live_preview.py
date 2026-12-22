"""Live preview pacing and background rendering.

The dashboard needs smooth pictures only while somebody is watching. The backend touches
``preview.viewer`` when a live client asks for frames; while that mark is fresh, the AI engine
raises the preview rate. Drawing and JPEG encoding run on a worker thread so the inference loop
only pays for handing the frame over.
"""

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

VIEWER_MARK_NAME = "preview.viewer"
VIEWER_TTL_SEC = 5.0


def viewer_active(mark_path: Path, ttl_sec: float = VIEWER_TTL_SEC) -> bool:
    """Return True if a live client asked for frames within ``ttl_sec``."""
    try:
        age = time.time() - Path(mark_path).stat().st_mtime
    except OSError:
        return False
    # A clock step can leave the mark in the future; treat that as nobody watching.
    return -1.0 <= age <= ttl_sec


class PreviewSchedule:
    """Decides which frames become preview images (``idle_interval_sec`` or ``live_fps``)."""

    def __init__(self, idle_interval_sec: float, live_fps: float) -> None:
        self.idle_interval_sec = float(idle_interval_sec)
        self.live_interval_sec = 1.0 / live_fps if live_fps > 0 else self.idle_interval_sec
        # A slow idle setting must never be made slower by the live rate.
        self.live_interval_sec = min(self.live_interval_sec, self.idle_interval_sec)
        self._next: Optional[float] = None
        self._live = False

    def due(self, now: float, live: bool) -> bool:
        if self._next is None or (live and not self._live):
            self._next = now
        self._live = live
        if now < self._next:
            return False
        interval = self.live_interval_sec if live else self.idle_interval_sec
        # Advance from the planned time so the average rate holds even when frames do not line up.
        self._next = max(self._next + interval, now)
        return True


class PreviewWorker:
    """Runs one render job at a time on a daemon thread; drops new jobs while busy."""

    def __init__(self, render: Callable[..., Any]) -> None:
        self._render = render
        self._cond = threading.Condition()
        self._job: Optional[dict] = None
        self._busy = False
        self._stopped = False
        self.last_ms: Optional[float] = None
        self._thread = threading.Thread(target=self._run, name="preview", daemon=True)
        self._thread.start()

    def submit(self, **job: Any) -> bool:
        with self._cond:
            if self._busy or self._stopped:
                return False
            self._busy = True
            self._job = job
            self._cond.notify()
            return True

    def close(self, timeout: float = 1.0) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify()
        self._thread.join(timeout)

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._job is None and not self._stopped:
                    self._cond.wait()
                if self._job is None:
                    return
                job, self._job = self._job, None
            t0 = time.perf_counter()
            try:
                self._render(**job)
                self.last_ms = (time.perf_counter() - t0) * 1000.0
            except Exception as exc:  # a drawing problem must not stop later previews
                logger.warning("Preview render failed: %s", exc)
            finally:
                del job
                with self._cond:
                    self._busy = False
