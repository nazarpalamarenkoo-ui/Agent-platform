import logging

from pydantic import ValidationError
from src.core.metrics import metrics_registry
from src.rag.retrieval.agentic.exceptions import LLMParseError
from src.rag.retrieval.agentic.llm_client import LLMClient
from src.rag.retrieval.agentic.models import SearchPlan
from src.rag.retrieval.agentic.prompts import (
    AGENTIC_PLANNER_PROMPT_SPEC,
    PLANNER_SYSTEM,
    PLANNER_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

class LLMPlanner:
    
    def __init__(self, llm_client: LLMClient):
        
        self.llm_client = llm_client
        
    async def create(self, query: str, knowledge_packs: list[str]) -> SearchPlan:
        packs_str = ", ".join(knowledge_packs)
        prompt = PLANNER_USER_TEMPLATE.format(
            query = query,
            knowledge_packs = packs_str
        )
        
        try:
            metrics_registry.observe_prompt_use(
                prompt_name=AGENTIC_PLANNER_PROMPT_SPEC.name,
                prompt_version=AGENTIC_PLANNER_PROMPT_SPEC.version,
                prompt_sha256=AGENTIC_PLANNER_PROMPT_SPEC.sha256,
            )
            response = await self.llm_client.complete_json(prompt=prompt, system=PLANNER_SYSTEM)
            
            return SearchPlan(subqueries=response["subqueries"], reasoning=response.get("reasoning", ""))
            
        except (LLMParseError, ValidationError, KeyError) as e:
            metrics_registry.observe_llm_fallback(operation="agentic_planner", reason=type(e).__name__)
            logger.warning(f"LLMPlanner fallback: {e}")
            return SearchPlan(subqueries=[query])
        
        