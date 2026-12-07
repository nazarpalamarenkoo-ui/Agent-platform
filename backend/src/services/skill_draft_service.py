from difflib import SequenceMatcher
import logging

from arq.connections import ArqRedis
from src.catalog.draft.planner import DraftPlanner
from src.core.logging import get_request_id
from src.core.metrics import metrics_registry
from src.core.tracing import inject_trace_context
from src.schemas.skill_drafts import PackRef, PackSuggestion
from src.catalog.draft.sources import WARN_NO_PACKS, collect_snippets
from src.db.models.background_jobs import JobStatus, JobType
from src.db.models.skills import Skill
from src.db.models.users import User
from src.rag.retrieval.agentic.llm_client import track_token_usage
from src.repositories.background_job_repo import BackgroundJobRepository
from src.repositories.skill_draft_feedback_repo import SkillDraftFeedbackRepository
from src.repositories.skill_repo import SkillRepository
from src.repositories.knowledge_pack_repo import KnowledgePackRepository
from src.repositories.token_usage_event_repo import TokenUsageEventRepository
from src.schemas.skill_drafts import (
    SkillDraftConfirm,
    SkillDraftRequest,
    SkillDraftResult,
    SkillDraftStatus,
)
from src.services.config_bundle_service import ConfigBundleService
from src.services.errors import ConflictError, ForbiddenError, NotFoundError
from src.services.knowledge_service import KnowledgeService
from src.services.user_skill_service import UserSkillService
from src.worker.queues import INGESTION_QUEUE

logger = logging.getLogger(__name__)

GENERIC_DRAFT_ERROR = "Draft generation failed, try again later"
NO_RELEVANT_SOURCES_ERROR = (
    "No relevant indexed sources were found in the selected knowledge packs. "
    "Run discovery for a pack or choose one with relevant documents."
)
CONFIRMED_KEY = "confirmed_skill_id"
DISCARDED_KEY = "discarded"
PACKS_UNAVAILABLE = "One or more selected knowledge packs are unavailable"
TOKEN_LIMIT_EXCEEDED = "Token limit exceeded"


def _compute_edit_outcome(
    *,
    draft_name: str,
    draft_description: str,
    draft_content: str,
    final_name: str,
    final_description: str,
    final_content: str,
) -> tuple[str, float]:
    clean = (
        draft_name.strip() == final_name.strip()
        and draft_description.strip() == final_description.strip()
        and draft_content.strip() == final_content.strip()
    )
    if clean:
        return "accepted_clean", 0.0
    ratio = SequenceMatcher(None, draft_content.strip(), final_content.strip()).ratio()
    return "accepted_edited", round(max(0.0, min(1.0, 1.0 - ratio)), 4)

class DraftQueueError(Exception):
    pass

class SkillDraftService:

    def __init__(
        self,
        job_repo: BackgroundJobRepository,
        arq_pool: ArqRedis,
        skill_repo: SkillRepository,
        user_skill_service: UserSkillService,
        knowledge_service: KnowledgeService,
        bundle_service: ConfigBundleService,
        pack_repo: KnowledgePackRepository,
        planner: DraftPlanner,
        token_repo: TokenUsageEventRepository | None = None,
        feedback_repo: SkillDraftFeedbackRepository | None = None,
    ):
        self.job_repo = job_repo
        self.arq_pool = arq_pool
        self.skill_repo = skill_repo
        self.user_skills = user_skill_service
        self.knowledge = knowledge_service
        self.bundles = bundle_service
        self.pack_repo = pack_repo
        self.planner = planner
        self.token_repo = token_repo
        self.feedback_repo = feedback_repo
        
    async def _resolve_packs(self, actor: User, req: SkillDraftRequest) -> list:
        packs: dict[int, object] = {}

        explicit_ids = list(dict.fromkeys(req.knowledge_pack_ids))
        if explicit_ids:
            found = await self.pack_repo.get_active_many(explicit_ids)
            if len(found) != len(explicit_ids):
                raise NotFoundError(PACKS_UNAVAILABLE)
            packs.update({p.id: p for p in found})

        if req.config_bundle_id is not None:
            if not actor.is_admin:
                await self.bundles.get_bundle(req.config_bundle_id, actor.id)
            for pack in await self.pack_repo.list_for_bundle(req.config_bundle_id):
                if pack.archived_at is None:
                    packs.setdefault(pack.id, pack)

        return list(packs.values())
    
    async def request_draft(self, actor: User, req: SkillDraftRequest) -> tuple[int, str]:
        if self.token_repo is not None and await self.token_repo.is_user_limit_exceeded(actor.id):
            raise ForbiddenError(TOKEN_LIMIT_EXCEEDED)

        limit = self.user_skills.max_private_skills
        if await self.skill_repo.count_owned_active(actor.id) >= limit:
            raise ConflictError(f"You can have at most {limit} active private skills")

        intent = req.intent.strip()
        packs = await self._resolve_packs(actor, req)
        queries = [intent] + [q.strip() for q in req.search_queries if q.strip()]

        need_pick = req.auto_packs and not packs
        need_queries = bool(packs) and not req.search_queries
        if need_pick or need_queries:
            with track_token_usage() as usage:
                plan = await self.planner.plan(intent, pick_packs=need_pick)
            if self.token_repo is not None and usage.total_tokens > 0:
                try:
                    await self.token_repo.report_usage_by_user_id(actor.id, usage.total_tokens)
                except Exception:
                    logger.warning(
                        "Failed to record planner token usage for user %s", actor.id, exc_info=True
                    )
            if need_pick and plan.pack_ids:
                packs = await self.pack_repo.get_active_many(plan.pack_ids)
            queries += plan.queries
        queries = list(dict.fromkeys(queries))

        snippets: list[dict] = []
        warnings: list[str] = []
        if packs:
            snippets, warnings = await collect_snippets(self.knowledge, queries, packs)
        else:
            warnings = [WARN_NO_PACKS]

        payload = {
            "intent": intent,
            "skill_name": req.skill_name,
            "description": req.description,
            "source_text": req.source_text,
            "snippets": snippets,
            "retrieval_warnings": warnings,
        }
        req_id = get_request_id()
        if req_id and req_id != "-":
            payload["request_id"] = req_id
        job = await self.job_repo.create(
            job_type=JobType.SKILL_GENERATION, user_id=actor.id, payload=payload
        )
        try:
            enqueued = await self.arq_pool.enqueue_job(
                "run_skill_draft",
                job.id,
                **payload,
                trace_context=inject_trace_context(),
                user_id=actor.id,
                _job_id=f"skill_draft:{job.id}",
                _queue_name=INGESTION_QUEUE,
            )
        except Exception as exc:
            logger.exception("Failed to enqueue draft job %d", job.id)
            await self.job_repo.mark_failed(job.id, f"Enqueue failed: {exc}")
            raise DraftQueueError("Queue unavailable") from exc
        if enqueued is None:
            await self.job_repo.mark_failed(job.id, "Duplicate arq job id")
            raise ConflictError("Draft job already enqueued")
        return job.id, job.status

    async def get_status(self, actor: User, job_id: int) -> SkillDraftStatus:
        job = await self._get_owned_job(actor, job_id)
        draft = None
        if job.status == JobStatus.DONE.value and job.result:
            draft_data, _ = self._split_result(job.result)
            draft = SkillDraftResult.model_validate(draft_data)
        error = None
        if job.error:
            error = (
                NO_RELEVANT_SOURCES_ERROR
                if "No relevant source material found in the selected knowledge packs" in job.error
                else GENERIC_DRAFT_ERROR
            )
        return SkillDraftStatus(
            job_id=job.id,
            status=job.status,
            error=error,
            draft=draft,
        )
        
    async def attach_used_packs(self, actor: User, job_id: int, bundle_id: int):
        job = await self._get_owned_job(actor, job_id)
        if job.status != JobStatus.DONE.value or not job.result:
            raise ConflictError("Draft is not ready")
        draft_data, _ = self._split_result(job.result)
        draft = SkillDraftResult.model_validate(draft_data)
        pack_ids = [p.id for p in draft.used_packs if p.id is not None]
        return await self.bundles.add_to_bundle(
            bundle_id, actor.id, knowledge_pack_ids=pack_ids
        )
        
    async def confirm(self, actor: User, job_id: int, body: SkillDraftConfirm) -> Skill:
        job = await self._get_owned_job(actor, job_id)
        if job.status != JobStatus.DONE.value or not job.result:
            raise ConflictError("Draft is not ready")

        draft_data, confirmed_id = self._split_result(job.result)
        if confirmed_id is not None:
            try:
                return await self.user_skills.get_skill(actor, confirmed_id)
            except NotFoundError:
                pass

        draft = SkillDraftResult.model_validate(draft_data)
        final_name = body.skill_name or draft.skill_name
        final_description = body.description or draft.description
        final_content = body.content or draft.content
        domain_ids = body.domain_ids or sorted(
            {p.domain_id for p in draft.used_packs if p.domain_id is not None}
        )
        skill = await self.user_skills.create_skill(
            actor,
            final_name,
            final_description,
            final_content,
            domain_ids,
        )
        await self.job_repo.set_result(job.id, {**draft_data, CONFIRMED_KEY: skill.id})

        grounded = bool(getattr(draft, "grounded", False))
        prompt_version = getattr(draft, "prompt_version", None)
        outcome, edit_ratio = _compute_edit_outcome(
            draft_name=draft.skill_name,
            draft_description=draft.description,
            draft_content=draft.content,
            final_name=final_name,
            final_description=final_description,
            final_content=final_content,
        )
        metrics_registry.observe_skill_draft_outcome(outcome=outcome, grounded=grounded)
        if self.feedback_repo is not None:
            try:
                await self.feedback_repo.record(
                    user_id=actor.id,
                    job_id=job.id,
                    skill_id=skill.id,
                    outcome=outcome,
                    grounded=grounded,
                    prompt_version=prompt_version,
                    edit_distance_ratio=edit_ratio,
                    draft_snapshot=(
                        {
                            "skill_name": draft.skill_name,
                            "description": draft.description,
                            "content": draft.content,
                        }
                        if outcome == "accepted_edited"
                        else None
                    ),
                    final_snapshot=(
                        {
                            "skill_name": final_name,
                            "description": final_description,
                            "content": final_content,
                        }
                        if outcome == "accepted_edited"
                        else None
                    ),
                )
            except Exception:
                logger.warning("Failed to record draft confirm feedback for job %s", job.id, exc_info=True)
        return skill

    async def discard(self, actor: User, job_id: int) -> str:
        job = await self._get_owned_job(actor, job_id)
        if not job.result:
            return "discarded"

        raw_result = dict(job.result)
        if raw_result.get(CONFIRMED_KEY) is not None or raw_result.get(DISCARDED_KEY):
            return "discarded"

        draft = SkillDraftResult.model_validate(
            {k: v for k, v in raw_result.items() if k not in (CONFIRMED_KEY, DISCARDED_KEY)}
        )
        grounded = bool(getattr(draft, "grounded", False))
        prompt_version = getattr(draft, "prompt_version", None)

        await self.job_repo.set_result(job.id, {**raw_result, DISCARDED_KEY: True})
        metrics_registry.observe_skill_draft_outcome(outcome="discarded", grounded=grounded)
        if self.feedback_repo is not None:
            try:
                await self.feedback_repo.record(
                    user_id=actor.id,
                    job_id=job.id,
                    outcome="discarded",
                    grounded=grounded,
                    prompt_version=prompt_version,
                    draft_snapshot={
                        "skill_name": draft.skill_name,
                        "description": draft.description,
                        "content": draft.content,
                    },
                )
            except Exception:
                logger.warning("Failed to record draft discard feedback for job %s", job.id, exc_info=True)
        return "discarded"
    
    async def suggest_packs(self, intent: str) -> PackSuggestion:
        plan = await self.planner.plan(intent, pick_packs=True)
        packs = await self.pack_repo.get_active_many(plan.pack_ids)
        order = {pid: i for i, pid in enumerate(plan.pack_ids)}
        packs.sort(key=lambda p: order.get(p.id, 99))
        return PackSuggestion(
            packs=[PackRef(id=p.id, slug=p.slug, name=p.name, description=p.description)
                   for p in packs],
            queries=plan.queries,
        )
        
    @staticmethod
    def _split_result(result: dict) -> tuple[dict, int | None]:
        data = dict(result)
        confirmed = data.pop(CONFIRMED_KEY, None)
        return data, confirmed

    async def _get_owned_job(self, actor: User, job_id: int):
        job = await self.job_repo.get(job_id)
        if (
            job is None
            or job.user_id != actor.id
            or job.job_type != JobType.SKILL_GENERATION.value
        ):
            raise NotFoundError("Draft not found")
        return job
