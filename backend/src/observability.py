import logging
import time
import uuid

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.base import BaseHTTPMiddleware

from src.core.logging import (
    ContextLogFilter as RequestIdFilter,
    get_request_id,
    request_id_ctx,
)
from src.core.metrics import metrics_registry
from src.core.tracing import trace_span
from src.db.db_connection import engine, get_db
from src.dependencies import get_qdrant_client

logger = logging.getLogger(__name__)


def _collect_db_pool_stats() -> dict[str, int]:
    sync_pool = getattr(getattr(engine, "sync_engine", None), "pool", None)
    if sync_pool is None:
        return {}
    stats: dict[str, int] = {}
    for method_name, label in (
        ("size", "pool_size"),
        ("checkedin", "checked_in"),
        ("checkedout", "checked_out"),
        ("overflow", "overflow"),
    ):
        fn = getattr(sync_pool, method_name, None)
        if callable(fn):
            try:
                stats[label] = int(fn())
            except Exception:
                continue
    return stats


metrics_registry.set_db_pool_provider(_collect_db_pool_stats)


def _resolve_route_template(request: Request) -> str:
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        return route_path
    return request.url.path


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns or propagates X-Request-ID, logs request duration, and records Prometheus HTTP metrics."""

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming_id = request.headers.get("X-Request-ID") or request.headers.get("x-request-id")
        req_id = incoming_id.strip() if incoming_id and incoming_id.strip() else uuid.uuid4().hex
        token = request_id_ctx.set(req_id)
        request.state.request_id = req_id
        start = time.perf_counter()
        metrics_registry.track_http_in_progress(1)
        try:
            with trace_span(
                "http.request",
                {
                    "http.request.method": request.method,
                    "url.path": request.url.path,
                    "request_id": req_id,
                },
            ):
                response = await call_next(request)
        except Exception:
            duration_s = time.perf_counter() - start
            duration_ms = round(duration_s * 1000, 2)
            path_label = _resolve_route_template(request)
            if path_label != "/metrics":
                metrics_registry.observe_http_request(
                    method=request.method,
                    path=path_label,
                    status_code=500,
                    duration_seconds=duration_s,
                )
            logger.exception(
                "Unhandled error on %s %s [request_id=%s duration_ms=%s]",
                request.method,
                request.url.path,
                req_id,
                duration_ms,
                extra={"duration_ms": duration_ms, "http_method": request.method, "http_path": request.url.path},
            )
            raise
        finally:
            metrics_registry.track_http_in_progress(-1)
            request_id_ctx.reset(token)

        duration_s = time.perf_counter() - start
        duration_ms = round(duration_s * 1000, 2)
        path_label = _resolve_route_template(request)
        if path_label != "/metrics":
            metrics_registry.observe_http_request(
                method=request.method,
                path=path_label,
                status_code=response.status_code,
                duration_seconds=duration_s,
            )
        response.headers["X-Request-ID"] = req_id
        logger.info(
            "%s %s -> %d [request_id=%s duration_ms=%s]",
            request.method,
            request.url.path,
            response.status_code,
            req_id,
            duration_ms,
            extra={
                "duration_ms": duration_ms,
                "http_method": request.method,
                "http_path": request.url.path,
                "http_status": response.status_code,
            },
        )
        return response


health_router = APIRouter(tags=["observability"])


@health_router.get("/health")
async def liveness_check():
    return {"status": "ok"}


@health_router.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics() -> PlainTextResponse:
    return PlainTextResponse(
        content=metrics_registry.render_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@health_router.get("/ready")
async def readiness_check(
    request: Request,
    session: AsyncSession = Depends(get_db),
    qdrant: AsyncQdrantClient = Depends(get_qdrant_client),
):
    checks: dict[str, str] = {}
    healthy = True

    # 1. PostgreSQL check
    try:
        await session.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:
        logger.warning("Readiness check failed for postgres: %s", exc)
        checks["postgres"] = "unavailable"
        healthy = False

    # 2. Redis / ARQ pool check
    arq_pool = getattr(request.app.state, "arq_pool", None)
    if arq_pool is None:
        checks["redis"] = "unavailable"
        healthy = False
    else:
        try:
            await arq_pool.ping()
            checks["redis"] = "ok"
        except Exception as exc:
            logger.warning("Readiness check failed for redis: %s", exc)
            checks["redis"] = "unavailable"
            healthy = False

    # 3. Qdrant check
    try:
        await qdrant.get_collections()
        checks["qdrant"] = "ok"
    except Exception as exc:
        logger.warning("Readiness check failed for qdrant: %s", exc)
        checks["qdrant"] = "unavailable"
        healthy = False

    status_code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if healthy else "degraded",
            "checks": checks,
        },
    )
