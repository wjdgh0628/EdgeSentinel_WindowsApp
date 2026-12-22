import logging
from typing import Dict

logger = logging.getLogger(__name__)


class EventPublisher:
    """Publish unpublished DB events with QoS 1 and mark published after PUBACK."""

    def __init__(
        self,
        mqtt_client,
        repository,
        topic: str,
        device_id: str,
        max_acked_unmarked: int = 1000,
    ) -> None:
        self.mqtt = mqtt_client
        self.repo = repository
        self.topic = topic
        self.device_id = device_id
        self.max_acked_unmarked = max_acked_unmarked
        self._pending: Dict[str, object] = {}
        self._acked_unmarked: Dict[str, None] = {}
        self.confirmed_count = 0
        self.failed_count = 0

    def send(self, event) -> None:
        if event.event_id in self._pending or event.event_id in self._acked_unmarked:
            return
        info = self.mqtt.publish_tracked(self.topic, event.to_payload(self.device_id))
        if info is None:
            self.failed_count += 1
        else:
            self._pending[event.event_id] = info

    def _record_acked_unmarked(self, event_id: str) -> None:
        if event_id in self._acked_unmarked:
            return
        if len(self._acked_unmarked) >= self.max_acked_unmarked:
            oldest = next(iter(self._acked_unmarked))
            del self._acked_unmarked[oldest]
            logger.warning(
                "acked_unmarked limit (%d) reached; evicting oldest event_id=%s",
                self.max_acked_unmarked,
                oldest,
            )
        self._acked_unmarked[event_id] = None

    def retry_unmarked(self) -> int:
        marked = 0
        for event_id in list(self._acked_unmarked):
            if getattr(self.repo, "db_blocked", False) is True:
                break
            if self.repo.mark_published(event_id):
                del self._acked_unmarked[event_id]
                marked += 1
        return marked

    def poll(self) -> None:
        for event_id, info in list(self._pending.items()):
            if info.is_published():
                del self._pending[event_id]
                self.confirmed_count += 1
                if not self.repo.mark_published(event_id):
                    self._record_acked_unmarked(event_id)

    def resend_unpublished(self, limit: int = 20) -> None:
        if self.mqtt.is_connected:
            for event in self.repo.unpublished(limit):
                self.send(event)
