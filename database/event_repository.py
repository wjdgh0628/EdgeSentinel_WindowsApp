import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .db import connect, init_db
from .models import Event

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
# A DB call this slow counts as lock contention when lock_backoff_sec is set.
SLOW_DB_SEC = 1.0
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
    "source",
)


def _utc_sqlite_to_kst_iso(ts: Optional[str]) -> Optional[str]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(KST).isoformat(timespec="seconds")
    except ValueError:
        return ts


class EventRepository:
    """SQLite event store.

    ``lock_backoff_sec`` > 0 is for callers that must not block for long (the AI loop). After a call
    hits a locked or very slow DB, further calls fail at once for that long instead of each waiting
    ``busy_timeout_sec``, so the waits of one loop pass cannot add up.
    """

    def __init__(
        self,
        db_path: Path,
        busy_timeout_sec: float = 5.0,
        lock_backoff_sec: float = 0.0,
    ) -> None:
        self.db_path = Path(db_path)
        self.busy_timeout_sec = float(busy_timeout_sec)
        self.lock_backoff_sec = float(lock_backoff_sec)
        self._blocked_until = 0.0
        self.saved_count = 0
        self.failed_count = 0
        init_db(self.db_path, timeout=self.busy_timeout_sec)

    @property
    def db_blocked(self) -> bool:
        return time.monotonic() < self._blocked_until

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self.db_blocked:
            raise sqlite3.OperationalError("database is locked (backing off)")
        t0 = time.monotonic()
        locked = False
        try:
            with connect(self.db_path, timeout=self.busy_timeout_sec) as conn:
                yield conn
        except sqlite3.OperationalError as exc:
            locked = "locked" in str(exc)
            raise
        finally:
            now = time.monotonic()
            if self.lock_backoff_sec > 0 and (locked or now - t0 >= SLOW_DB_SEC):
                self._blocked_until = now + self.lock_backoff_sec

    @staticmethod
    def _parse_details(raw: Any) -> Optional[Dict[str, Any]]:
        if not raw:
            return None
        try:
            val = json.loads(raw)
            return val if isinstance(val, dict) else None
        except (ValueError, TypeError):
            return None

    def save(self, event: Event) -> bool:
        cols = FIELDS + ("bbox_json", "details_json")
        details_str = json.dumps(event.details, ensure_ascii=False) if event.details is not None else None
        values = [getattr(event, f) for f in FIELDS] + [json.dumps(event.bbox), details_str]
        sql = f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
        try:
            with self._connect() as conn:
                conn.execute(sql, values)
        except sqlite3.Error as exc:
            self.failed_count += 1
            logger.error("DB save failed for %s: %s", event.event_id, exc)
            return False
        self.saved_count += 1
        return True

    def _select(self, tail: str, params: tuple) -> List[Event]:
        try:
            with self._connect() as conn:
                rows = conn.execute(f"SELECT * FROM events {tail}", params).fetchall()
        except sqlite3.Error as exc:
            logger.error("DB query failed: %s", exc)
            return []
        out: List[Event] = []
        for r in rows:
            keys = r.keys()
            raw_det = r["details_json"] if "details_json" in keys else None
            out.append(
                Event(
                    bbox=json.loads(r["bbox_json"]),
                    details=self._parse_details(raw_det),
                    **{f: r[f] for f in FIELDS},
                )
            )
        return out

    def load_alert_states(self) -> List[Dict[str, Any]]:
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT sensor_id, rule_key, state, since, alert_event_id, suppressed, "
                    "last_value, last_measured_at, last_reminder_at, updated_at "
                    "FROM sensor_alert_state"
                ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            logger.error("DB load_alert_states failed: %s", exc)
            return []

    def save_sensor_transition(self, event: Optional[Event], state: Dict[str, Any]) -> bool:
        """Atomically insert optional Event and UPSERT sensor_alert_state in one transaction."""
        try:
            with self._connect() as conn:
                if event is not None:
                    cols = FIELDS + ("bbox_json", "details_json")
                    details_str = (
                        json.dumps(event.details, ensure_ascii=False)
                        if event.details is not None
                        else None
                    )
                    values = [getattr(event, f) for f in FIELDS] + [json.dumps(event.bbox), details_str]
                    sql = f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
                    conn.execute(sql, values)
                conn.execute(
                    """
                    INSERT INTO sensor_alert_state (
                        sensor_id, rule_key, state, since, alert_event_id, suppressed,
                        last_value, last_measured_at, last_reminder_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(sensor_id, rule_key) DO UPDATE SET
                        state = excluded.state,
                        since = excluded.since,
                        alert_event_id = excluded.alert_event_id,
                        suppressed = excluded.suppressed,
                        last_value = excluded.last_value,
                        last_measured_at = excluded.last_measured_at,
                        last_reminder_at = excluded.last_reminder_at,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        state["sensor_id"],
                        state["rule_key"],
                        state["state"],
                        state["since"],
                        state.get("alert_event_id"),
                        int(bool(state.get("suppressed", 0))),
                        state.get("last_value"),
                        state.get("last_measured_at"),
                        state.get("last_reminder_at"),
                    ),
                )
        except sqlite3.Error as exc:
            if event is not None:
                self.failed_count += 1
            logger.error(
                "DB save_sensor_transition failed for %s/%s: %s",
                state.get("sensor_id"),
                state.get("rule_key"),
                exc,
            )
            return False
        if event is not None:
            self.saved_count += 1
        return True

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
        return self._select("WHERE source = 'camera' AND mqtt_published_at IS NULL ORDER BY captured_at LIMIT ?", (limit,))

    def mark_published(self, event_id: str) -> bool:
        try:
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE events SET mqtt_published_at = CURRENT_TIMESTAMP WHERE event_id = ?",
                    (event_id,),
                )
            return cur.rowcount == 1
        except sqlite3.Error as exc:
            logger.error("DB update failed for %s: %s", event_id, exc)
            return False

    def pending_uplink(self, limit: int = 20, min_captured_at: Optional[str] = None) -> List[Event]:
        if min_captured_at is not None:
            return self._select(
                "WHERE uplink_forwarded_at IS NULL AND captured_at >= ? ORDER BY captured_at ASC LIMIT ?",
                (min_captured_at, limit),
            )
        return self._select(
            "WHERE uplink_forwarded_at IS NULL ORDER BY captured_at ASC LIMIT ?",
            (limit,),
        )

    def mark_uplinked(self, event_id: str) -> bool:
        try:
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE events SET uplink_forwarded_at = CURRENT_TIMESTAMP "
                    "WHERE event_id = ? AND uplink_forwarded_at IS NULL",
                    (event_id,),
                )
                if cur.rowcount == 1:
                    return True
                row = conn.execute(
                    "SELECT uplink_forwarded_at IS NOT NULL FROM events WHERE event_id = ?",
                    (event_id,),
                ).fetchone()
                if row and row[0]:
                    logger.debug("Event %s already marked uplinked", event_id)
                    return True
            return False
        except sqlite3.Error as exc:
            logger.error("DB uplink update failed for %s: %s", event_id, exc)
            return False

    def uplink_stats(self, min_captured_at: Optional[str] = None) -> Dict[str, Any]:
        try:
            with self._connect() as conn:
                if min_captured_at is not None:
                    backlog = conn.execute(
                        "SELECT COUNT(*) FROM events WHERE uplink_forwarded_at IS NULL AND captured_at >= ?",
                        (min_captured_at,),
                    ).fetchone()[0]
                    expired = conn.execute(
                        "SELECT COUNT(*) FROM events WHERE uplink_forwarded_at IS NULL AND captured_at < ?",
                        (min_captured_at,),
                    ).fetchone()[0]
                else:
                    backlog = conn.execute(
                        "SELECT COUNT(*) FROM events WHERE uplink_forwarded_at IS NULL"
                    ).fetchone()[0]
                    expired = 0
                last_up = conn.execute(
                    "SELECT MAX(uplink_forwarded_at) FROM events"
                ).fetchone()[0]
            return {
                "uplink_backlog": int(backlog),
                "uplink_expired": int(expired),
                "last_uplinked_at": _utc_sqlite_to_kst_iso(last_up),
            }
        except sqlite3.Error as exc:
            logger.error("DB uplink_stats query failed: %s", exc)
            return {"uplink_backlog": -1, "uplink_expired": -1, "last_uplinked_at": None}

    def clear_snapshots(self, paths: List[str]) -> bool:
        try:
            with self._connect() as conn:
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
            with self._connect() as conn:
                unpub = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE source = 'camera' AND mqtt_published_at IS NULL"
                ).fetchone()[0]
                last_pub = conn.execute(
                    "SELECT MAX(mqtt_published_at) FROM events WHERE source = 'camera'"
                ).fetchone()[0]
            return {"unpublished_count": int(unpub), "last_published_at": last_pub}
        except sqlite3.Error as exc:
            logger.error("DB publish_stats query failed: %s", exc)
            return {"unpublished_count": -1, "last_published_at": None}

    def save_reading(
        self,
        sensor_id: str,
        sensor_type: str,
        value: float,
        unit: str,
        measured_at: str,
    ) -> str:
        try:
            with self._connect() as conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO sensor_readings (sensor_id, type, value, unit, measured_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (sensor_id, sensor_type, float(value), unit, measured_at),
                )
            return "inserted" if cur.rowcount > 0 else "duplicate"
        except sqlite3.Error as exc:
            logger.error("DB save_reading failed for %s: %s", sensor_id, exc)
            return "error"

    def latest_readings(self) -> List[Dict[str, Any]]:
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT r.id, r.sensor_id, r.type, r.value, r.unit, r.measured_at, r.received_at "
                    "FROM sensor_readings r "
                    "INNER JOIN (SELECT sensor_id, MAX(id) AS max_id FROM sensor_readings GROUP BY sensor_id) latest "
                    "ON r.id = latest.max_id ORDER BY r.sensor_id"
                ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            logger.error("DB latest_readings query failed: %s", exc)
            return []

    def readings(
        self,
        sensor_id: str,
        from_ts: Optional[str] = None,
        to_ts: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = ["sensor_id = ?"]
        params: List[Any] = [sensor_id]
        if from_ts:
            clauses.append("measured_at >= ?")
            params.append(from_ts)
        if to_ts:
            clauses.append("measured_at <= ?")
            params.append(to_ts)
        params.append(int(limit))
        sql = (
            "SELECT id, sensor_id, type, value, unit, measured_at, received_at "
            f"FROM sensor_readings WHERE {' AND '.join(clauses)} "
            "ORDER BY measured_at DESC LIMIT ?"
        )
        try:
            with self._connect() as conn:
                rows = conn.execute(sql, tuple(params)).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            logger.error("DB readings query failed for %s: %s", sensor_id, exc)
            return []


    def delete_events_before(self, cutoff_kst_iso: str, batch: int = 5000) -> Dict[str, Any]:
        limit = max(1, int(batch))
        deleted_total = 0
        deleted_unforwarded = 0
        deleted_unpublished = 0
        snapshot_paths: List[str] = []
        try:
            while True:
                with self._connect() as conn:
                    rows = conn.execute(
                        "SELECT event_id, snapshot_path, uplink_forwarded_at, source, mqtt_published_at "
                        "FROM events "
                        "WHERE captured_at < ? "
                        "  AND event_id NOT IN ("
                        "      SELECT alert_event_id FROM sensor_alert_state WHERE alert_event_id IS NOT NULL"
                        "  ) "
                        "LIMIT ?",
                        (cutoff_kst_iso, limit),
                    ).fetchall()
                    if not rows:
                        break
                    eids = [r["event_id"] for r in rows]
                    for r in rows:
                        sp = r["snapshot_path"]
                        if sp:
                            snapshot_paths.append(str(sp))
                        if r["uplink_forwarded_at"] is None:
                            deleted_unforwarded += 1
                        if r["source"] == "camera" and r["mqtt_published_at"] is None:
                            deleted_unpublished += 1
                    batch_deleted = 0
                    for i in range(0, len(eids), 500):
                        chunk = eids[i : i + 500]
                        placeholders = ",".join("?" for _ in chunk)
                        cur = conn.execute(
                            f"DELETE FROM events WHERE event_id IN ({placeholders})",
                            chunk,
                        )
                        batch_deleted += int(cur.rowcount)
                    deleted_total += batch_deleted
                    if batch_deleted <= 0:
                        break
            return {
                "deleted": deleted_total,
                "deleted_unforwarded": deleted_unforwarded,
                "deleted_unpublished": deleted_unpublished,
                "snapshot_paths": snapshot_paths,
            }
        except sqlite3.Error as exc:
            logger.error("DB delete_events_before failed after %d rows: %s", deleted_total, exc)
            return {
                "deleted": deleted_total,
                "deleted_unforwarded": deleted_unforwarded,
                "deleted_unpublished": deleted_unpublished,
                "snapshot_paths": snapshot_paths,
            }

    def wal_checkpoint_truncate(self) -> bool:
        try:
            with self._connect() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            return True
        except sqlite3.Error as exc:
            logger.warning("PRAGMA wal_checkpoint(TRUNCATE) failed: %s", exc)
            return False

    def delete_readings_before(self, cutoff_iso: str, batch_size: int = 5000) -> int:
        total = 0
        limit = max(1, int(batch_size))
        try:
            while True:
                with self._connect() as conn:
                    cur = conn.execute(
                        "DELETE FROM sensor_readings WHERE id IN ("
                        "    SELECT id FROM sensor_readings WHERE measured_at < ? LIMIT ?"
                        ")",
                        (cutoff_iso, limit),
                    )
                    deleted = int(cur.rowcount)
                if deleted <= 0:
                    break
                total += deleted
            return total
        except sqlite3.Error as exc:
            logger.error("DB delete_readings_before failed after %d rows: %s", total, exc)
            return total

    def inbox_put(self, topic: str, payload: str, received_at: str) -> bool:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO sensor_inbox (topic, payload, received_at) VALUES (?, ?, ?)",
                    (topic, payload, received_at),
                )
            return True
        except sqlite3.Error as exc:
            logger.error("DB inbox_put failed on %s: %s", topic, exc)
            return False

    def inbox_fetch(self, limit: int = 200) -> List[Dict[str, Any]]:
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT id, topic, payload, received_at FROM sensor_inbox "
                    "ORDER BY id ASC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            logger.error("DB inbox_fetch failed: %s", exc)
            return []

    def inbox_delete(self, ids: List[int]) -> bool:
        if not ids:
            return True
        placeholders = ",".join("?" for _ in ids)
        try:
            with self._connect() as conn:
                conn.execute(
                    f"DELETE FROM sensor_inbox WHERE id IN ({placeholders})",
                    tuple(int(i) for i in ids),
                )
            return True
        except sqlite3.Error as exc:
            logger.error("DB inbox_delete failed (%d ids): %s", len(ids), exc)
            return False

    def inbox_count(self) -> int:
        try:
            with self._connect() as conn:
                row = conn.execute("SELECT COUNT(*) FROM sensor_inbox").fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error as exc:
            logger.error("DB inbox_count failed: %s", exc)
            return -1

