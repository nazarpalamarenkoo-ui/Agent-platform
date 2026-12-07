import json
import logging
import time

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)

from src.core.metrics import metrics_registry
from src.core.logging import get_job_id, get_request_id, get_user_id
from src.core.tracing import set_llm_span_attributes, trace_span
from src.knowledge.acquisition.judge.exceptions import (
    JudgeClientError,
    JudgeParseError,
)
from src.knowledge.acquisition.judge.models import JudgeResponse

logger = logging.getLogger(__name__)


def _extract_int(obj, attr: str) -> int:
    val = getattr(obj, attr, None)
    return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else 0


class JudgeLLMClient:

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "not-needed",
        timeout: float = 120.0,
        max_tokens: int = 1500,
        use_json_schema: bool = False,
    ):
        self.client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=0,
        )
        self.model = model
        self.base_url = base_url
        self.max_tokens = max_tokens
        self.use_json_schema = use_json_schema

    async def complete_json(
        self,
        system: str,
        user: str,
        temperature: float = 0.0,
    ) -> dict:
        kwargs = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": self.max_tokens,
        }

        if self.use_json_schema:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "judge_response",
                    "schema": JudgeResponse.model_json_schema(),
                },
            }

        call_start = time.perf_counter()
        try:
            with trace_span(
                "llm.chat.completion",
                {
                    "gen_ai.system": "openai_compatible",
                    "gen_ai.request.model": self.model,
                    "llm.operation": "knowledge_judge",
                    "request_id": get_request_id(),
                    "job_id": get_job_id(),
                    "user_id": get_user_id(),
                },
            ) as span:
                provider = "llama.cpp" if "llama" in self.base_url.lower() else "openai_compatible"
                set_llm_span_attributes(
                    span,
                    messages=kwargs["messages"],
                    model=self.model,
                    provider=provider,
                    system_prompt=system,
                )
                response = await self.client.chat.completions.create(**kwargs)
                set_llm_span_attributes(
                    span,
                    messages=kwargs["messages"],
                    model=self.model,
                    output=response.choices[0].message.content or "",
                    usage=getattr(response, "usage", None),
                    provider=provider,
                    system_prompt=system,
                )
        except APITimeoutError as e:
            metrics_registry.observe_llm_call(
                model=self.model,
                status="timeout",
                duration_seconds=time.perf_counter() - call_start,
            )
            raise JudgeClientError(f"Judge server unavailable or timed out: {e}") from e
        except APIConnectionError as e:
            metrics_registry.observe_llm_call(
                model=self.model,
                status="connection_error",
                duration_seconds=time.perf_counter() - call_start,
            )
            raise JudgeClientError(f"Judge server unavailable or timed out: {e}") from e
        except APIStatusError as e:
            metrics_registry.observe_llm_call(
                model=self.model,
                status="api_error",
                duration_seconds=time.perf_counter() - call_start,
            )
            raise JudgeClientError(f"Judge server returned an error: {e}") from e

        call_duration = time.perf_counter() - call_start
        usage = getattr(response, "usage", None)
        prompt_toks = _extract_int(usage, "prompt_tokens")
        completion_toks = _extract_int(usage, "completion_tokens")
        total_toks = _extract_int(usage, "total_tokens") or (prompt_toks + completion_toks)

        choice = response.choices[0]

        if choice.finish_reason == "length":
            metrics_registry.observe_llm_call(
                model=self.model,
                status="parse_error",
                duration_seconds=call_duration,
                prompt_tokens=prompt_toks,
                completion_tokens=completion_toks,
                total_tokens=total_toks,
            )
            metrics_registry.observe_llm_parse_failure(operation="knowledge_judge", model=self.model)
            raise JudgeParseError("Response was cut off by max_tokens, JSON is incomplete")

        raw = choice.message.content
        if not raw:
            metrics_registry.observe_llm_call(
                model=self.model,
                status="parse_error",
                duration_seconds=call_duration,
                prompt_tokens=prompt_toks,
                completion_tokens=completion_toks,
                total_tokens=total_toks,
            )
            metrics_registry.observe_llm_parse_failure(operation="knowledge_judge", model=self.model)
            raise JudgeParseError("Empty response from the model")

        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("```")[1]
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]

        try:
            parsed = json.loads(cleaned.strip())
        except json.JSONDecodeError as e:
            metrics_registry.observe_llm_call(
                model=self.model,
                status="parse_error",
                duration_seconds=call_duration,
                prompt_tokens=prompt_toks,
                completion_tokens=completion_toks,
                total_tokens=total_toks,
            )
            metrics_registry.observe_llm_parse_failure(operation="knowledge_judge", model=self.model)
            logger.error("Unable to parse JSON from the model: %s", raw[:200])
            raise JudgeParseError("Invalid JSON in the model response") from e

        metrics_registry.observe_llm_call(
            model=self.model,
            status="success",
            duration_seconds=call_duration,
            prompt_tokens=prompt_toks,
            completion_tokens=completion_toks,
            total_tokens=total_toks,
        )
        return parsed

    async def aclose(self) -> None:
        import inspect

        close_fn = getattr(self.client, "aclose", None) or getattr(self.client, "close", None)
        if close_fn is not None:
            res = close_fn()
            if inspect.isawaitable(res):
                await res
