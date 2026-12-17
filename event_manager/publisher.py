import logging

logger = logging.getLogger(__name__)


class EventPublisher:
    """Publish unpublished DB events with QoS 1 and mark published after PUBACK."""

    def __init__(self, mqtt_client, repository, topic: str, device_id: str) -> None:
        self.mqtt = mqtt_client
        self.repo = repository
        self.topic = topic
        self.device_id = device_id
        self._pending = {}
        self.confirmed_count = 0
        self.failed_count = 0

    def send(self, event) -> None:
        if event.event_id in self._pending:
            return
        info = self.mqtt.publish_tracked(self.topic, event.to_payload(self.device_id))
        if info is None:
            self.failed_count += 1
        else:
            self._pending[event.event_id] = info

    def poll(self) -> None:
        for event_id, info in list(self._pending.items()):
            if info.is_published():
                self.repo.mark_published(event_id)
                del self._pending[event_id]
                self.confirmed_count += 1

    def resend_unpublished(self, limit: int = 20) -> None:
        if self.mqtt.is_connected:
            for event in self.repo.unpublished(limit):
                self.send(event)
