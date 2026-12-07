import json
import asyncio
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator
from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)
from src.core.metrics import metrics_registry
from src.core.logging import get_job_id, get_request_id, get_user_id
from src.core.tracing import set_llm_span_attributes, trace_span
from src.rag.retrieval.agentic.exceptions import LLMRateLimitError, LLMClientError, LLMParseError

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_TIMEOUT = 60.0


@dataclass
class TokenUsageTracker:
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0

    def add(self, prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0) -> None:
        resolved_total = total_tokens or (prompt_tokens + completion_tokens)
        if resolved_total > 0:
            self.total_tokens += resolved_total
            self.prompt_tokens += prompt_tokens
            self.completion_tokens += completion_tokens
            self.calls += 1


_active_tracker: ContextVar[TokenUsageTracker | None] = ContextVar(
    "_active_tracker", default=None
)


@contextmanager
def track_token_usage() -> Iterator[TokenUsageTracker]:
    tracker = TokenUsageTracker()
    token = _active_tracker.set(tracker)
    try:
        yield tracker
    finally:
        _active_tracker.reset(token)


def _extract_int(obj, attr: str) -> int:
    val = getattr(obj, attr, None)
    return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else 0


class LLMClient:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = GROQ_BASE_URL,
        max_retries: int = 3,
        retry_delay: float = 2.0,
        max_tokens: int = 4000,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
        )
        self.base_url = base_url
        self.model = model
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.last_tokens_used: int = 0

    async def complete(
        self,
        prompt: str,
        system: str | None = None,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        last_error = None

        for attempt in range(self.max_retries):
            call_start = time.perf_counter()
            try:
                create_kwargs = {
                    "model": self.model,
                    "messages": messages,
                    "max_tokens": self.max_tokens,
                }
                if self.timeout != DEFAULT_TIMEOUT:
                    create_kwargs["timeout"] = self.timeout
                with trace_span(
                    "llm.chat.completion",
                    {
                        "gen_ai.system": "openai_compatible",
                        "gen_ai.request.model": self.model,
                        "llm.operation": "complete",
                        "request_id": get_request_id(),
                        "job_id": get_job_id(),
                        "user_id": get_user_id(),
                    },
                ) as span:
                    provider = "groq" if "groq" in self.base_url.lower() else "openai_compatible"
                    set_llm_span_attributes(
                        span,
                        messages=messages,
                        model=self.model,
                        provider=provider,
                        system_prompt=system,
                    )
                    response = await self._client.chat.completions.create(**create_kwargs)
                    choice = response.choices[0]
                    set_llm_span_attributes(
                        span,
                        messages=messages,
                        model=self.model,
                        output=choice.message.content or "",
                        usage=getattr(response, "usage", None),
                        provider=provider,
                        system_prompt=system,
                    )
                call_duration = time.perf_counter() - call_start
                usage = getattr(response, "usage", None)
                prompt_toks = _extract_int(usage, "prompt_tokens")
                completion_toks = _extract_int(usage, "completion_tokens")
                total_toks = _extract_int(usage, "total_tokens") or (prompt_toks + completion_toks)
                self.last_tokens_used = total_toks
                metrics_registry.observe_llm_call(
                    model=self.model,
                    status="success",
                    duration_seconds=call_duration,
                    prompt_tokens=prompt_toks,
                    completion_tokens=completion_toks,
                    total_tokens=total_toks,
                )
                tracker = _active_tracker.get()
                if tracker is not None and total_toks > 0:
                    tracker.add(
                        prompt_tokens=prompt_toks,
                        completion_tokens=completion_toks,
                        total_tokens=total_toks,
                    )

                if choice.finish_reason == "length":
                    # gpt-oss is a reasoning model: reasoning tokens count
                    # against max_tokens, so the JSON can get cut off.
                    logger.warning("LLM response truncated (finish_reason=length)")
                return choice.message.content or ""

            except RateLimitError as e:
                last_error = e
                metrics_registry.observe_llm_call(
                    model=self.model,
                    status="rate_limit",
                    duration_seconds=time.perf_counter() - call_start,
                )
                logger.warning(
                    f"Rate limit hit (attempt {attempt + 1}/{self.max_retries})"
                )
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(self.retry_delay * (2 ** attempt))
                else:
                    raise LLMRateLimitError(
                        "The request limit for the LLM API has been reached"
                    ) from e

            except (APITimeoutError, APIConnectionError, InternalServerError) as e:
                last_error = e
                metrics_registry.observe_llm_call(
                    model=self.model,
                    status="transient_error",
                    duration_seconds=time.perf_counter() - call_start,
                )
                logger.warning(
                    f"Transient LLM error ({type(e).__name__}) (attempt {attempt + 1}/{self.max_retries})"
                )
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(self.retry_delay * (2 ** attempt))
                else:
                    raise LLMClientError(f"LLM API error after {self.max_retries} attempts: {e}") from e

            except APIError as e:
                metrics_registry.observe_llm_call(
                    model=self.model,
                    status="api_error",
                    duration_seconds=time.perf_counter() - call_start,
                )
                raise LLMClientError(f"LLM API error: {e}") from e

        raise LLMClientError("All attempts have been exhausted") from last_error

    async def complete_json(
        self,
        prompt: str,
        system: str | None = None,
    ) -> dict:
        raw = await self.complete(prompt=prompt, system=system)

        try:
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("```")[1]
                if cleaned.startswith("json"):
                    cleaned = cleaned[4:]
            return json.loads(cleaned.strip())

        except (json.JSONDecodeError, IndexError) as e:
            metrics_registry.observe_llm_parse_failure(operation="complete_json", model=self.model)
            logger.error(f"Unable to parse the JSON: {raw[:200]}")
            raise LLMParseError(
                f"Invalid JSON in the LLM response"
            ) from e

    async def aclose(self) -> None:
        close_fn = getattr(self._client, "aclose", None) or getattr(self._client, "close", None)
        if close_fn is not None:
            res = close_fn()
            if asyncio.iscoroutine(res):
                await res
