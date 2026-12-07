"""Optional OpenTelemetry tracing exported to the self-hosted Phoenix collector."""

from __future__ import annotations

import logging
import os
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry.context import Context
from opentelemetry.propagate import extract, inject
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

logger = logging.getLogger(__name__)
_provider: TracerProvider | None = None


def configure_tracing(service_name: str) -> None:
    """Set up one OTLP exporter per API/worker process when Phoenix is configured."""
    global _provider
    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip()
    if not endpoint or _provider is not None:
        return

    try:
        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        trace.set_tracer_provider(provider)
        _provider = provider
        logger.info("Phoenix tracing enabled: %s", endpoint)
    except Exception:
        # A Phoenix outage must not stop the API or worker.
        logger.exception("Unable to configure Phoenix tracing")


def inject_trace_context() -> dict[str, str]:
    """Serialize the active W3C trace context for an asynchronous queue payload."""
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def extract_trace_context(carrier: dict[str, str] | None) -> Context | None:
    """Restore a W3C context propagated through ARQ, if one was supplied."""
    return extract(carrier) if carrier else None


def set_llm_span_attributes(
    span: Any,
    *,
    messages: list[dict[str, Any]],
    model: str,
    output: str | None = None,
    usage: Any = None,
    provider: str = "openai_compatible",
    system_prompt: str | None = None,
) -> None:
    """Apply Phoenix-compatible OpenInference attributes to a chat-completion span."""
    span.set_attribute("openinference.span.kind", "LLM")
    span.set_attribute("llm.system", "openai")
    span.set_attribute("llm.provider", provider)
    span.set_attribute("llm.model_name", model)
    span.set_attribute("llm.request.model_name", model)
    serialized_messages = json.dumps(messages, ensure_ascii=False)
    span.set_attribute("input.value", serialized_messages)
    span.set_attribute("input.mime_type", "application/json")
    span.set_attribute("llm.input_messages", serialized_messages)
    for index, message in enumerate(messages):
        prefix = f"llm.input_messages.{index}.message"
        span.set_attribute(f"{prefix}.role", str(message.get("role", "")))
        content = message.get("content")
        if content is not None:
            span.set_attribute(f"{prefix}.content", str(content))
    if output is not None:
        span.set_attribute("output.value", output)
        span.set_attribute("output.mime_type", "text/plain")
        span.set_attribute(
            "llm.output_messages.0.message.role", "assistant"
        )
        span.set_attribute("llm.output_messages.0.message.content", output)
    if usage is not None:
        for attr, key in (
            ("prompt_tokens", "llm.token_count.prompt"),
            ("completion_tokens", "llm.token_count.completion"),
            ("total_tokens", "llm.token_count.total"),
        ):
            value = getattr(usage, attr, None)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                span.set_attribute(key, value)
    if system_prompt:
        # Prompt modules register specs at import time. Matching by exact system
        # text keeps prompt metadata tied to the actual request sent to the model.
        from src.core.prompts import list_prompt_specs

        prompt = next(
            (spec for spec in list_prompt_specs().values() if spec.text == system_prompt),
            None,
        )
        if prompt:
            span.set_attribute("prompt.id", prompt.name)
            span.set_attribute("llm.prompt_template.version", prompt.version)
            span.set_attribute("prompt.sha256", prompt.sha256)
            span.set_attribute("llm.operation", prompt.name)


def set_retrieval_span_attributes(span: Any, *, query: str, documents: list[Any]) -> None:
    """Attach bounded retrieval previews using OpenInference retriever attributes."""
    span.set_attribute("openinference.span.kind", "RETRIEVER")
    span.set_attribute("input.value", query)
    span.set_attribute("input.mime_type", "text/plain")
    span.set_attribute("retrieval.document_count", len(documents))
    for index, document in enumerate(documents[:20]):
        payload = getattr(document, "payload", None)
        payload = payload if isinstance(payload, dict) else {}
        document_id = getattr(document, "chunk_id", None) or getattr(document, "id", None)
        content = getattr(document, "text", None) or payload.get("text")
        score = getattr(document, "score", None)
        prefix = f"retrieval.documents.{index}.document"
        if document_id is not None:
            span.set_attribute(f"{prefix}.id", str(document_id))
        if isinstance(content, str):
            span.set_attribute(f"{prefix}.content", content[:4000])
        if isinstance(score, (int, float)):
            span.set_attribute(f"{prefix}.score", float(score))


@contextmanager
def trace_span(
    name: str,
    attributes: dict[str, Any] | None = None,
    *,
    parent_context: Context | None = None,
) -> Iterator[Any]:
    """Create a span; the OpenTelemetry API remains a no-op before initialization."""
    with trace.get_tracer("platform.llmops").start_as_current_span(
        name, context=parent_context
    ) as span:
        for key, value in (attributes or {}).items():
            if value is not None:
                span.set_attribute(
                    key,
                    value if isinstance(value, (bool, int, float, str)) else str(value),
                )
        yield span
