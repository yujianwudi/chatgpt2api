from __future__ import annotations

from contextlib import asynccontextmanager
from threading import Event

from anyio import CapacityLimiter, create_task_group
from anyio.to_thread import current_default_thread_limiter, run_sync
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from api import accounts, ai, image_tasks, prompts, system
from api.errors import install_exception_handlers
from api.support import resolve_web_asset, start_account_lifecycle_watcher
from services.account_service import account_service
from services.backup_service import backup_service
from services.config import config
from services.dashboard_metrics_service import dashboard_metrics_service
from services.genbox_push_service import (
    shutdown_genbox_push_service,
    start_genbox_push_service,
)
from services.image_task_service import image_task_service
from services.log_service import log_service
from services.realtime_monitor_service import realtime_monitor_service
from services.retention_cleanup_service import retention_cleanup_coordinator, start_retention_cleanup_scheduler
from services.runtime_configuration import DEFAULT_THREAD_TOKENS, env_int
from services.runtime_health import RuntimeHealth
from utils.log import logger


RETENTION_SHUTDOWN_TIMEOUT_SECS = 1.0
MAX_INLINE_ASSET_BYTES = 2 * 1024 * 1024


def _web_response(full_path: str, head: bool, ranged: bool) -> Response:
    asset = resolve_web_asset(full_path)
    if asset is None:
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        stat = asset.stat()
        response = FileResponse(asset, stat_result=stat)
        # Leave byte ranges and large downloads to Starlette. Ordinary console
        # files must not go back through the shared limiter for stat/open/read.
        if head or ranged or stat.st_size > MAX_INLINE_ASSET_BYTES:
            return response
        with asset.open("rb") as stream:
            body = stream.read(stat.st_size + 1)
        if len(body) != stat.st_size:
            raise HTTPException(status_code=503, detail="Web asset changed during read")
        return Response(body, headers=response.headers)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Not Found") from None


def _configure_threadpool() -> None:
    tokens = env_int("CHATGPT2API_THREAD_TOKENS", DEFAULT_THREAD_TOKENS)
    limiter = current_default_thread_limiter()
    previous = int(getattr(limiter, "total_tokens", 0) or 0)
    if previous != tokens:
        limiter.total_tokens = tokens
    realtime_monitor_service.set_threadpool(tokens=tokens, previous_tokens=previous)
    logger.info({
        "event": "runtime_threadpool_configured",
        "previous_tokens": previous,
        "tokens": tokens,
    })


def create_app() -> FastAPI:
    app_version = config.app_version
    health = RuntimeHealth(account_service.probe_state_lock)
    web_capacity = CapacityLimiter(4)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        _configure_threadpool()
        start_genbox_push_service()
        image_task_service.start()
        try:
            projection_reset = await run_in_threadpool(
                dashboard_metrics_service.reset_projection_schema_if_needed
            )
            if projection_reset.changed:
                logger.info({
                    "event": "dashboard_metrics_projection_schema_reset",
                    "state_recreated": projection_reset.state_recreated,
                    "hourly_recreated": projection_reset.hourly_recreated,
                    "model_hourly_recreated": projection_reset.model_hourly_recreated,
                })
        except Exception as exc:
            logger.error({"event": "dashboard_metrics_projection_schema_reset_failed", "error": str(exc)})
        try:
            cleanup_result = await run_in_threadpool(
                retention_cleanup_coordinator.run_startup_automatic,
                enforce_image_free_space=False,
            )
            cleanup_errors = cleanup_result.get("errors") or {}
            if cleanup_errors.get("logs"):
                logger.error({"event": "log_startup_cleanup_failed", "error": cleanup_errors["logs"]})
            if cleanup_errors.get("images"):
                logger.error({"event": "image_startup_cleanup_failed", "error": cleanup_errors["images"]})
        except Exception as exc:
            logger.error({"event": "retention_startup_cleanup_failed", "error": str(exc)})
        try:
            await run_in_threadpool(
                dashboard_metrics_service.sync_from_log_service,
                log_service,
            )
        except Exception as exc:
            logger.error({"event": "dashboard_metrics_startup_sync_failed", "error": str(exc)})
        account_service.cleanup_auto_remove_accounts()
        stop_event = Event()
        thread = start_account_lifecycle_watcher(stop_event)
        cleanup_thread = start_retention_cleanup_scheduler(stop_event)
        dashboard_metrics_thread = dashboard_metrics_service.start_refresh_scheduler(
            log_service,
            stop_event,
        )
        backup_service.start()
        try:
            async with create_task_group() as monitors:
                await monitors.start(health.watch)
                try:
                    yield
                finally:
                    monitors.cancel_scope.cancel()
        finally:
            stop_event.set()
            # Draining must not depend on getting a free request token.
            shutdown = CapacityLimiter(1)
            await run_sync(thread.join, 1, limiter=shutdown)
            await run_sync(dashboard_metrics_thread.join, 1, limiter=shutdown)
            await run_sync(cleanup_thread.join, RETENTION_SHUTDOWN_TIMEOUT_SECS, limiter=shutdown)
            await run_sync(image_task_service.shutdown_cancel_pending_and_wait, limiter=shutdown)
            await run_sync(shutdown_genbox_push_service, limiter=shutdown)
            try:
                await run_sync(
                    dashboard_metrics_service.sync_from_log_service,
                    log_service,
                    limiter=shutdown,
                )
            except Exception as exc:
                logger.error({"event": "dashboard_metrics_shutdown_sync_failed", "error": str(exc)})
            backup_service.stop()

    app = FastAPI(title="chatgpt2api", version=app_version, lifespan=lifespan)
    install_exception_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Export-Requested", "X-Exported", "X-Skipped"],
    )

    @app.get("/readyz", include_in_schema=False)
    async def readiness():
        return JSONResponse(
            {"status": "ready" if health.ready else "unavailable"},
            status_code=200 if health.ready else 503,
            headers={"Cache-Control": "no-store"},
        )

    async def require_worker_capacity(request: Request) -> None:
        if request.method == "POST" and health.stalled:
            raise HTTPException(
                status_code=503,
                detail={"error": {"code": "service_busy", "message": "Service temporarily unavailable"}},
                headers={"Retry-After": "5"},
            )

    admission = [Depends(require_worker_capacity)]
    app.include_router(ai.create_router(), dependencies=admission)
    app.include_router(accounts.create_router())
    app.include_router(image_tasks.create_router(), dependencies=admission)
    app.include_router(prompts.create_router())
    app.include_router(system.create_router(app_version))

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_web(full_path: str, request: Request):
        # A Range request may be answered with a complete 200 response. Do
        # that for small assets if the standard range reader would queue.
        ranged = "range" in request.headers and current_default_thread_limiter().available_tokens > 0
        return await run_sync(
            _web_response, full_path, request.method == "HEAD", ranged, limiter=web_capacity,
        )

    return app
