"""Backend configuration dataclass loaded from config/config.yaml."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List

from database.sensor_rules import extract_rule_keys

import yaml


@dataclass
class BackendSettings:
    root: Path
    db_path: Path
    snapshot_dir: Path
    busy_timeout_sec: float = 5.0
    device_id: str = "orangepi-01"
    sensors_stale_sec: float = 90.0
    host: str = "127.0.0.1"
    port: int = 8000
    token_env: str = "EDGESENTINEL_BACKEND_TOKEN"
    shm_dir: Path = Path("/dev/shm/edgesentinel")
    status_stale_sec: float = 30.0
    max_page_size: int = 200
    sensor_rule_keys: FrozenSet[str] = field(default_factory=frozenset)
    uplink_max_backlog_age_hours: float = 72.0
    events_mode: str = "track"
    analytics_zones: List[Dict[str, Any]] = field(default_factory=list)
    analytics_lines: List[Dict[str, Any]] = field(default_factory=list)


def load_settings(config_path: Path, root: Path) -> BackendSettings:
    cfg: Dict[str, Any] = {}
    if Path(config_path).exists():
        with Path(config_path).open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

    st_cfg = cfg.get("storage") or {}
    sen_cfg = cfg.get("sensors") or {}
    up_cfg = cfg.get("uplink") or {}
    be_cfg = cfg.get("backend") or {}
    ev_cfg = cfg.get("events") or {}
    an_cfg = cfg.get("analytics") or {}

    db_rel = st_cfg.get("db_path", "data/edgesentinel.db")
    snap_rel = st_cfg.get("snapshot_dir", "data/events")
    db_path = Path(db_rel) if Path(db_rel).is_absolute() else (Path(root) / db_rel)
    snapshot_dir = Path(snap_rel)

    raw_zones = an_cfg.get("zones") or []
    raw_lines = an_cfg.get("lines") or []
    zones = [dict(z) for z in raw_zones if isinstance(z, dict)]
    lines = [dict(l) for l in raw_lines if isinstance(l, dict)]

    return BackendSettings(
        root=Path(root),
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        busy_timeout_sec=float(st_cfg.get("busy_timeout_sec", 5.0)),
        device_id=str(cfg.get("device_id", "orangepi-01")),
        sensors_stale_sec=float(sen_cfg.get("stale_sec", 60.0)) + 30.0,
        host=str(be_cfg.get("host", "127.0.0.1")),
        port=int(be_cfg.get("port", 8000)),
        token_env=str(be_cfg.get("token_env", "EDGESENTINEL_BACKEND_TOKEN")),
        shm_dir=Path(be_cfg.get("shm_dir", "/dev/shm/edgesentinel")),
        status_stale_sec=float(be_cfg.get("status_stale_sec", 30.0)),
        max_page_size=int(be_cfg.get("max_page_size", 200)),
        sensor_rule_keys=extract_rule_keys(sen_cfg.get("rules") or []),
        uplink_max_backlog_age_hours=float(up_cfg.get("max_backlog_age_hours", 72.0)),
        events_mode=str(ev_cfg.get("mode", "track")),
        analytics_zones=zones,
        analytics_lines=lines,
    )
