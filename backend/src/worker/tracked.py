import asyncio
import dataclasses
import json
import logging
import time
from typing import Any, Awaitable, Callable

from src.core.logging import bind_log_context
from src.core.metrics import metrics_registry
from src.core.tracing import extract_trace_context, trace_span
from src.repositories.background_job_repo import BackgroundJobRepository

logger = logging.getLogger(__name__)


def to_jsonable(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):  # pydantic v2
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        obj = dataclasses.asdict(obj)
    return json.loads(json.dumps(obj, default=str))


async def run_tracked_job(
    job_repo: BackgroundJobRepository,
    job_id: int,
    work: Callable[[], Awaitable[Any]],
    *,
    request_id: str | None = None,
    trace_context: dict[str, str] | None = None,
    user_id: int | None = None,
    job_name: str = "background_job",
) -> dict:
    with bind_log_context(request_id=request_id, job_id=job_id, user_id=user_id):
        start = time.perf_counter()
        logger.info("Background job %d (%s) started", job_id, job_name)
        await job_repo.mark_running(job_id)
        try:
            with trace_span(
                "worker.job",
                {"job_id": job_id, "job.name": job_name, "request_id": request_id},
                parent_context=extract_trace_context(trace_context),
            ):
                result = to_jsonable(await work())
        except asyncio.CancelledError:
            duration_s = time.perf_counter() - start
            metrics_registry.observe_arq_job(
                job_name=job_name, status="cancelled", duration_seconds=duration_s
            )
            await asyncio.shield(
                job_repo.mark_failed(job_id, "Cancelled (job timeout or worker shutdown)")
            )
            raise
        except Exception as exc:
            duration_s = time.perf_counter() - start
            duration_ms = round(duration_s * 1000, 2)
            metrics_registry.observe_arq_job(
                job_name=job_name, status="failed", duration_seconds=duration_s
            )
            logger.exception(
                "Background job %d (%s) failed [duration_ms=%s]",
                job_id,
                job_name,
                duration_ms,
                extra={"duration_ms": duration_ms, "job_name": job_name},
            )
            await job_repo.mark_failed(job_id, f"{type(exc).__name__}: {exc}")
            return {"job_id": job_id, "status": "failed"}

        duration_s = time.perf_counter() - start
        duration_ms = round(duration_s * 1000, 2)
        metrics_registry.observe_arq_job(
            job_name=job_name, status="done", duration_seconds=duration_s
        )
        await job_repo.mark_done(job_id, result)
        logger.info(
            "Background job %d (%s) finished [duration_ms=%s]",
            job_id,
            job_name,
            duration_ms,
            extra={"duration_ms": duration_ms, "job_name": job_name},
        )
        return {"job_id": job_id, "status": "done"}
