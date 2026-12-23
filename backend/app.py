"""FastAPI application factory for the EdgeSentinel read-only backend."""

import asyncio
import hmac
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Literal, Mapping, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from pathlib import Path
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.db import DatabaseUnavailable, connect_ro
from backend.queries import (
    InvalidCursorError,
    InvalidParameterError,
    daily_stats,
    event_type_counts,
    get_event,
    list_events,
    list_sensor_readings,
    get_sensor_alert_states,
    line_counts,
    line_counts_by_bucket,
    list_sensors_latest,
    resolve_snapshot,
    sensor_summary,
    zone_stats,
)
from backend.settings import BackendSettings
from backend.timeutil import (
    KST,
    InvalidRangeError,
    now_kst_iso,
    parse_iso_dt,
    parse_kst_date_range,
    parse_range,
)
from system_monitor.system_status import (
    ServiceChecker,
    build_system_status,
    read_json_file,
    read_shm_sources,
)

logger = logging.getLogger("edgesentinel.backend")
STATIC_DIR = Path(__file__).resolve().parent / "static"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_TOKEN_LEN = 16
VIEWER_MARK_NAME = "preview.viewer"  # same name as ai_engine/live_preview.py
PREVIEW_WAIT_SEC = 1.0
PREVIEW_POLL_SEC = 0.015
VIEWER_MARK_INTERVAL_SEC = 1.0


def is_local_host(host: str) -> bool:
    return host.strip().lower() in LOCAL_HOSTS


def resolve_auth_token(
    settings: BackendSettings,
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Return required Bearer token for non-local hosts, or None for localhost."""
    if is_local_host(settings.host):
        return None
    env = os.environ if environ is None else environ
    token = (env.get(settings.token_env) or "").strip()
    if len(token) < MIN_TOKEN_LEN:
        raise ValueError(
            f"Non-local host '{settings.host}' requires {settings.token_env} "
            f"with at least {MIN_TOKEN_LEN} characters"
        )
    return token


def create_app(
    settings: BackendSettings,
    service_checker: Optional[ServiceChecker] = None,
    clock: Callable[[], datetime] = lambda: datetime.now(KST),
    auth_token: Optional[str] = None,
) -> FastAPI:
    app = FastAPI(title="EdgeSentinel Read-Only API", docs_url=None, redoc_url=None)
    checker = service_checker if service_checker is not None else ServiceChecker(interval_sec=30.0)
    effective_token = auth_token

    @app.middleware("http")
    async def _bearer_auth_middleware(request: Request, call_next):
        if effective_token is not None and request.url.path.startswith("/api/"):
            auth_header = request.headers.get("authorization") or ""
            scheme, _, supplied = auth_header.partition(" ")
            matched = False
            if scheme.lower() == "bearer":
                try:
                    matched = hmac.compare_digest(
                        supplied.encode("utf-8", "surrogateescape"),
                        effective_token.encode("utf-8"),
                    )
                except (TypeError, UnicodeError):
                    matched = False
            if not matched:
                return JSONResponse(
                    status_code=401,
                    content={"error": "unauthorized"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
        return await call_next(request)

    @app.exception_handler(DatabaseUnavailable)
    async def _db_unavailable_handler(request: Request, exc: DatabaseUnavailable) -> JSONResponse:
        logger.warning("Database unavailable on %s: %s", request.url.path, exc)
        return JSONResponse(status_code=503, content={"error": "database_unavailable"})

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(status_code=500, content={"error": "internal"})

    @app.get("/api/health")
    def api_health() -> Dict[str, Any]:
        db_state = "ok"
        try:
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                conn.execute("SELECT 1").fetchone()
        except (DatabaseUnavailable, sqlite3.Error):
            db_state = "unavailable"
        return {
            "status": "ok",
            "db": db_state,
            "time": now_kst_iso(clock()),
        }

    @app.get("/api/status")
    def api_status() -> Dict[str, Any]:
        now_dt = clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        now_utc = now_dt.astimezone(timezone.utc)

        sys_path = settings.shm_dir / "system_status.json"
        cached = read_json_file(sys_path)
        if cached is not None:
            ts_dt = parse_iso_dt(cached.get("timestamp"))
            if ts_dt is not None:
                age = (now_utc - ts_dt.astimezone(timezone.utc)).total_seconds()
                if age <= settings.status_stale_sec:
                    out = dict(cached)
                    out["served_from"] = "system_status"
                    return out

        sources = read_shm_sources(settings.shm_dir)
        built = build_system_status(
            sources=sources,
            services=checker.check(),
            now_dt=now_dt,
            device_id=settings.device_id,
            stale_sec=settings.status_stale_sec,
            sensors_stale_sec=settings.sensors_stale_sec,
        )
        warnings = list(built.get("warnings") or [])
        if "monitor_not_writing" not in warnings:
            warnings.append("monitor_not_writing")
        built["warnings"] = warnings
        built["served_from"] = "sources"
        return built

    @app.get("/api/events")
    def api_list_events(
        limit: int = Query(50, ge=1, le=settings.max_page_size),
        event_type: Optional[str] = Query(None, max_length=64),
        class_name: Optional[str] = Query(None, max_length=64),
        source: Optional[Literal["camera", "sensor"]] = Query(None),
        zone_id: Optional[str] = Query(None, max_length=32),
        line_id: Optional[str] = Query(None, max_length=32),
        track_id: Optional[int] = Query(None, ge=1),
        before: Optional[str] = Query(None),
        from_: Optional[str] = Query(None, alias="from"),
        to: Optional[str] = Query(None),
    ) -> Dict[str, Any]:
        from_ts = None
        to_ts = None
        if from_ is not None or to is not None:
            try:
                from_ts, to_ts = parse_range(
                    from_,
                    to,
                    default_span=timedelta(days=1),
                    max_span=timedelta(days=31),
                    now_dt=clock(),
                )
            except InvalidRangeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                items, next_before = list_events(
                    conn,
                    limit=limit,
                    event_type=event_type,
                    class_name=class_name,
                    source=source,
                    before=before,
                    from_ts=from_ts,
                    to_ts=to_ts,
                    zone_id=zone_id,
                    line_id=line_id,
                    track_id=track_id,
                )
        except InvalidCursorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"items": items, "next_before": next_before}

    @app.get("/api/events/types")
    def api_event_types(
        from_: Optional[str] = Query(None, alias="from"),
        to: Optional[str] = Query(None),
    ) -> Dict[str, Any]:
        try:
            from_ts, to_ts = parse_range(
                from_,
                to,
                default_span=timedelta(hours=24),
                max_span=timedelta(days=31),
                now_dt=clock(),
            )
        except InvalidRangeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
            items = event_type_counts(conn, from_ts, to_ts)
        return {"from": from_ts, "to": to_ts, "items": items}

    @app.get("/api/events/{event_id}")
    def api_get_event(event_id: str) -> Dict[str, Any]:
        with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
            ev = get_event(conn, event_id)
        if ev is None:
            raise HTTPException(status_code=404, detail="event_not_found")
        snap = resolve_snapshot(settings.root, settings.snapshot_dir, ev.get("snapshot_path"))
        ev["snapshot_available"] = snap is not None
        return ev

    @app.get("/api/events/{event_id}/snapshot")
    def api_get_snapshot(event_id: str) -> FileResponse:
        with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
            ev = get_event(conn, event_id)
        if ev is None:
            raise HTTPException(status_code=404, detail="event_not_found")
        snap = resolve_snapshot(settings.root, settings.snapshot_dir, ev.get("snapshot_path"))
        if snap is None:
            raise HTTPException(status_code=404, detail="snapshot_not_found")
        return FileResponse(path=str(snap), media_type="image/jpeg")

    @app.get("/api/sensors")
    def api_list_sensors() -> Dict[str, Any]:
        with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
            latest = list_sensors_latest(conn)
            alert_states = get_sensor_alert_states(conn, settings.sensor_rule_keys)

        now_dt = clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        now_utc = now_dt.astimezone(timezone.utc)

        shm_sensors: Optional[Dict[str, Any]] = None
        shm_data = read_json_file(settings.shm_dir / "sensors.json")
        if shm_data is not None:
            ts_dt = parse_iso_dt(shm_data.get("timestamp"))
            if ts_dt is not None:
                age = (now_utc - ts_dt.astimezone(timezone.utc)).total_seconds()
                if age <= settings.sensors_stale_sec and isinstance(shm_data.get("sensors"), dict):
                    shm_sensors = shm_data["sensors"]

        items = []
        for row in latest:
            sid = row["sensor_id"]
            info = shm_sensors.get(sid) if shm_sensors is not None else None
            if isinstance(info, dict):
                stale = info.get("stale", False)
                row["stale"] = None if stale is None else bool(stale)  # None: not expected to report
                row["last_seen"] = info.get("last_seen")
            else:
                row["stale"] = None
                row["last_seen"] = None
            row["alert_state"] = alert_states.get(sid)
            items.append(row)
        return {"items": items}

    @app.get("/api/sensors/{sensor_id}/readings")
    def api_sensor_readings(
        sensor_id: str,
        from_: Optional[str] = Query(None, alias="from"),
        to: Optional[str] = Query(None),
        limit: int = Query(1000, ge=1, le=5000),
    ) -> Dict[str, Any]:
        try:
            from_ts, to_ts = parse_range(
                from_,
                to,
                default_span=timedelta(hours=1),
                max_span=timedelta(days=7),
                now_dt=clock(),
            )
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                items, truncated = list_sensor_readings(conn, sensor_id, from_ts, to_ts, limit=limit)
        except (InvalidRangeError, InvalidParameterError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "sensor_id": sensor_id,
            "from": from_ts,
            "to": to_ts,
            "truncated": truncated,
            "items": items,
        }

    @app.get("/api/sensors/{sensor_id}/summary")
    def api_sensor_summary(
        sensor_id: str,
        from_: Optional[str] = Query(None, alias="from"),
        to: Optional[str] = Query(None),
        bucket: str = Query("1m"),
    ) -> Dict[str, Any]:
        try:
            from_ts, to_ts = parse_range(
                from_,
                to,
                default_span=timedelta(hours=1),
                max_span=timedelta(days=7),
                now_dt=clock(),
            )
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                buckets = sensor_summary(conn, sensor_id, from_ts, to_ts, bucket=bucket)
        except (InvalidRangeError, InvalidParameterError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "sensor_id": sensor_id,
            "from": from_ts,
            "to": to_ts,
            "bucket": bucket,
            "items": buckets,
        }

    @app.get("/api/stats")
    def api_stats(date: Optional[str] = Query(None)) -> Dict[str, Any]:
        now_dt = clock()
        try:
            date_label, from_ts, to_ts = parse_kst_date_range(date, now_dt=now_dt)
        except InvalidRangeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        min_cap = None
        if settings.uplink_max_backlog_age_hours > 0:
            ref = now_dt if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
            min_cap = (ref.astimezone(KST) - timedelta(hours=settings.uplink_max_backlog_age_hours)).isoformat(
                timespec="milliseconds"
            )
        with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
            stats = daily_stats(conn, from_ts, to_ts, uplink_min_captured_at=min_cap)
        return {"date": date_label, "from": from_ts, "to": to_ts, **stats}


    @app.get("/api/analytics/live")
    def api_analytics_live() -> Dict[str, Any]:
        data = read_json_file(settings.shm_dir / "analytics.json")
        if not isinstance(data, dict):
            return {"available": False}
        now_dt = clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        now_utc = now_dt.astimezone(timezone.utc)
        ts_dt = parse_iso_dt(data.get("updated_at"))
        if ts_dt is not None:
            age_sec: Optional[float] = round(max(0.0, (now_utc - ts_dt.astimezone(timezone.utc)).total_seconds()), 1)
            stale = age_sec > settings.status_stale_sec
        else:
            age_sec = None
            stale = True
        out = dict(data)
        out["available"] = True
        out["stale"] = stale
        out["age_sec"] = age_sec
        return out

    @app.get("/api/analytics/config")
    def api_analytics_config() -> Dict[str, Any]:
        return {
            "mode": settings.events_mode,
            "zones": settings.analytics_zones,
            "lines": settings.analytics_lines,
        }

    @app.get("/api/analytics/lines")
    def api_analytics_lines(
        from_: Optional[str] = Query(None, alias="from"),
        to: Optional[str] = Query(None),
        bucket: str = Query("hour"),
        line_id: Optional[str] = Query(None, max_length=32),
    ) -> Dict[str, Any]:
        if bucket not in ("hour", "day"):
            raise HTTPException(status_code=400, detail=f"Invalid bucket: {bucket!r} (allowed: 'hour', 'day')")
        max_span = timedelta(days=7) if bucket == "hour" else timedelta(days=31)
        try:
            from_ts, to_ts = parse_range(
                from_,
                to,
                default_span=timedelta(hours=24),
                max_span=max_span,
                now_dt=clock(),
            )
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                raw_totals = line_counts(conn, from_ts, to_ts, line_id=line_id)
                raw_series = line_counts_by_bucket(conn, from_ts, to_ts, bucket=bucket, line_id=line_id)
        except (InvalidRangeError, InvalidParameterError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        known_ids = {str(x.get("id")) for x in settings.analytics_lines if isinstance(x, dict) and x.get("id")}
        totals = [
            {**item, "known": (item.get("line_id") in known_ids)}
            for item in raw_totals
        ]
        grouped: Dict[Any, Dict[str, Any]] = {}
        for row in raw_series:
            key = (row["bucket"], row["line_id"])
            entry = grouped.get(key)
            if entry is None:
                entry = {
                    "bucket": row["bucket"],
                    "line_id": row["line_id"],
                    "in": 0,
                    "out": 0,
                    "known": (row["line_id"] in known_ids),
                }
                grouped[key] = entry
            if row.get("direction") == "in":
                entry["in"] += int(row["count"])
            elif row.get("direction") == "out":
                entry["out"] += int(row["count"])
        series = [grouped[k] for k in sorted(grouped.keys())]
        return {
            "from": from_ts,
            "to": to_ts,
            "bucket": bucket,
            "totals": totals,
            "series": series,
        }

    @app.get("/api/analytics/zones")
    def api_analytics_zones(
        from_: Optional[str] = Query(None, alias="from"),
        to: Optional[str] = Query(None),
        zone_id: Optional[str] = Query(None, max_length=32),
    ) -> Dict[str, Any]:
        try:
            from_ts, to_ts = parse_range(
                from_,
                to,
                default_span=timedelta(hours=24),
                max_span=timedelta(days=31),
                now_dt=clock(),
            )
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                raw_items = zone_stats(conn, from_ts, to_ts, zone_id=zone_id)
        except (InvalidRangeError, InvalidParameterError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        known_ids = {str(x.get("id")) for x in settings.analytics_zones if isinstance(x, dict) and x.get("id")}
        items = [
            {**item, "known": (item.get("zone_id") in known_ids)}
            for item in raw_items
        ]
        return {"from": from_ts, "to": to_ts, "items": items}

    last_viewer_mark = float("-inf")

    def _mark_viewer() -> None:
        """Tell the AI engine that somebody is watching (the only file the backend writes)."""
        nonlocal last_viewer_mark
        now = time.monotonic()
        if now - last_viewer_mark < VIEWER_MARK_INTERVAL_SEC:
            return
        last_viewer_mark = now
        try:
            (settings.shm_dir / VIEWER_MARK_NAME).touch()
        except OSError as exc:
            logger.warning("Failed to mark preview viewer: %s", exc)

    @app.get("/api/analytics/preview")
    async def api_analytics_preview(after: Optional[str] = Query(None, max_length=32)) -> Response:
        # Without `after`: the current image. With it: a live client that already has image `after`,
        # so ask the AI engine for live frames and hold the request until a newer one appears.
        preview_path = settings.shm_dir / "preview.jpg"
        deadline = time.monotonic() + PREVIEW_WAIT_SEC
        if after is not None:
            _mark_viewer()
        while True:
            try:
                # fstat of the opened file: the AI engine replaces the path between frames.
                with preview_path.open("rb") as f:
                    st = os.fstat(f.fileno())
                    preview_id = str(st.st_mtime_ns)
                    is_new = preview_id != after
                    data = f.read() if is_new else b""
            except PermissionError:
                # On Windows the file cannot be opened for the instant in which it is being replaced.
                if time.monotonic() >= deadline:
                    raise HTTPException(status_code=404, detail="Preview image not available")
                await asyncio.sleep(PREVIEW_POLL_SEC)
                continue
            except OSError:
                raise HTTPException(status_code=404, detail="Preview image not available")
            if is_new or time.monotonic() >= deadline:
                break
            await asyncio.sleep(PREVIEW_POLL_SEC)
        headers = {
            "Cache-Control": "no-store",
            "X-Preview-Age-Sec": str(round(max(0.0, time.time() - st.st_mtime), 1)),
            "X-Preview-Id": preview_id,
        }
        if not is_new:
            return Response(status_code=204, headers=headers)
        return Response(content=data, media_type="image/jpeg", headers=headers)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index_page() -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="dashboard_not_found")
        return FileResponse(path=str(index_file), media_type="text/html")

    return app
