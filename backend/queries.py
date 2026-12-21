"""Read-only SQL queries and snapshot path validation (no FastAPI dependency)."""

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.timeutil import parse_iso_dt, utc_sqlite_to_kst_iso


class InvalidCursorError(ValueError):
    """Raised when the pagination cursor `before` has an invalid format."""


EVENT_COLUMNS = (
    "event_id, event_type, class_name, confidence, bbox_json, camera_id, "
    "captured_at, inference_ms, snapshot_path, status, source, "
    "created_at, mqtt_published_at, uplink_forwarded_at"
)


def parse_before_cursor(before: str) -> Tuple[str, str]:
    parts = before.split("|")
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise InvalidCursorError("Cursor must be '<captured_at>|<event_id>'")
    cap_ts, ev_id = parts[0].strip().replace(" ", "+"), parts[1].strip()
    if parse_iso_dt(cap_ts) is None:
        raise InvalidCursorError("Cursor timestamp must be ISO 8601")
    return cap_ts, ev_id


def _row_to_event(row: sqlite3.Row) -> Dict[str, Any]:
    raw_bbox = row["bbox_json"]
    try:
        bbox = json.loads(raw_bbox) if raw_bbox else []
    except (ValueError, TypeError):
        bbox = []
    pub_raw = row["mqtt_published_at"]
    up_raw = row["uplink_forwarded_at"]
    return {
        "event_id": row["event_id"],
        "event_type": row["event_type"],
        "class_name": row["class_name"],
        "confidence": float(row["confidence"]),
        "bbox": bbox,
        "camera_id": row["camera_id"],
        "captured_at": row["captured_at"],
        "inference_ms": row["inference_ms"],
        "snapshot_path": row["snapshot_path"],
        "status": row["status"],
        "source": row["source"],
        "created_at": utc_sqlite_to_kst_iso(row["created_at"]),
        "mqtt_published_at": utc_sqlite_to_kst_iso(pub_raw),
        "uplink_forwarded_at": utc_sqlite_to_kst_iso(up_raw),
        "published": pub_raw is not None,
        "uplinked": up_raw is not None,
    }


def list_events(
    conn: sqlite3.Connection,
    limit: int = 50,
    event_type: Optional[str] = None,
    class_name: Optional[str] = None,
    source: Optional[str] = None,
    before: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    clauses: List[str] = []
    params: List[Any] = []

    if event_type is not None:
        clauses.append("event_type = ?")
        params.append(event_type)
    if class_name is not None:
        clauses.append("class_name = ?")
        params.append(class_name)
    if source is not None:
        clauses.append("source = ?")
        params.append(source)
    if before is not None:
        cap_ts, ev_id = parse_before_cursor(before)
        clauses.append("(captured_at < ? OR (captured_at = ? AND event_id < ?))")
        params.extend([cap_ts, cap_ts, ev_id])

    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT {EVENT_COLUMNS} FROM events{where_sql} "
        "ORDER BY captured_at DESC, event_id DESC LIMIT ?"
    )
    params.append(int(limit))

    rows = conn.execute(sql, tuple(params)).fetchall()
    items = [_row_to_event(r) for r in rows]
    next_before = (
        f"{items[-1]['captured_at']}|{items[-1]['event_id']}"
        if len(items) == int(limit)
        else None
    )
    return items, next_before


def get_event(conn: sqlite3.Connection, event_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        f"SELECT {EVENT_COLUMNS} FROM events WHERE event_id = ?",
        (event_id,),
    ).fetchone()
    return _row_to_event(row) if row is not None else None


def resolve_snapshot(
    root: Path,
    snapshot_dir: Path,
    snapshot_path: Optional[str],
) -> Optional[Path]:
    if not snapshot_path or not isinstance(snapshot_path, str):
        return None
    rel = Path(snapshot_path)
    if rel.is_absolute():
        return None
    base_dir = (Path(root) / snapshot_dir).resolve()
    try:
        candidate = (Path(root) / rel).resolve()
        candidate.relative_to(base_dir)
    except (OSError, ValueError):
        return None
    if candidate.suffix.lower() not in (".jpg", ".jpeg"):
        return None
    if not candidate.is_file():
        return None
    return candidate
