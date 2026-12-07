import logging
from typing import List, LiteralString
from pydantic import ValidationError
from src.core.metrics import metrics_registry
from src.rag.retrieval.agentic.exceptions import LLMParseError
from src.rag.retrieval.agentic.llm_client import LLMClient
from src.rag.retrieval.agentic.models import RetrievalEvaluation, RetrievalEvidence
from src.rag.retrieval.agentic.prompts import (
    AGENTIC_EVALUATOR_PROMPT_SPEC,
    EVALUATOR_SYSTEM,
    EVALUATOR_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)


class LLMEvaluator:
    def __init__(self, llm_client: LLMClient, evidence_count: int = 8, max_chars: int = 1500):

        self.llm_client = llm_client
        self.evidence_count = evidence_count
        self.max_chars = max_chars

    def _format_evidence(self, evidences: List[RetrievalEvidence], count: int, max_chars: int) -> tuple[LiteralString, int]:
        seen: set[str] = set()
        selected: list[RetrievalEvidence] = []
        for ev in evidences:
            if ev.chunk_id in seen:
                continue
            seen.add(ev.chunk_id)
            selected.append(ev)
            if len(selected) >= count:
                break

        lines = []
        for i, ev in enumerate(selected, 1):
            text_preview = (ev.text[:max_chars] + '...') if len(ev.text) > max_chars else ev.text
            lines.append(f"Evidence {i}: {text_preview}")
        return "\n\n".join(lines), len(selected)

    async def evaluate(
        self,
        query: str,
        evidences: List[RetrievalEvidence],
    ) -> RetrievalEvaluation:

        formatted_evidence, evidence_count = self._format_evidence(evidences, self.evidence_count, self.max_chars)

        prompt = EVALUATOR_USER_TEMPLATE.format(
            query=query,
            evidence_count=evidence_count,
            evidence_text=formatted_evidence,
        )

        try:
            metrics_registry.observe_prompt_use(
                prompt_name=AGENTIC_EVALUATOR_PROMPT_SPEC.name,
                prompt_version=AGENTIC_EVALUATOR_PROMPT_SPEC.version,
                prompt_sha256=AGENTIC_EVALUATOR_PROMPT_SPEC.sha256,
            )
            response = await self.llm_client.complete_json(prompt=prompt, system=EVALUATOR_SYSTEM)

            return RetrievalEvaluation(
                coverage=response["coverage"],
                confidence=response["confidence"],
                redundancy=response["redundancy"],
                sufficient=response["sufficient"],
                missing_topics=response['missing_topics'],
                retry_queries=response['retry_queries']
            )

        except (LLMParseError, ValidationError, KeyError) as e:
            metrics_registry.observe_llm_fallback(operation="agentic_evaluator", reason=type(e).__name__)
            logger.warning(f"LLMEvaluator failed to parse response, using fallback: {e}")
            return RetrievalEvaluation(
                coverage=0.0,
                confidence=0.0,
                redundancy=0.0,
                sufficient=False,
                missing_topics=[],
                retry_queries=[]
            )