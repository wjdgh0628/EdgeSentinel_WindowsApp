import json
import logging
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import List, Optional

from .db import connect, init_db
from .models import Event

logger = logging.getLogger(__name__)
FIELDS = (
    "event_id",
    "event_type",
    "class_name",
    "confidence",
    "camera_id",
    "captured_at",
    "inference_ms",
    "snapshot_path",
    "status",
)


class EventRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.saved_count = 0
        self.failed_count = 0
        init_db(self.db_path)

    def save(self, event: Event) -> bool:
        cols = FIELDS + ("bbox_json",)
        values = [getattr(event, f) for f in FIELDS] + [json.dumps(event.bbox)]
        sql = f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
        try:
            with connect(self.db_path) as conn:
                conn.execute(sql, values)
        except sqlite3.Error as exc:
            self.failed_count += 1
            logger.error("DB save failed for %s: %s", event.event_id, exc)
            return False
        self.saved_count += 1
        return True

    def _select(self, tail: str, params: tuple) -> List[Event]:
        try:
            with connect(self.db_path) as conn:
                rows = conn.execute(f"SELECT * FROM events {tail}", params).fetchall()
        except sqlite3.Error as exc:
            logger.error("DB query failed: %s", exc)
            return []
        return [Event(bbox=json.loads(r["bbox_json"]), **{f: r[f] for f in FIELDS}) for r in rows]

    def get(self, event_id: str) -> Optional[Event]:
        found = self._select("WHERE event_id = ?", (event_id,))
        return found[0] if found else None

    def recent(self, limit: int = 20) -> List[Event]:
        return self._select("ORDER BY captured_at DESC LIMIT ?", (limit,))

    def by_date(self, day: str, limit: int = 1000) -> List[Event]:
        """day: 'YYYY-MM-DD' (KST)."""
        next_day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        return self._select(
            "WHERE captured_at >= ? AND captured_at < ? ORDER BY captured_at LIMIT ?",
            (day, next_day, limit),
        )

    def by_class(self, class_name: str, limit: int = 100) -> List[Event]:
        return self._select("WHERE class_name = ? ORDER BY captured_at DESC LIMIT ?", (class_name, limit))

    def unpublished(self, limit: int = 20) -> List[Event]:
        return self._select("WHERE mqtt_published_at IS NULL ORDER BY captured_at LIMIT ?", (limit,))

    def mark_published(self, event_id: str) -> bool:
        try:
            with connect(self.db_path) as conn:
                cur = conn.execute(
                    "UPDATE events SET mqtt_published_at = CURRENT_TIMESTAMP WHERE event_id = ?",
                    (event_id,),
                )
            return cur.rowcount == 1
        except sqlite3.Error as exc:
            logger.error("DB update failed for %s: %s", event_id, exc)
            return False

    def clear_snapshots(self, paths: List[str]) -> bool:
        try:
            with connect(self.db_path) as conn:
                conn.executemany(
                    "UPDATE events SET snapshot_path = NULL WHERE snapshot_path = ?",
                    [(p,) for p in paths],
                )
            return True
        except sqlite3.Error as exc:
            logger.error("DB snapshot cleanup failed: %s", exc)
            return False

    def publish_stats(self) -> dict:
        try:
            with connect(self.db_path) as conn:
                unpub = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE mqtt_published_at IS NULL"
                ).fetchone()[0]
                last_pub = conn.execute(
                    "SELECT MAX(mqtt_published_at) FROM events"
                ).fetchone()[0]
            return {"unpublished_count": int(unpub), "last_published_at": last_pub}
        except sqlite3.Error as exc:
            logger.error("DB publish_stats query failed: %s", exc)
            return {"unpublished_count": -1, "last_published_at": None}
