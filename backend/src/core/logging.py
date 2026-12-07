from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
import sys
from typing import Any, Iterator

from opentelemetry import trace

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
job_id_ctx: ContextVar[int | str | None] = ContextVar("job_id", default=None)
user_id_ctx: ContextVar[int | str | None] = ContextVar("user_id", default=None)

_LOGGING_CONFIGURED = False

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
        "request_id",
        "job_id",
        "user_id",
        "service",
    }
)


def get_request_id() -> str:
    return request_id_ctx.get()


def get_job_id() -> int | str | None:
    return job_id_ctx.get()


def get_user_id() -> int | str | None:
    return user_id_ctx.get()


@contextmanager
def bind_log_context(
    *,
    request_id: str | None = None,
    job_id: int | str | None = None,
    user_id: int | str | None = None,
) -> Iterator[None]:
    """Temporarily binds request_id, job_id, and/or user_id into contextvars for the current async task."""
    tokens: list[tuple[ContextVar, Any]] = []
    if request_id is not None:
        tokens.append((request_id_ctx, request_id_ctx.set(request_id)))
    if job_id is not None:
        tokens.append((job_id_ctx, job_id_ctx.set(job_id)))
    if user_id is not None:
        tokens.append((user_id_ctx, user_id_ctx.set(user_id)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class ContextLogFilter(logging.Filter):
    """Injects service, request_id, job_id, and user_id into every LogRecord."""

    def __init__(self, service_name: str | None = None):
        super().__init__()
        self.service_name = service_name or os.getenv("SERVICE_NAME", "platform-api")

    def filter(self, record: logging.LogRecord) -> bool:
        record.service = getattr(record, "service", None) or self.service_name
        record.request_id = getattr(record, "request_id", None) or request_id_ctx.get()
        record.job_id = getattr(record, "job_id", None) or job_id_ctx.get()
        record.user_id = getattr(record, "user_id", None) or user_id_ctx.get()
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Formats LogRecords as single-line JSON objects for production log aggregation (Loki / Grafana / ELK)."""

    def __init__(self, service_name: str | None = None):
        super().__init__()
        self.service_name = service_name or os.getenv("SERVICE_NAME", "platform-api")

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": record.levelname,
            "service": getattr(record, "service", None) or self.service_name,
            "logger": record.name,
            "request_id": getattr(record, "request_id", None) or request_id_ctx.get(),
            "job_id": getattr(record, "job_id", None) or job_id_ctx.get(),
            "user_id": getattr(record, "user_id", None) or user_id_ctx.get(),
            "event": record.getMessage(),
        }

        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            payload["trace_id"] = f"{span_context.trace_id:032x}"
            payload["span_id"] = f"{span_context.span_id:016x}"

        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
                payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


class ConsoleContextFormatter(logging.Formatter):
    """Human-readable formatter for local development that includes service, request_id, and job_id."""

    def __init__(self, service_name: str | None = None):
        super().__init__()
        self.service_name = service_name or os.getenv("SERVICE_NAME", "platform-api")

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        service = getattr(record, "service", None) or self.service_name
        req_id = getattr(record, "request_id", None) or request_id_ctx.get()
        job_id = getattr(record, "job_id", None) or job_id_ctx.get()
        user_id = getattr(record, "user_id", None) or user_id_ctx.get()

        ctx_parts = [f"service={service}", f"req={req_id}"]
        if job_id is not None:
            ctx_parts.append(f"job={job_id}")
        if user_id is not None:
            ctx_parts.append(f"user={user_id}")
        ctx_str = " ".join(ctx_parts)

        base = f"{ts} | {record.levelname:<7} | [{ctx_str}] {record.name}: {record.getMessage()}"
        if record.exc_info:
            base = f"{base}\n{self.formatException(record.exc_info)}"
        return base


def configure_logging(
    *,
    service_name: str | None = None,
    log_format: str | None = None,
    level: str | int | None = None,
    force: bool = False,
) -> None:
    """Configure root logger with ContextLogFilter and JSON or console formatting."""
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED and not force:
        return

    resolved_service = service_name or os.getenv("SERVICE_NAME", "platform-api")
    resolved_format = (log_format or os.getenv("LOG_FORMAT", "json")).strip().lower()
    resolved_level = level or os.getenv("LOG_LEVEL", "INFO").upper()

    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(ContextLogFilter(service_name=resolved_service))
    if resolved_format == "console":
        handler.setFormatter(ConsoleContextFormatter(service_name=resolved_service))
    else:
        handler.setFormatter(StructuredJsonFormatter(service_name=resolved_service))

    root = logging.getLogger()
    root.setLevel(resolved_level)
    root.handlers = [handler]
    _LOGGING_CONFIGURED = True
