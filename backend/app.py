"""FastAPI application factory for the EdgeSentinel read-only backend."""

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from backend.db import DatabaseUnavailable, connect_ro
from backend.queries import InvalidCursorError, get_event, list_events, resolve_snapshot
from backend.settings import BackendSettings
from backend.timeutil import KST, now_kst_iso, parse_iso_dt
from system_monitor.system_status import (
    ServiceChecker,
    build_system_status,
    read_json_file,
    read_shm_sources,
)

logger = logging.getLogger("edgesentinel.backend")


def create_app(
    settings: BackendSettings,
    service_checker: Optional[ServiceChecker] = None,
    clock: Callable[[], datetime] = lambda: datetime.now(KST),
) -> FastAPI:
    app = FastAPI(title="EdgeSentinel Read-Only API", docs_url=None, redoc_url=None)
    checker = service_checker if service_checker is not None else ServiceChecker(interval_sec=30.0)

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
        before: Optional[str] = Query(None),
    ) -> Dict[str, Any]:
        try:
            with connect_ro(settings.db_path, timeout=settings.busy_timeout_sec) as conn:
                items, next_before = list_events(
                    conn,
                    limit=limit,
                    event_type=event_type,
                    class_name=class_name,
                    source=source,
                    before=before,
                )
        except InvalidCursorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"items": items, "next_before": next_before}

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

    return app
