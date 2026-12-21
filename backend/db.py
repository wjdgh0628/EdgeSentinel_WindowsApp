"""Read-only SQLite connection helper for the backend (never writes or migrates)."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class DatabaseUnavailable(Exception):
    """Raised when the SQLite database file is missing or cannot be opened read-only."""


@contextmanager
def connect_ro(db_path: Path, timeout: float = 5.0) -> Iterator[sqlite3.Connection]:
    resolved = Path(db_path).resolve()
    if not resolved.is_file():
        raise DatabaseUnavailable(f"Database file not found: {resolved}")
    try:
        conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=float(timeout))
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise DatabaseUnavailable(f"Failed to open read-only database: {exc}") from exc
    try:
        yield conn
    finally:
        conn.close()
