import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    class_name TEXT NOT NULL,
    confidence REAL NOT NULL,
    bbox_json TEXT NOT NULL,
    camera_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    inference_ms REAL,
    snapshot_path TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    mqtt_published_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_captured ON events(captured_at);
CREATE INDEX IF NOT EXISTS idx_events_class ON events(class_name, captured_at);
"""

SENSOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS sensor_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sensor_id TEXT NOT NULL,
    type TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT,
    measured_at TEXT NOT NULL,
    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_sensor_time ON sensor_readings(sensor_id, measured_at);
CREATE TABLE IF NOT EXISTS sensor_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    payload TEXT NOT NULL,
    received_at TEXT NOT NULL
);
"""


@contextmanager
def connect(db_path: Path, timeout: float = 5.0) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _safe_add_column(conn: sqlite3.Connection, sql: str) -> None:
    try:
        conn.execute(sql)
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc).lower():
            raise


def migrate(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(events)").fetchall()}
    if "uplink_forwarded_at" not in cols:
        _safe_add_column(conn, "ALTER TABLE events ADD COLUMN uplink_forwarded_at TEXT")
    if "source" not in cols:
        _safe_add_column(conn, "ALTER TABLE events ADD COLUMN source TEXT NOT NULL DEFAULT 'camera'")
    if "details_json" not in cols:
        _safe_add_column(conn, "ALTER TABLE events ADD COLUMN details_json TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_events_uplink ON events(uplink_forwarded_at, captured_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, captured_at)"
    )
    conn.executescript(SENSOR_SCHEMA)
    has_ux = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='ux_sensor_reading'"
    ).fetchone()
    if not has_ux:
        # Run one-time deduplication before creating unique index
        conn.execute(
            "DELETE FROM sensor_readings "
            "WHERE id NOT IN ("
            "    SELECT MIN(id) FROM sensor_readings GROUP BY sensor_id, type, measured_at"
            ")"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_sensor_reading "
            "ON sensor_readings(sensor_id, type, measured_at)"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sensor_measured "
        "ON sensor_readings(measured_at)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sensor_alert_state (
            sensor_id        TEXT NOT NULL,
            rule_key         TEXT NOT NULL,
            state            TEXT NOT NULL,
            since            TEXT NOT NULL,
            alert_event_id   TEXT,
            suppressed       INTEGER NOT NULL DEFAULT 0,
            last_value       REAL,
            last_measured_at TEXT,
            last_reminder_at TEXT,
            updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (sensor_id, rule_key)
        )
        """
    )


def init_db(db_path: Path, timeout: float = 5.0) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path, timeout=timeout) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        migrate(conn)
