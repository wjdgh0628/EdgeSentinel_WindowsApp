"""Automatic recovery for the PC version: restarts the AI process when it ends or stops working."""

import logging
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from recovery_manager.policy import RestartLimiter
from system_monitor.health import evaluate, inference_failing, read_heartbeat

logger = logging.getLogger("edgesentinel.recovery")
KST = timezone(timedelta(hours=9))
STARTUP_TIMEOUT_SEC = 120.0
RESTART_DELAY_SEC = 5.0
# A gap this long between checks means the PC slept; heartbeats need a moment to become fresh again.
SLEEP_GAP_SEC = 15.0
WAKE_GRACE_SEC = 45.0


class AiSupervisor:
    """Applies the same rules as the edge device: 30 s without progress or with only failed
    inference means restart, at most 3 times in 10 minutes. After that it waits and tries again."""

    def __init__(
        self,
        start: Callable[[], subprocess.Popen],
        heartbeat_path: Path,
        limiter: Optional[RestartLimiter] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._start = start
        self.heartbeat_path = Path(heartbeat_path)
        self.limiter = RestartLimiter() if limiter is None else limiter
        self._clock = clock
        self.proc: Optional[subprocess.Popen] = None
        self.count = 0
        self.last_reason: Optional[str] = None
        self.last_at: Optional[str] = None
        self.limited = False
        self._started_at = 0.0
        self._ended_at: Optional[float] = None
        self._last_step: Optional[float] = None
        self._grace_until = 0.0

    def start(self) -> None:
        # Without the old heartbeat, whatever is read later belongs to the new process.
        self.heartbeat_path.unlink(missing_ok=True)
        self._ended_at = None
        self._started_at = self._clock()
        self.proc = self._start()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _problem(self, now: float) -> Optional[str]:
        if not self.alive:
            return "exited"
        if now < self._grace_until:
            return None
        hb = read_heartbeat(self.heartbeat_path)
        if hb is None:
            return "loop_stalled" if now - self._started_at > STARTUP_TIMEOUT_SEC else None
        if evaluate(hb, now) == "stalled":
            return "loop_stalled"
        return "inference_failing" if inference_failing(hb, now) else None

    def step(self) -> Optional[str]:
        """Check once. Returns the reason if the AI was restarted."""
        now = self._clock()
        if self._last_step is not None and now - self._last_step > SLEEP_GAP_SEC:
            self._grace_until = now + WAKE_GRACE_SEC
        self._last_step = now

        reason = self._problem(now)
        if reason is None:
            self.limited = False
            return None
        if reason == "exited":
            if self._ended_at is None:
                self._ended_at = now
                logger.warning("AI process ended (code %s)", self.proc.returncode if self.proc else None)
            if now - self._ended_at < RESTART_DELAY_SEC:
                return None
        if not self.limiter.allow(now):
            if not self.limited:
                logger.error("AI %s again; restart limit reached, waiting before the next try", reason)
            self.limited = True
            return None

        self.limited = False
        logger.warning("Restarting AI (%s)", reason)
        try:
            if self.alive:
                self.proc.kill()
                self.proc.wait(timeout=10.0)
            if self.proc is not None and self.proc.stdin is not None:
                self.proc.stdin.close()
            self.start()
        except (OSError, subprocess.SubprocessError) as exc:
            logger.error("AI restart failed; trying again: %s", exc)
            return None
        self.count += 1
        self.last_reason = reason
        self.last_at = datetime.now(KST).isoformat(timespec="seconds")
        return reason

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": True,
            "count": self.count,
            "last_reason": self.last_reason,
            "last_at": self.last_at,
            "limited": self.limited,
        }
