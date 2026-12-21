#!/usr/bin/env python3
"""Online SQLite backup for EdgeSentinel with integrity check, space guard, and rotation."""

import argparse
import json
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parents[1]
KST = timezone(timedelta(hours=9))


def _db_total_bytes(db_path: Path) -> int:
    total = 0
    for p in (db_path, Path(str(db_path) + "-wal")):
        try:
            total += p.stat().st_size
        except OSError:
            continue
    return total


def backup_database(
    db_path: Path,
    dest_dir: Path,
    keep: int = 7,
    now_dt: Optional[datetime] = None,
    free_bytes_fn: Optional[Callable[[Path], int]] = None,
) -> Dict[str, Any]:
    src_path = Path(db_path).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Database file not found: {src_path}")

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)

    needed_bytes = max(1, _db_total_bytes(src_path)) * 2
    free_bytes = free_bytes_fn(dest) if free_bytes_fn is not None else shutil.disk_usage(dest).free
    if free_bytes < needed_bytes:
        raise RuntimeError(
            f"Insufficient disk space in {dest}: free={free_bytes} bytes, required>={needed_bytes} bytes (2x DB size)"
        )

    ref = now_dt if now_dt is not None else datetime.now(KST)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=KST)
    stamp = ref.astimezone(KST).strftime("%Y%m%d-%H%M%S")
    out_path = dest / f"edgesentinel-{stamp}.db"
    suffix = 1
    while out_path.exists():
        out_path = dest / f"edgesentinel-{stamp}-{suffix}.db"
        suffix += 1

    t0 = time.monotonic()
    uri = f"file:{quote(src_path.as_posix())}?mode=ro"
    src_conn: Optional[sqlite3.Connection] = None
    dst_conn: Optional[sqlite3.Connection] = None
    try:
        src_conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        dst_conn = sqlite3.connect(str(out_path))
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except Exception:
        if dst_conn is not None:
            dst_conn.close()
            dst_conn = None
        out_path.unlink(missing_ok=True)
        raise
    finally:
        if src_conn is not None:
            src_conn.close()
        if dst_conn is not None:
            dst_conn.close()

    # Verify integrity of backup copy
    chk_conn = sqlite3.connect(str(out_path))
    try:
        rows = chk_conn.execute("PRAGMA integrity_check").fetchall()
    finally:
        chk_conn.close()
    if rows != [("ok",)]:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"Backup integrity_check failed: {rows}")

    # Prune old backups beyond --keep
    pruned = 0
    keep_n = max(1, int(keep))
    existing = sorted(dest.glob("edgesentinel-*.db"), key=lambda p: p.name)
    if len(existing) > keep_n:
        for old_file in existing[: len(existing) - keep_n]:
            try:
                old_file.unlink()
                pruned += 1
            except OSError:
                continue

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    return {
        "path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "duration_ms": elapsed_ms,
        "pruned": pruned,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Online SQLite backup for EdgeSentinel.")
    parser.add_argument("--config", default=str(ROOT / "config" / "config.yaml"), help="config.yaml path")
    parser.add_argument("--dest", default=None, help="Backup destination directory (default: data/backups)")
    parser.add_argument("--keep", type=int, default=7, help="Number of backup files to retain (default: 7)")
    args = parser.parse_args(argv)

    cfg_path = Path(args.config)
    cfg: Dict[str, Any] = {}
    if cfg_path.is_file():
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    st_cfg = cfg.get("storage") if isinstance(cfg.get("storage"), dict) else {}
    db_rel = st_cfg.get("db_path", "data/edgesentinel.db")
    db_path = Path(db_rel) if Path(db_rel).is_absolute() else (ROOT / db_rel)
    dest_dir = Path(args.dest) if args.dest else (ROOT / "data" / "backups")

    try:
        result = backup_database(db_path=db_path, dest_dir=dest_dir, keep=args.keep)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
