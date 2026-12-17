import json
import logging
import os
from collections import deque
from pathlib import Path

from database.models import Event

logger = logging.getLogger(__name__)


class EventSpool:
    """Store DB-failed events to disk (or bounded memory without silent drop) and flush on recovery."""

    def __init__(self, spool_dir: Path, max_memory: int = 500) -> None:
        self.dir = Path(spool_dir)
        self.max_memory = max_memory
        self._memory: deque = deque()
        self.dropped_count = 0

    def add(self, event: Event) -> bool:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f"{event.event_id}.tmp"
            tmp.write_text(json.dumps(event.__dict__), encoding="utf-8")
            os.replace(tmp, self.dir / f"{event.event_id}.json")
            return True
        except OSError as exc:
            logger.error("Spool write failed, trying memory fallback for %s: %s", event.event_id, exc)
            if len(self._memory) >= self.max_memory:
                self.dropped_count += 1
                logger.critical(
                    "Memory spool full (%d/%d). Preserving older events and rejecting %s (total dropped=%d)",
                    len(self._memory),
                    self.max_memory,
                    event.event_id,
                    self.dropped_count,
                )
                return False
            self._memory.append(event)
            return True

    def _quarantine(self, path: Path) -> None:
        bad_dir = self.dir / "bad"
        try:
            bad_dir.mkdir(parents=True, exist_ok=True)
            os.replace(path, bad_dir / path.name)
        except OSError as exc:
            logger.error("Failed to move bad spool file %s to %s: %s", path, bad_dir, exc)

    def flush(self, repo, limit: int = 20) -> int:
        saved = 0
        while self._memory and saved < limit:
            if not self._store(repo, self._memory[0]):
                return saved
            self._memory.popleft()
            saved += 1
        for path in sorted(self.dir.glob("*.json")):
            if saved >= limit:
                break
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError as exc:
                logger.error("Cannot read spool file %s: %s", path, exc)
                continue
            try:
                event = Event(**json.loads(raw))
            except (ValueError, TypeError) as exc:
                logger.error("Bad spool file %s; quarantining to bad/: %s", path, exc)
                self._quarantine(path)
                continue
            if not self._store(repo, event):
                break
            path.unlink(missing_ok=True)
            saved += 1
        return saved

    @staticmethod
    def _store(repo, event) -> bool:
        return repo.get(event.event_id) is not None or repo.save(event)
