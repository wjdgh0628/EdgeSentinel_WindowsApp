"""Unified EdgeSentinel system status builder (stdlib-only for backend reuse)."""

import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

KST = timezone(timedelta(hours=9))

VALID_STATUSES = frozenset({
    "ok",
    "degraded",
    "stalled",
    "starting",
    "unknown",
    "connected",
    "disconnected",
    "disabled",
    "stale",
    "none",
    "error",
    "missing",
})

SOURCES: Dict[str, str] = {
    "health": "health.json",
    "gateway_status": "gateway_status.json",
    "uplink": "uplink.json",
    "sensors": "sensors.json",
    "analytics": "analytics.json",
}

OPTIONAL_UNITS = frozenset()


def read_json_file(path: Path) -> Optional[Dict[str, Any]]:
    for attempt in range(3):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except PermissionError:
            # On Windows a file cannot be opened for the instant in which it is being replaced.
            if attempt < 2:
                time.sleep(0.005)
        except (OSError, ValueError, TypeError):
            return None
    return None


def read_shm_sources(shm_dir: Path) -> Dict[str, Optional[Dict[str, Any]]]:
    base = Path(shm_dir)
    return {name: read_json_file(base / fname) for name, fname in SOURCES.items()}


def _parse_iso_dt(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt
    except ValueError:
        return None


def _source_meta(
    data: Optional[Dict[str, Any]],
    now_dt: datetime,
    stale_limit: float,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Return (meta_dict, reason_if_unusable)."""
    if data is None:
        return {"age_sec": None, "stale": False, "missing": True}, "source_missing"
    ts_dt = _parse_iso_dt(data.get("timestamp") or data.get("updated_at"))
    if ts_dt is None:
        return {"age_sec": None, "stale": True, "missing": False}, "source_stale"
    ref_utc = (now_dt if now_dt.tzinfo else now_dt.replace(tzinfo=KST)).astimezone(timezone.utc)
    age = round(max(0.0, (ref_utc - ts_dt.astimezone(timezone.utc)).total_seconds()), 1)
    is_stale = age > float(stale_limit)
    meta = {"age_sec": age, "stale": is_stale, "missing": False}
    return meta, ("source_stale" if is_stale else None)


def _unknown(reason: str) -> Dict[str, Any]:
    return {"status": "unknown", "reason": reason}


def _norm_status(val: Any, default: str = "unknown") -> str:
    s = str(val) if val is not None else default
    return s if s in VALID_STATUSES else default


def _with_norm_status(base: Dict[str, Any], raw_val: Any, default: str = "unknown") -> Dict[str, Any]:
    out = dict(base)
    if raw_val is None:
        out["status"] = default
        return out
    s = str(raw_val)
    if s in VALID_STATUSES:
        out["status"] = s
    else:
        out["status"] = "unknown"
        out["raw_status"] = s
    return out


def build_system_status(
    sources: Dict[str, Optional[Dict[str, Any]]],
    services: Optional[Dict[str, str]],
    now_dt: datetime,
    device_id: str,
    stale_sec: float = 30.0,
    sensors_stale_sec: float = 90.0,
    db_warn_mb: float = 1024.0,
) -> Dict[str, Any]:
    ref_kst = (now_dt if now_dt.tzinfo else now_dt.replace(tzinfo=KST)).astimezone(KST)
    warnings: List[str] = []
    sources_meta: Dict[str, Dict[str, Any]] = {}
    reasons: Dict[str, Optional[str]] = {}

    for name in SOURCES:
        limit = sensors_stale_sec if name == "sensors" else stale_sec
        meta, reason = _source_meta(sources.get(name), ref_kst, limit)
        sources_meta[name] = meta
        reasons[name] = reason
        if meta["stale"]:
            warnings.append(f"source_stale:{name}")

    health = sources.get("health") if reasons["health"] is None else None
    gw = sources.get("gateway_status") if reasons["gateway_status"] is None else None
    uplink = sources.get("uplink") if reasons["uplink"] is None else None
    sensors_src = sources.get("sensors") if reasons["sensors"] is None else None

    # Overall follows health.status directly; unknown if health is missing/stale.
    if health is None:
        overall = "unknown"
        h_reason = reasons["health"] or "source_missing"
        ai_comp = _unknown(h_reason)
        npu_comp = _unknown(h_reason)
        cam_comp = _unknown(h_reason)
        mqtt_comp = _unknown(h_reason)
        storage_comp = _unknown(h_reason)
    else:
        overall = _norm_status(health.get("status"), "unknown")
        h_comps = health.get("components") if isinstance(health.get("components"), dict) else {}

        raw_an = sources.get("analytics")
        an_meta = sources_meta.get("analytics") or {"stale": False, "missing": True}
        if isinstance(raw_an, dict):
            tr_map = raw_an.get("tracks") if isinstance(raw_an.get("tracks"), dict) else {}
            z_map = raw_an.get("zones") if isinstance(raw_an.get("zones"), dict) else {}
            l_map = raw_an.get("lines") if isinstance(raw_an.get("lines"), dict) else {}
            an_summary = {
                "mode": raw_an.get("mode"),
                "fps": raw_an.get("fps"),
                "tracks_total": sum(v for v in tr_map.values() if isinstance(v, int)),
                "zones_occupied": {
                    zid: int(info.get("occupancy", 0))
                    for zid, info in z_map.items()
                    if isinstance(info, dict)
                },
                "lines": l_map,
                "stale": bool(an_meta.get("stale", False)),
            }
        else:
            an_summary = None
        ai_comp = _with_norm_status(
            {"instance_id": health.get("instance_id"), "analytics": an_summary},
            health.get("ai_engine"),
        )

        raw_npu = h_comps.get("npu") if isinstance(h_comps.get("npu"), dict) else {}
        npu_comp = _with_norm_status(raw_npu, raw_npu.get("status"))

        raw_cam = h_comps.get("camera") if isinstance(h_comps.get("camera"), dict) else {}
        cam_comp = _with_norm_status(raw_cam, raw_cam.get("status"))

        raw_mqtt = h_comps.get("mqtt") if isinstance(h_comps.get("mqtt"), dict) else {}
        broker_conn = gw.get("broker_connected") if gw is not None else raw_mqtt.get("connected")
        mqtt_comp = _with_norm_status(
            {"broker_connected": bool(broker_conn) if broker_conn is not None else None},
            raw_mqtt.get("status"),
        )

        raw_disk = h_comps.get("disk") if isinstance(h_comps.get("disk"), dict) else {}
        raw_storage = h_comps.get("storage") if isinstance(h_comps.get("storage"), dict) else {}
        cur_db_size_mb = raw_storage.get("db_size_mb")
        eff_db_warn_mb = raw_storage.get("db_warn_mb", db_warn_mb)
        storage_comp = _with_norm_status(
            {
                "disk_percent": raw_disk.get("percent"),
                "db_size_mb": cur_db_size_mb,
                "last_cleanup": raw_storage.get("last_cleanup"),
                "unpublished_count": gw.get("unpublished_count") if gw is not None else None,
                "spool_count": gw.get("spool_count") if gw is not None else None,
                "last_published_at": gw.get("last_published_at") if gw is not None else None,
            },
            raw_disk.get("status"),
        )
        if gw is not None and isinstance(gw.get("spool_count"), int) and gw["spool_count"] > 0:
            warnings.append("spool_pending")
        if (
            isinstance(cur_db_size_mb, (int, float))
            and isinstance(eff_db_warn_mb, (int, float))
            and cur_db_size_mb > eff_db_warn_mb
        ):
            warnings.append("db_size_high")

    # Uplink component
    if uplink is None:
        uplink_comp = _unknown(reasons["uplink"] or "source_missing")
    else:
        enabled = bool(uplink.get("uplink_enabled", False))
        connected = bool(uplink.get("uplink_connected", False)) if enabled else False
        backlog = uplink.get("uplink_backlog")
        if backlog is None and gw is not None:
            backlog = gw.get("uplink_backlog")
        expired = uplink.get("expired")
        if expired is None and gw is not None:
            expired = gw.get("expired")
        last_up = uplink.get("last_uplinked_at")
        if last_up is None and gw is not None:
            last_up = gw.get("last_uplinked_at")
        inflight = uplink.get("inflight", 0)

        if not enabled:
            up_status = "disabled"
        elif connected:
            up_status = "connected"
        else:
            up_status = "disconnected"
            warnings.append("uplink_disconnected")

        if enabled and isinstance(backlog, int) and backlog >= 100:
            warnings.append("uplink_backlog_high")
        if enabled and isinstance(expired, int) and expired > 0:
            warnings.append("uplink_backlog_expired")

        uplink_comp = {
            "status": up_status,
            "enabled": enabled,
            "connected": connected,
            "backlog": backlog,
            "expired": expired,
            "last_uplinked_at": last_up,
            "inflight": inflight,
        }

    # Sensors component (computed directly from sensors.json)
    if sensors_src is None:
        sensors_comp = _unknown(reasons["sensors"] or "source_missing")
    else:
        items = sensors_src.get("sensors") if isinstance(sensors_src.get("sensors"), dict) else {}
        stats = sensors_src.get("stats") if isinstance(sensors_src.get("stats"), dict) else {}
        raw_alerts = sensors_src.get("active_alerts")
        active_alerts = raw_alerts if isinstance(raw_alerts, list) else []
        stale_ids = sorted(
            sid for sid, info in items.items()
            if isinstance(info, dict) and bool(info.get("stale"))
        )
        if not items:
            s_status = "none"
        elif stale_ids:
            s_status = "stale"
            warnings.append("sensors_stale")
        else:
            s_status = "ok"

        if isinstance(stats.get("inbox_backlog"), int) and stats["inbox_backlog"] > 0:
            warnings.append("sensor_inbox_backlog")
        if isinstance(stats.get("db_failed"), int) and stats["db_failed"] > 0:
            warnings.append("sensor_db_failed")
        if isinstance(stats.get("queue_dropped"), int) and stats["queue_dropped"] > 0:
            warnings.append("sensor_queue_dropped")

        alert_sids = sorted({
            str(a["sensor_id"])
            for a in active_alerts
            if isinstance(a, dict) and a.get("sensor_id")
        })
        for sid in alert_sids:
            warnings.append(f"sensor_alert_active:{sid}")

        sensors_comp = {
            "status": s_status,
            "count": len(items),
            "stale": stale_ids,
            "active_alerts": len(active_alerts),
            "items": items,
            "stats": stats,
        }

    # Services component
    if services is None:
        services_comp: Dict[str, Any] = {"status": "unknown"}
    else:
        units_copy = dict(services)
        any_failed = any(v == "failed" for v in units_copy.values())
        svc_status = "degraded" if any_failed else "ok"
        for unit, state in units_copy.items():
            if unit in OPTIONAL_UNITS:
                continue
            if state != "active":
                warnings.append(f"service_inactive:{unit}")
        services_comp = {"status": svc_status, "units": units_copy}

    return {
        "schema_version": 1,
        "device_id": device_id,
        "timestamp": ref_kst.isoformat(timespec="seconds"),
        "overall": overall,
        "warnings": warnings,
        "components": {
            "ai_engine": ai_comp,
            "npu": npu_comp,
            "camera": cam_comp,
            "mqtt": mqtt_comp,
            "uplink": uplink_comp,
            "sensors": sensors_comp,
            "storage": storage_comp,
            "services": services_comp,
        },
        "sources": sources_meta,
    }


class ServiceChecker:
    """Checks systemd unit states in a single systemctl call with TTL caching."""

    UNITS = (
        "edgesentinel-ai",
        "edgesentinel-monitor",
        "edgesentinel-recovery",
        "edgesentinel-gateway",
        "edgesentinel-backend",
    )

    def __init__(
        self,
        interval_sec: float = 30.0,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_sec = float(interval_sec)
        self._runner = runner
        self._clock = clock
        self._last_ts: Optional[float] = None
        self._cached: Optional[Dict[str, str]] = None

    def check(self) -> Optional[Dict[str, str]]:
        now = self._clock()
        if self._last_ts is not None and (now - self._last_ts) < self.interval_sec:
            return dict(self._cached) if self._cached is not None else None

        cmd = ["systemctl", "is-active", *self.UNITS]
        try:
            proc = self._runner(cmd, capture_output=True, text=True, timeout=3, check=False)
            lines = (proc.stdout or "").splitlines()
            if not lines:
                self._last_ts = now
                self._cached = None
                return None
            result: Dict[str, str] = {}
            for idx, unit in enumerate(self.UNITS):
                state = lines[idx].strip() if idx < len(lines) and lines[idx].strip() else "unknown"
                result[unit] = state
            self._last_ts = now
            self._cached = result
            return dict(result)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            self._last_ts = now
            self._cached = None
            return None
