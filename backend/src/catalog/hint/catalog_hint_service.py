import asyncio
import logging
import re
from collections import Counter

from src.catalog.draft.generator import SkillDraftGenerator
from src.catalog.draft.models import DraftSpec, Snippet
from src.catalog.draft.sources import collect_snippets
from src.catalog.hint.candidate_collector import CandidateCollector
from src.catalog.hint.exceptions import HintClientError, HintParseError, HintValidationError
from src.catalog.hint.models import CandidateKind, CatalogCandidate, HintProposal, HintSelection
from src.catalog.hint.parser import parse
from src.catalog.hint.prompts import (
    CANDIDATE_LINE_TEMPLATE,
    CANDIDATE_SECTION_TEMPLATE,
    HINT_PROMPT_SPEC,
    HINT_SYSTEM_PROMPT,
    HINT_USER_TEMPLATE,
)
from src.core.logging import get_request_id
from src.core.metrics import metrics_registry
from src.core.tracing import inject_trace_context
from src.db.models.background_jobs import JobType
from src.rag.retrieval.agentic.exceptions import LLMClientError, LLMParseError, LLMRateLimitError
from src.rag.retrieval.agentic.llm_client import LLMClient, track_token_usage
from src.repositories.agent_profile_repo import AgentProfileRepository
from src.repositories.background_job_repo import BackgroundJobRepository
from src.repositories.document_repo import DocumentRepository
from src.repositories.knowledge_pack_repo import KnowledgePackRepository
from src.repositories.skill_repo import SkillRepository
from src.repositories.token_usage_event_repo import TokenUsageEventRepository
from src.repositories.tool_repo import ToolDefinitionRepository
from src.schemas.skill_drafts import SkillDraftResult
from src.services.errors import ForbiddenError
from src.services.knowledge_service import KnowledgeService
from src.worker.queues import INGESTION_QUEUE

logger = logging.getLogger(__name__)

CANDIDATE_WARN_THRESHOLD = 500
MAX_INTENT_CHARS = 2000
TOKEN_LIMIT_EXCEEDED = "Token limit exceeded"
DEFAULT_HINT_LLM_TIMEOUT = 15.0
_WORD_RE = re.compile(r"[a-zA-Z0-9_\u0400-\u04FF]{2,}")


class CatalogHintService:

    def __init__(
        self,
        llm_client: LLMClient,
        candidate_collector: CandidateCollector,
        skill_repo: SkillRepository,
        tool_repo: ToolDefinitionRepository,
        pack_repo: KnowledgePackRepository,
        agent_repo: AgentProfileRepository,
        knowledge_service: KnowledgeService | None = None,
        draft_generator: SkillDraftGenerator | None = None,
        document_repo: DocumentRepository | None = None,
        token_repo: TokenUsageEventRepository | None = None,
        job_repo: BackgroundJobRepository | None = None,
        arq_pool=None,
        max_retries: int = 1,
        llm_timeout: float = DEFAULT_HINT_LLM_TIMEOUT,
        fallback_on_error: bool = False,
    ):
        self.llm_client = llm_client
        self.candidate_collector = candidate_collector
        self.skill_repo = skill_repo
        self.tool_repo = tool_repo
        self.pack_repo = pack_repo
        self.agent_repo = agent_repo
        self.knowledge_service = knowledge_service
        self.draft_generator = draft_generator
        self.document_repo = document_repo
        self.token_repo = token_repo
        self.job_repo = job_repo
        self.arq_pool = arq_pool
        self.max_retries = max_retries
        self.llm_timeout = llm_timeout
        self.fallback_on_error = fallback_on_error

    async def propose(
        self,
        viewer_id: int,
        intent: str,
        *,
        async_skill_generation: bool = True,
    ) -> HintProposal:
        if not intent or not intent.strip():
            raise ValueError("intent cannot be empty")
        if len(intent) > MAX_INTENT_CHARS:
            raise ValueError(f"intent must not exceed {MAX_INTENT_CHARS} characters")

        if self.token_repo is not None and await self.token_repo.is_user_limit_exceeded(viewer_id):
            raise ForbiddenError(TOKEN_LIMIT_EXCEEDED)

        candidates = await self.candidate_collector.collect(viewer_id)
        self._log_candidates(viewer_id, candidates)
        if not candidates:
            return HintProposal(reasoning="Catalog is currently empty.")

        clean_intent = intent.strip()
        prompt = self._build_prompt(clean_intent, candidates)
        agent_id: int | None = None

        with track_token_usage() as usage:
            try:
                selection = await self._ask_with_retry(prompt, candidates, intent=clean_intent)
                proposal, packs = await self._expand_with_packs(viewer_id, selection)
                if proposal.agent_profile:
                    agent_id = proposal.agent_profile.get("id")

                if packs and self.knowledge_service is not None:
                    await self._attach_grounded_skill(
                        proposal=proposal,
                        viewer_id=viewer_id,
                        intent=clean_intent,
                        selection=selection,
                        packs=packs,
                        async_skill_generation=async_skill_generation,
                    )
                return proposal
            finally:
                if self.token_repo is not None and usage.total_tokens > 0:
                    try:
                        await self.token_repo.report_usage_by_user_id(
                            user_id=viewer_id,
                            tokens_used=usage.total_tokens,
                            agent_id=agent_id,
                        )
                    except Exception:
                        logger.warning(
                            "Failed to record token usage for user %s", viewer_id, exc_info=True
                        )

    def _log_candidates(self, viewer_id: int, candidates: list[CatalogCandidate]) -> None:
        counts = Counter(c.kind.value for c in candidates)
        logger.info(
            "hint_candidates: user=%s total=%d %s", viewer_id, len(candidates), dict(counts)
        )
        if len(candidates) > CANDIDATE_WARN_THRESHOLD:
            logger.warning(
                "hint_candidates_over_threshold: total=%d threshold=%d",
                len(candidates),
                CANDIDATE_WARN_THRESHOLD,
            )

    async def _ask_with_retry(
        self,
        prompt: str,
        candidates: list[CatalogCandidate],
        *,
        intent: str = "",
    ) -> HintSelection:
        last_error = "unknown error"

        for attempt in range(1 + self.max_retries):
            try:
                metrics_registry.observe_prompt_use(
                    prompt_name=HINT_PROMPT_SPEC.name,
                    prompt_version=HINT_PROMPT_SPEC.version,
                    prompt_sha256=HINT_PROMPT_SPEC.sha256,
                )
                coro = self.llm_client.complete_json(
                    prompt=prompt, system=HINT_SYSTEM_PROMPT
                )
                raw = (
                    await asyncio.wait_for(coro, timeout=self.llm_timeout)
                    if self.llm_timeout and self.llm_timeout > 0
                    else await coro
                )
                return parse(raw, candidates)
            except asyncio.TimeoutError:
                metrics_registry.observe_llm_fallback(operation="catalog_hint", reason="timeout")
                logger.warning(
                    "Hint LLM timed out after %.1fs; falling back to local catalog matching (prompt_version=%s)",
                    self.llm_timeout,
                    HINT_PROMPT_SPEC.version,
                )
                return self._lexical_fallback_selection(intent, candidates, reason="LLM provider timed out")
            except LLMRateLimitError as e:
                if self.fallback_on_error:
                    metrics_registry.observe_llm_fallback(operation="catalog_hint", reason="rate_limit")
                    logger.warning("Hint LLM rate-limited; falling back to local catalog matching: %s", e)
                    return self._lexical_fallback_selection(intent, candidates, reason="LLM rate limit reached")
                raise HintClientError(f"LLM rate limit exhausted: {e}") from e
            except LLMClientError as e:
                if self.fallback_on_error:
                    metrics_registry.observe_llm_fallback(operation="catalog_hint", reason="client_error")
                    logger.warning("Hint LLM error; falling back to local catalog matching: %s", e)
                    return self._lexical_fallback_selection(intent, candidates, reason="LLM provider unavailable")
                raise HintClientError(f"LLM provider error: {e}") from e
            except (LLMParseError, HintParseError, HintValidationError) as e:
                metrics_registry.observe_llm_parse_failure(
                    operation="catalog_hint",
                    model=getattr(self.llm_client, "model", "unknown"),
                )
                last_error = str(e)
                logger.warning(
                    "Hint attempt %d/%d failed: %s",
                    attempt + 1,
                    1 + self.max_retries,
                    e,
                )
                continue

        raise HintValidationError(f"Invalid hint response after retries: {last_error}")

    @staticmethod
    def _lexical_fallback_selection(
        intent: str,
        candidates: list[CatalogCandidate],
        *,
        reason: str,
    ) -> HintSelection:
        """Fast deterministic keyword fallback over catalog candidates when LLM times out or fails."""
        intent_tokens = {t.lower() for t in _WORD_RE.findall(intent or "")}
        scored: dict[CandidateKind, list[tuple[int, CatalogCandidate]]] = {k: [] for k in CandidateKind}

        if intent_tokens:
            for c in candidates:
                haystack = {t.lower() for t in _WORD_RE.findall(f"{c.name} {c.description}")}
                overlap = len(intent_tokens & haystack)
                if overlap > 0:
                    scored[c.kind].append((overlap, c))

        for kind in scored:
            scored[kind].sort(key=lambda pair: pair[0], reverse=True)

        profile_key = scored[CandidateKind.PROFILE][0][1].key if scored[CandidateKind.PROFILE] else None
        skill_keys = [c.key for _, c in scored[CandidateKind.SKILL][:3]]
        tool_keys = [c.key for _, c in scored[CandidateKind.TOOL][:3]]
        pack_keys = [c.key for _, c in scored[CandidateKind.PACK][:3]]

        return HintSelection(
            profile_key=profile_key,
            skill_keys=skill_keys,
            tool_keys=tool_keys,
            knowledge_pack_keys=pack_keys,
            search_queries=[intent.strip()] if intent.strip() else [],
            reasoning=f"Quick catalog match applied ({reason}).",
        )

    def _build_prompt(self, intent: str, candidates: list[CatalogCandidate]) -> str:
        by_kind: dict[str, list[CatalogCandidate]] = {}
        for c in candidates:
            by_kind.setdefault(c.kind.value, []).append(c)

        def section(title: str, kind: str) -> str:
            items = by_kind.get(kind, [])
            if not items:
                return CANDIDATE_SECTION_TEMPLATE.format(title=title, lines="(none available)")
            lines = "\n".join(
                CANDIDATE_LINE_TEMPLATE.format(key=c.key, name=c.name, description=c.description)
                for c in items
            )
            return CANDIDATE_SECTION_TEMPLATE.format(title=title, lines=lines)

        return HINT_USER_TEMPLATE.format(
            intent=intent.strip(),
            profiles_section=section("Agent Profiles", "profile"),
            skills_section=section("Skills", "skill"),
            tools_section=section("Tools", "tool"),
            packs_section=section("Knowledge Packs", "pack"),
        )

    async def _expand(self, viewer_id: int, selection: HintSelection) -> HintProposal:
        proposal, _ = await self._expand_with_packs(viewer_id, selection)
        return proposal

    async def _expand_with_packs(
        self, viewer_id: int, selection: HintSelection
    ) -> tuple[HintProposal, list]:
        profile = None
        inherited_skill_ids: set[int] = set()
        inherited_tool_ids: set[int] = set()

        if selection.profile_key is not None:
            agent = await self.agent_repo.get_active(
                _entity_id(selection.profile_key), viewer_id=viewer_id
            )
            if agent is not None:
                profile = {
                    "id": agent.id,
                    "name": agent.agent_name,
                    "description": agent.description,
                }
                base_skills = [
                    {"id": s.id, "name": s.skill_name}
                    for s in agent.skills
                    if getattr(s, "skill_name", None)
                ]
                base_tools = [
                    {"id": t.id, "name": t.tool_name}
                    for t in agent.tools
                    if getattr(t, "tool_name", None)
                ]
                if base_skills:
                    profile["base_skills"] = base_skills
                if base_tools:
                    profile["base_tools"] = base_tools
                inherited_skill_ids = {s.id for s in agent.skills}
                inherited_tool_ids = {t.id for t in agent.tools}

        skill_ids = [_entity_id(k) for k in selection.skill_keys]
        skills = _in_order(
            await self.skill_repo.get_visible_many(skill_ids, viewer_id), skill_ids
        )
        skills = [s for s in skills if s.id not in inherited_skill_ids]

        tool_ids = [_entity_id(k) for k in selection.tool_keys]
        tools = _in_order(await self.tool_repo.get_visible_many(tool_ids, viewer_id), tool_ids)
        tools = [t for t in tools if t.id not in inherited_tool_ids]

        pack_ids = [_entity_id(k) for k in selection.knowledge_pack_keys]
        packs = _in_order(await self.pack_repo.get_active_many(pack_ids), pack_ids)

        proposal = HintProposal(
            agent_profile=profile,
            skills=[{"id": s.id, "name": s.skill_name, "description": s.description} for s in skills],
            tools=[{"id": t.id, "name": t.tool_name, "description": t.description} for t in tools],
            knowledge_packs=[{"id": p.id, "name": p.name, "description": p.description} for p in packs],
            gaps=selection.gaps,
            reasoning=selection.reasoning,
        )
        return proposal, packs

    async def _attach_grounded_skill(
        self,
        *,
        proposal: HintProposal,
        viewer_id: int,
        intent: str,
        selection: HintSelection,
        packs: list,
        async_skill_generation: bool,
    ) -> None:
        queries = list(
            dict.fromkeys(
                q.strip()
                for q in [intent, *selection.search_queries]
                if isinstance(q, str) and q.strip()
            )
        )

        # Catalog hints are interactive. When the queue is available, create the
        # draft job now and let the worker retrieve sources and generate the skill.
        # This keeps slow RAG/model startup out of the /catalog/hint request.
        if async_skill_generation and self.job_repo is not None and self.arq_pool is not None:
            focused_query = next(
                (q.strip() for q in selection.search_queries if isinstance(q, str) and q.strip()),
                intent,
            )
            enqueued_job_id = await self._enqueue_grounded_skill_job(
                viewer_id=viewer_id,
                intent=intent,
                # Use the planner's focused RAG query and avoid fanning one
                # interactive hint into several expensive reranker calls.
                queries=[focused_query],
                packs=packs,
            )
            proposal.draft_job_id = enqueued_job_id
            return

        # Synchronous generation is retained for explicit callers that disable
        # async mode and for lightweight service tests without a worker queue.
        snippets_raw, warnings = await collect_snippets(
            self.knowledge_service,
            queries,
            packs,
            document_repo=self.document_repo,
        )
        if not snippets_raw:
            return

        proposal.generated_skill = await self._run_sync_skill_generation(
            intent=intent,
            snippets_raw=snippets_raw,
            warnings=warnings,
        )

    async def _enqueue_grounded_skill_job(
        self,
        *,
        viewer_id: int,
        intent: str,
        queries: list[str],
        packs: list,
    ) -> int | None:
        payload = {
            "intent": intent,
            "skill_name": None,
            "description": None,
            "source_text": None,
            "retrieval_queries": queries,
            "require_grounding": True,
            "knowledge_packs": [
                {
                    "id": pack.id,
                    "slug": pack.slug,
                    "name": pack.name,
                    "domain_id": getattr(pack, "domain_id", None),
                }
                for pack in packs
            ],
        }
        req_id = get_request_id()
        if req_id and req_id != "-":
            payload["request_id"] = req_id

        try:
            job = await self.job_repo.create(
                job_type=JobType.SKILL_GENERATION,
                user_id=viewer_id,
                payload=payload,
            )
            enqueued = await self.arq_pool.enqueue_job(
                "run_skill_draft",
                job.id,
                **payload,
                trace_context=inject_trace_context(),
                user_id=viewer_id,
                _job_id=f"skill_draft:{job.id}",
                _queue_name=INGESTION_QUEUE,
            )
            if enqueued is None:
                await self.job_repo.mark_failed(job.id, "Duplicate arq job id")
                return None
            return job.id
        except Exception as exc:
            logger.warning("Hint async skill enqueue failed; returning hint without a draft: %s", exc)
            return None

    async def _run_sync_skill_generation(
        self,
        *,
        intent: str,
        snippets_raw: list[dict],
        warnings: list[str],
    ) -> SkillDraftResult | None:
        snippets = tuple(Snippet.from_dict(s) for s in snippets_raw)
        generator = self.draft_generator or SkillDraftGenerator(
            llm_client=self.llm_client,
            max_retries=self.max_retries,
        )
        try:
            return await generator.generate(
                DraftSpec(
                    intent=intent,
                    snippets=snippets,
                    warnings=tuple(warnings),
                )
            )
        except Exception as exc:
            logger.warning("Hint skill generation failed: %s", exc)
            return None

    async def _generate_grounded_skill(
        self,
        intent: str,
        selection: HintSelection,
        packs: list,
    ) -> SkillDraftResult | None:
        queries = list(
            dict.fromkeys(
                q.strip()
                for q in [intent, *selection.search_queries]
                if isinstance(q, str) and q.strip()
            )
        )
        snippets_raw, warnings = await collect_snippets(
            self.knowledge_service,
            queries,
            packs,
            document_repo=self.document_repo,
        )
        if not snippets_raw:
            return None
        return await self._run_sync_skill_generation(
            intent=intent,
            snippets_raw=snippets_raw,
            warnings=warnings,
        )


def _entity_id(key: str) -> int:
    return int(key.rsplit(":", 1)[1])


def _in_order(items: list, ids: list[int]) -> list:
    position = {entity_id: index for index, entity_id in enumerate(ids)}
    return sorted(items, key=lambda item: position.get(item.id, len(ids)))
