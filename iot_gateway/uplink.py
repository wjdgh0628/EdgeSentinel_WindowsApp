import logging
from datetime import datetime, timedelta, timezone
import time
from typing import Any, Callable, Dict, Optional, Tuple

KST = timezone(timedelta(hours=9))

logger = logging.getLogger(__name__)


class UplinkBridge:
    """Forwards local SQLite events to an upstream MQTT broker with PUBACK tracking and rate limiting."""

    def __init__(
        self,
        mqtt_client,
        repository,
        topic_prefix: str,
        device_id: str,
        batch_size: int = 20,
        max_per_sec: float = 10.0,
        ack_timeout_sec: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        max_acked_unmarked: int = 1000,
        max_backlog_age_hours: float = 0.0,
        wall_clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.mqtt = mqtt_client
        self.repo = repository
        self.device_id = device_id
        self.topic = f"{topic_prefix.format(device_id=device_id)}/ai/event"
        self.batch_size = int(batch_size)
        self.max_per_sec = float(max_per_sec)
        self.ack_timeout_sec = float(ack_timeout_sec)
        self._clock = clock
        self.max_acked_unmarked = int(max_acked_unmarked)
        self.max_backlog_age_hours = float(max_backlog_age_hours)
        self._wall_clock: Callable[[], datetime] = wall_clock or (lambda: datetime.now(KST))

        self._pending: Dict[str, Tuple[Any, float]] = {}
        self._acked_unmarked: Dict[str, None] = {}
        self._tokens = float(self.max_per_sec) if self.max_per_sec > 0 else float("inf")
        self._last_refill = self._clock()
        self._was_connected = bool(self.mqtt.is_connected)

        self.sent_count = 0
        self.confirmed_count = 0
        self.timeout_count = 0
        self.failed_count = 0

    def _min_captured_at(self) -> Optional[str]:
        if self.max_backlog_age_hours <= 0:
            return None
        now_dt = self._wall_clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        return (now_dt.astimezone(KST) - timedelta(hours=self.max_backlog_age_hours)).isoformat(timespec="milliseconds")

    def _refill_tokens(self, now: float) -> None:
        if self.max_per_sec <= 0:
            return
        elapsed = max(0.0, now - self._last_refill)
        self._tokens = min(self.max_per_sec, self._tokens + elapsed * self.max_per_sec)
        self._last_refill = now

    def _record_acked_unmarked(self, event_id: str) -> None:
        if event_id in self._acked_unmarked:
            return
        if len(self._acked_unmarked) >= self.max_acked_unmarked:
            oldest = next(iter(self._acked_unmarked))
            del self._acked_unmarked[oldest]
            logger.warning(
                "Uplink acked_unmarked limit (%d) reached; evicting oldest event_id=%s",
                self.max_acked_unmarked,
                oldest,
            )
        self._acked_unmarked[event_id] = None

    def poll(self) -> None:
        now = self._clock()
        connected = bool(self.mqtt.is_connected)

        if connected and not self._was_connected:
            # Reset pending sent_ts upon reconnect so offline time never counts toward ACK timeout
            for eid, (info, _) in list(self._pending.items()):
                self._pending[eid] = (info, now)
        self._was_connected = connected

        for event_id in list(self._acked_unmarked):
            if self.repo.mark_uplinked(event_id):
                del self._acked_unmarked[event_id]

        for event_id, (info, sent_ts) in list(self._pending.items()):
            if info.is_published():
                del self._pending[event_id]
                self.confirmed_count += 1
                if not self.repo.mark_uplinked(event_id):
                    self._record_acked_unmarked(event_id)
            elif connected and (now - sent_ts) >= self.ack_timeout_sec:
                del self._pending[event_id]
                self.timeout_count += 1
                logger.warning("Uplink PUBACK timeout for %s after %.1fs", event_id, now - sent_ts)

    def step(self) -> None:
        self.poll()
        if not self.mqtt.is_connected:
            self.mqtt.ensure_connected()
            return

        now = self._clock()
        self._refill_tokens(now)
        for event in self.repo.pending_uplink(self.batch_size, min_captured_at=self._min_captured_at()):
            if event.event_id in self._pending or event.event_id in self._acked_unmarked:
                continue
            if self.max_per_sec > 0 and self._tokens < 1.0:
                break
            info = self.mqtt.publish_tracked(self.topic, event.to_payload(self.device_id))
            if info is None:
                self.failed_count += 1
                break
            self._pending[event.event_id] = (info, now)
            self.sent_count += 1
            if self.max_per_sec > 0:
                self._tokens -= 1.0

    def status(self) -> Dict[str, Any]:
        stats = self.repo.uplink_stats(min_captured_at=self._min_captured_at())
        return {
            "uplink_enabled": True,
            "uplink_connected": bool(self.mqtt.is_connected),
            "uplink_backlog": stats["uplink_backlog"],
            "expired": stats["uplink_expired"],
            "last_uplinked_at": stats["last_uplinked_at"],
            "inflight": len(self._pending),
        }
