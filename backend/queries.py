"""Read-only SQL queries and snapshot path validation (no FastAPI dependency)."""

import json
import math
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.timeutil import KST, InvalidRangeError, parse_iso_dt, utc_sqlite_to_kst_iso

SENSOR_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
BUCKET_SECONDS: Dict[str, int] = {"1m": 60, "5m": 300, "1h": 3600}


class InvalidCursorError(ValueError):
    """Raised when the pagination cursor `before` has an invalid format."""


class InvalidParameterError(ValueError):
    """Raised when a path/query parameter fails validation."""


EVENT_COLUMNS_BASE = (
    "event_id, event_type, class_name, confidence, bbox_json, camera_id, "
    "captured_at, inference_ms, snapshot_path, status, source, "
    "created_at, mqtt_published_at, uplink_forwarded_at"
)
EVENT_COLUMNS = EVENT_COLUMNS_BASE + ", details_json"


def _has_details_json(conn: sqlite3.Connection) -> bool:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
    return "details_json" in cols


def _event_columns_for(conn: sqlite3.Connection) -> str:
    return EVENT_COLUMNS if _has_details_json(conn) else EVENT_COLUMNS_BASE


def validate_sensor_id(sensor_id: str) -> str:
    if not isinstance(sensor_id, str) or not SENSOR_ID_RE.match(sensor_id):
        raise InvalidParameterError("sensor_id must match ^[A-Za-z0-9_.-]{1,64}$")
    return sensor_id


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
    details = None
    if "details_json" in row.keys() and row["details_json"]:
        try:
            parsed_det = json.loads(row["details_json"])
            if isinstance(parsed_det, dict):
                details = parsed_det
        except (ValueError, TypeError):
            details = None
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
        "details": details,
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
    from_ts: Optional[str] = None,
    to_ts: Optional[str] = None,
    zone_id: Optional[str] = None,
    line_id: Optional[str] = None,
    track_id: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    clauses: List[str] = []
    params: List[Any] = []

    if before is not None:
        cap_ts, ev_id = parse_before_cursor(before)
        clauses.append("(captured_at < ? OR (captured_at = ? AND event_id < ?))")
        params.extend([cap_ts, cap_ts, ev_id])

    has_details = _has_details_json(conn)
    if (zone_id is not None or line_id is not None or track_id is not None) and not has_details:
        return [], None

    if event_type is not None:
        clauses.append("event_type = ?")
        params.append(event_type)
    if class_name is not None:
        clauses.append("class_name = ?")
        params.append(class_name)
    if source is not None:
        clauses.append("source = ?")
        params.append(source)
    if from_ts is not None:
        clauses.append("captured_at >= ?")
        params.append(from_ts)
    if to_ts is not None:
        clauses.append("captured_at < ?")
        params.append(to_ts)
    if zone_id is not None:
        clauses.append("json_extract(details_json, '$.zone_id') = ?")
        params.append(zone_id)
    if line_id is not None:
        clauses.append("json_extract(details_json, '$.line_id') = ?")
        params.append(line_id)
    if track_id is not None:
        clauses.append("json_extract(details_json, '$.track_id') = ?")
        params.append(int(track_id))

    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    cols = _event_columns_for(conn)
    sql = (
        f"SELECT {cols} FROM events{where_sql} "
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
    cols = _event_columns_for(conn)
    row = conn.execute(
        f"SELECT {cols} FROM events WHERE event_id = ?",
        (event_id,),
    ).fetchone()
    return _row_to_event(row) if row is not None else None


def event_type_counts(
    conn: sqlite3.Connection,
    from_ts: str,
    to_ts: str,
) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT event_type, class_name, source, COUNT(*) AS cnt "
        "FROM events "
        "WHERE captured_at >= ? AND captured_at < ? "
        "GROUP BY event_type, class_name, source "
        "ORDER BY cnt DESC, event_type ASC, class_name ASC",
        (from_ts, to_ts),
    ).fetchall()
    return [
        {
            "event_type": r["event_type"],
            "class_name": r["class_name"],
            "source": r["source"],
            "count": int(r["cnt"]),
        }
        for r in rows
    ]


def list_sensors_latest(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Return latest reading per sensor ordered by MAX(measured_at) (not MAX(id))."""
    rows = conn.execute(
        "SELECT r.id, r.sensor_id, r.type, r.value, r.unit, r.measured_at, r.received_at "
        "FROM sensor_readings r "
        "INNER JOIN ("
        "    SELECT sensor_id, MAX(measured_at) AS max_measured "
        "    FROM sensor_readings "
        "    GROUP BY sensor_id"
        ") m ON r.sensor_id = m.sensor_id AND r.measured_at = m.max_measured "
        "ORDER BY r.sensor_id ASC, r.id DESC"
    ).fetchall()
    out: List[Dict[str, Any]] = []
    seen = set()
    for r in rows:
        sid = r["sensor_id"]
        if sid in seen:
            continue
        seen.add(sid)
        out.append({
            "sensor_id": sid,
            "type": r["type"],
            "value": float(r["value"]),
            "unit": r["unit"],
            "measured_at": r["measured_at"],
            "received_at": utc_sqlite_to_kst_iso(r["received_at"]),
        })
    return out


def list_sensor_readings(
    conn: sqlite3.Connection,
    sensor_id: str,
    from_ts: str,
    to_ts: str,
    limit: int = 1000,
) -> Tuple[List[Dict[str, Any]], bool]:
    sid = validate_sensor_id(sensor_id)
    lim = int(limit)
    rows = conn.execute(
        "SELECT id, sensor_id, type, value, unit, measured_at, received_at "
        "FROM sensor_readings "
        "WHERE sensor_id = ? AND measured_at >= ? AND measured_at < ? "
        "ORDER BY measured_at ASC, id ASC LIMIT ?",
        (sid, from_ts, to_ts, lim + 1),
    ).fetchall()
    truncated = len(rows) > lim
    sliced = rows[:lim]
    items = [
        {
            "sensor_id": r["sensor_id"],
            "type": r["type"],
            "value": float(r["value"]),
            "unit": r["unit"],
            "measured_at": r["measured_at"],
            "received_at": utc_sqlite_to_kst_iso(r["received_at"]),
        }
        for r in sliced
    ]
    return items, truncated


def sensor_summary(
    conn: sqlite3.Connection,
    sensor_id: str,
    from_ts: str,
    to_ts: str,
    bucket: str = "1m",
    max_buckets: int = 1500,
    max_rows: int = 50000,
) -> List[Dict[str, Any]]:
    sid = validate_sensor_id(sensor_id)
    if bucket not in BUCKET_SECONDS:
        raise InvalidParameterError("bucket must be one of: 1m, 5m, 1h")
    bucket_sec = BUCKET_SECONDS[bucket]

    from_dt = parse_iso_dt(from_ts)
    to_dt = parse_iso_dt(to_ts)
    if from_dt is None or to_dt is None or from_dt >= to_dt:
        raise InvalidRangeError("Invalid range for summary")
    num_buckets = math.ceil((to_dt - from_dt).total_seconds() / bucket_sec)
    if num_buckets > int(max_buckets):
        raise InvalidRangeError(f"Bucket count ({num_buckets}) exceeds limit ({max_buckets})")

    rows = conn.execute(
        "SELECT value, measured_at "
        "FROM sensor_readings "
        "WHERE sensor_id = ? AND measured_at >= ? AND measured_at < ? "
        "ORDER BY measured_at ASC LIMIT ?",
        (sid, from_ts, to_ts, int(max_rows) + 1),
    ).fetchall()
    if len(rows) > int(max_rows):
        raise InvalidRangeError(f"Reading count exceeds {max_rows}; narrow the time range")

    buckets: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        dt = parse_iso_dt(r["measured_at"])
        if dt is None:
            continue
        b_epoch = (int(dt.timestamp()) // bucket_sec) * bucket_sec
        val = float(r["value"])
        slot = buckets.get(b_epoch)
        if slot is None:
            buckets[b_epoch] = {"min": val, "max": val, "sum": val, "count": 1}
        else:
            if val < slot["min"]:
                slot["min"] = val
            if val > slot["max"]:
                slot["max"] = val
            slot["sum"] += val
            slot["count"] += 1

    out: List[Dict[str, Any]] = []
    for b_epoch in sorted(buckets.keys()):
        slot = buckets[b_epoch]
        out.append({
            "start": datetime.fromtimestamp(b_epoch, tz=KST).isoformat(timespec="seconds"),
            "min": round(slot["min"], 4),
            "max": round(slot["max"], 4),
            "avg": round(slot["sum"] / slot["count"], 4),
            "count": int(slot["count"]),
        })
    return out


def daily_stats(
    conn: sqlite3.Connection,
    from_ts: str,
    to_ts: str,
    uplink_min_captured_at: Optional[str] = None,
) -> Dict[str, Any]:
    by_class_rows = conn.execute(
        "SELECT class_name, COUNT(*) AS cnt FROM events "
        "WHERE captured_at >= ? AND captured_at < ? GROUP BY class_name",
        (from_ts, to_ts),
    ).fetchall()
    by_type_rows = conn.execute(
        "SELECT event_type, COUNT(*) AS cnt FROM events "
        "WHERE captured_at >= ? AND captured_at < ? GROUP BY event_type",
        (from_ts, to_ts),
    ).fetchall()
    sensor_alerts = conn.execute(
        "SELECT COUNT(*) FROM events "
        "WHERE source = 'sensor' AND event_type = 'sensor_alert' AND captured_at >= ? AND captured_at < ?",
        (from_ts, to_ts),
    ).fetchone()[0]
    sensor_alerts_cleared = conn.execute(
        "SELECT COUNT(*) FROM events "
        "WHERE source = 'sensor' AND event_type = 'sensor_alert_cleared' AND captured_at >= ? AND captured_at < ?",
        (from_ts, to_ts),
    ).fetchone()[0]
    unpublished_count = conn.execute(
        "SELECT COUNT(*) FROM events "
        "WHERE source = 'camera' AND mqtt_published_at IS NULL"
    ).fetchone()[0]
    if uplink_min_captured_at is not None:
        uplink_backlog = conn.execute(
            "SELECT COUNT(*) FROM events WHERE uplink_forwarded_at IS NULL AND captured_at >= ?",
            (uplink_min_captured_at,),
        ).fetchone()[0]
        uplink_expired = conn.execute(
            "SELECT COUNT(*) FROM events WHERE uplink_forwarded_at IS NULL AND captured_at < ?",
            (uplink_min_captured_at,),
        ).fetchone()[0]
    else:
        uplink_backlog = conn.execute(
            "SELECT COUNT(*) FROM events WHERE uplink_forwarded_at IS NULL"
        ).fetchone()[0]
        uplink_expired = 0
    readings_count = conn.execute(
        "SELECT COUNT(*) FROM sensor_readings "
        "WHERE measured_at >= ? AND measured_at < ?",
        (from_ts, to_ts),
    ).fetchone()[0]

    by_type = {r["event_type"]: int(r["cnt"]) for r in by_type_rows}
    line_in_cnt = 0
    line_out_cnt = 0
    if _has_details_json(conn):
        dir_rows = conn.execute(
            "SELECT json_extract(details_json, '$.direction') AS d, COUNT(*) AS cnt "
            "FROM events "
            "WHERE event_type = 'line_cross' AND captured_at >= ? AND captured_at < ? "
            "GROUP BY 1",
            (from_ts, to_ts),
        ).fetchall()
        for dr in dir_rows:
            if dr["d"] == "in":
                line_in_cnt = int(dr["cnt"])
            elif dr["d"] == "out":
                line_out_cnt = int(dr["cnt"])

    return {
        "events_by_class": {r["class_name"]: int(r["cnt"]) for r in by_class_rows},
        "events_by_type": by_type,
        "sensor_alerts": int(sensor_alerts),
        "sensor_alerts_cleared": int(sensor_alerts_cleared),
        "unpublished_count": int(unpublished_count),
        "uplink_backlog": int(uplink_backlog),
        "uplink_expired": int(uplink_expired),
        "readings_count": int(readings_count),
        "zone_enter": int(by_type.get("zone_enter", 0)),
        "zone_dwell": int(by_type.get("zone_dwell", 0)),
        "zone_exit": int(by_type.get("zone_exit", 0)),
        "line_cross": int(by_type.get("line_cross", 0)),
        "line_in": line_in_cnt,
        "line_out": line_out_cnt,
    }




def get_sensor_alert_states(
    conn: sqlite3.Connection,
    rule_keys: Optional[Any] = None,
) -> Dict[str, Dict[str, Any]]:
    """Read sensor_alert_state read-only; filters to active rule_keys and returns {} on legacy DB."""
    params: Tuple[Any, ...] = ()
    where_sql = ""
    if rule_keys is not None:
        key_list = sorted(set(rule_keys))
        if not key_list:
            return {}
        placeholders = ",".join("?" for _ in key_list)
        where_sql = f"WHERE rule_key IN ({placeholders}) "
        params = tuple(key_list)
    try:
        rows = conn.execute(
            "SELECT sensor_id, rule_key, state, since "
            "FROM sensor_alert_state "
            f"{where_sql}"
            "ORDER BY CASE WHEN state = 'alert' THEN 0 ELSE 1 END, since DESC",
            params,
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        sid = r["sensor_id"]
        if sid not in out:
            out[sid] = {
                "state": r["state"],
                "since": r["since"],
                "rule_key": r["rule_key"],
            }
    return out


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


def line_counts(
    conn: sqlite3.Connection,
    from_ts: str,
    to_ts: str,
    line_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if not _has_details_json(conn):
        return []
    sql = (
        "SELECT json_extract(details_json, '$.line_id') AS line_id, "
        "       json_extract(details_json, '$.direction') AS direction, "
        "       class_name, COUNT(*) AS cnt "
        "FROM events "
        "WHERE event_type = 'line_cross' AND captured_at >= ? AND captured_at < ?"
    )
    params: List[Any] = [from_ts, to_ts]
    if line_id is not None:
        sql += " AND json_extract(details_json, '$.line_id') = ?"
        params.append(line_id)
    sql += " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "line_id": r["line_id"],
            "direction": r["direction"],
            "class_name": r["class_name"],
            "count": int(r["cnt"]),
        }
        for r in rows
    ]


def line_counts_by_bucket(
    conn: sqlite3.Connection,
    from_ts: str,
    to_ts: str,
    bucket: str = "hour",
    line_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if bucket == "hour":
        prefix_len = 13  # YYYY-MM-DDTHH
    elif bucket == "day":
        prefix_len = 10  # YYYY-MM-DD
    else:
        raise InvalidParameterError(f"Unsupported line bucket: {bucket!r} (allowed: 'hour', 'day')")

    if not _has_details_json(conn):
        return []

    sql = (
        f"SELECT substr(captured_at, 1, {prefix_len}) AS bucket, "
        "       json_extract(details_json, '$.line_id') AS line_id, "
        "       json_extract(details_json, '$.direction') AS direction, "
        "       class_name, COUNT(*) AS cnt "
        "FROM events "
        "WHERE event_type = 'line_cross' AND captured_at >= ? AND captured_at < ?"
    )
    params: List[Any] = [from_ts, to_ts]
    if line_id is not None:
        sql += " AND json_extract(details_json, '$.line_id') = ?"
        params.append(line_id)
    sql += " GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "bucket": r["bucket"],
            "line_id": r["line_id"],
            "direction": r["direction"],
            "class_name": r["class_name"],
            "count": int(r["cnt"]),
        }
        for r in rows
    ]


def zone_stats(
    conn: sqlite3.Connection,
    from_ts: str,
    to_ts: str,
    zone_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if not _has_details_json(conn):
        return []
    sql = (
        "SELECT json_extract(details_json, '$.zone_id') AS zone_id, "
        "       SUM(CASE WHEN event_type = 'zone_enter' THEN 1 ELSE 0 END) AS enter_cnt, "
        "       SUM(CASE WHEN event_type = 'zone_dwell' THEN 1 ELSE 0 END) AS dwell_cnt, "
        "       SUM(CASE WHEN event_type = 'zone_exit' THEN 1 ELSE 0 END) AS exit_cnt, "
        "       AVG(CASE WHEN event_type = 'zone_exit' "
        "                THEN CAST(json_extract(details_json, '$.dwell_sec') AS REAL) END) AS avg_dwell, "
        "       MAX(CASE WHEN event_type = 'zone_exit' "
        "                THEN CAST(json_extract(details_json, '$.dwell_sec') AS REAL) END) AS max_dwell "
        "FROM events "
        "WHERE event_type IN ('zone_enter', 'zone_dwell', 'zone_exit') "
        "  AND captured_at >= ? AND captured_at < ?"
    )
    params: List[Any] = [from_ts, to_ts]
    if zone_id is not None:
        sql += " AND json_extract(details_json, '$.zone_id') = ?"
        params.append(zone_id)
    sql += " GROUP BY 1 ORDER BY 1"
    rows = conn.execute(sql, params).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        zid = r["zone_id"]
        if zid is None:
            continue
        exit_cnt = int(r["exit_cnt"] or 0)
        avg_d = round(float(r["avg_dwell"]), 2) if (exit_cnt > 0 and r["avg_dwell"] is not None) else None
        max_d = round(float(r["max_dwell"]), 2) if (exit_cnt > 0 and r["max_dwell"] is not None) else None
        out.append(
            {
                "zone_id": zid,
                "enter": int(r["enter_cnt"] or 0),
                "dwell": int(r["dwell_cnt"] or 0),
                "exit": exit_cnt,
                "avg_dwell_sec": avg_d,
                "max_dwell_sec": max_d,
            }
        )
    return out
