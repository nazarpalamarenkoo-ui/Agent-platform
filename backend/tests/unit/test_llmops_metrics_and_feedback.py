import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai import APITimeoutError

from src.core.metrics import PlatformMetricsRegistry, metrics_registry
from src.core.prompts import get_prompt_spec, list_prompt_specs
from src.db.models.background_jobs import JobStatus, JobType
from src.knowledge.acquisition.judge.exceptions import JudgeClientError, JudgeParseError
from src.knowledge.acquisition.judge.judge_llm_client import JudgeLLMClient
from src.services.skill_draft_service import CONFIRMED_KEY, DISCARDED_KEY, SkillDraftService

# Ensure prompt modules are imported so they register into the prompt catalog
import src.catalog.draft.planner  # noqa: F401
import src.catalog.draft.prompts  # noqa: F401
import src.catalog.hint.prompts  # noqa: F401
import src.knowledge.acquisition.judge.prompts  # noqa: F401
import src.rag.retrieval.agentic.prompts  # noqa: F401


def test_prompt_registry_contains_all_system_prompts():
    specs = list_prompt_specs()
    for name in (
        "catalog_hint",
        "skill_draft",
        "draft_planner",
        "agentic_planner",
        "agentic_evaluator",
        "knowledge_judge",
    ):
        spec = get_prompt_spec(name)
        assert spec is not None
        assert spec.name == name
        assert spec.version
        assert len(spec.sha256) == 12
        assert len(spec.text) > 20
        assert name in specs


def test_metrics_registry_renders_llmops_series():
    reg = PlatformMetricsRegistry()
    reg.observe_prompt_use(prompt_name="skill_draft", prompt_version="1.0.0", prompt_sha256="abc123")
    reg.observe_llm_parse_failure(operation="knowledge_judge", model="qwen2.5-3b")
    reg.observe_llm_fallback(operation="catalog_hint", reason="timeout")
    reg.observe_skill_draft_outcome(outcome="accepted_clean", grounded=True)
    reg.observe_skill_draft_outcome(outcome="accepted_edited", grounded=True)
    reg.observe_skill_draft_outcome(outcome="discarded", grounded=False)

    text = reg.render_prometheus()
    assert 'platform_llm_prompt_calls_total{prompt_name="skill_draft",prompt_version="1.0.0",sha256="abc123"} 1' in text
    assert 'platform_llm_parse_failures_total{operation="knowledge_judge",model="qwen2.5-3b"} 1' in text
    assert 'platform_llm_fallbacks_total{operation="catalog_hint",reason="timeout"} 1' in text
    assert 'platform_skill_draft_outcomes_total{outcome="accepted_clean",grounded="true"} 1' in text
    assert 'platform_skill_draft_outcomes_total{outcome="accepted_edited",grounded="true"} 1' in text
    assert 'platform_skill_draft_outcomes_total{outcome="discarded",grounded="false"} 1' in text


@pytest.mark.asyncio
async def test_judge_llm_client_records_prometheus_success_and_failures():
    metrics_registry.reset()
    client = JudgeLLMClient(base_url="http://judge.local/v1", model="qwen-judge", max_tokens=500)
    client.client = MagicMock()

    choice = SimpleNamespace(
        finish_reason="stop",
        message=SimpleNamespace(content=json.dumps({"results": []})),
    )
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=30, total_tokens=150)
    client.client.chat.completions.create = AsyncMock(
        return_value=SimpleNamespace(choices=[choice], usage=usage)
    )

    out = await client.complete_json("sys", "usr")
    assert out == {"results": []}

    # Parse failure
    bad_choice = SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="not-json"))
    client.client.chat.completions.create = AsyncMock(
        return_value=SimpleNamespace(choices=[bad_choice], usage=usage)
    )
    with pytest.raises(JudgeParseError):
        await client.complete_json("sys", "usr")

    # Timeout failure
    req = httpx.Request("POST", "http://judge.local/v1/chat/completions")
    client.client.chat.completions.create = AsyncMock(side_effect=APITimeoutError(request=req))
    with pytest.raises(JudgeClientError):
        await client.complete_json("sys", "usr")

    prom = metrics_registry.render_prometheus()
    assert 'platform_llm_calls_total{model="qwen-judge",status="success"} 1' in prom
    assert 'platform_llm_calls_total{model="qwen-judge",status="parse_error"} 1' in prom
    assert 'platform_llm_calls_total{model="qwen-judge",status="timeout"} 1' in prom
    assert 'platform_llm_tokens_total{model="qwen-judge",type="total"} 300' in prom
    assert 'platform_llm_parse_failures_total{operation="knowledge_judge",model="qwen-judge"} 1' in prom


def _make_draft_service():
    job_repo = AsyncMock()
    arq_pool = AsyncMock()
    skill_repo = AsyncMock()
    user_skills = AsyncMock()
    knowledge = AsyncMock()
    bundles = AsyncMock()
    pack_repo = AsyncMock()
    planner = AsyncMock()
    feedback_repo = AsyncMock()
    svc = SkillDraftService(
        job_repo=job_repo,
        arq_pool=arq_pool,
        skill_repo=skill_repo,
        user_skill_service=user_skills,
        knowledge_service=knowledge,
        bundle_service=bundles,
        pack_repo=pack_repo,
        planner=planner,
        feedback_repo=feedback_repo,
    )
    return svc, job_repo, user_skills, feedback_repo


@pytest.mark.asyncio
async def test_confirm_records_clean_and_edited_feedback():
    metrics_registry.reset()
    svc, job_repo, user_skills, feedback_repo = _make_draft_service()
    actor = SimpleNamespace(id=7, is_admin=False)
    draft_payload = {
        "skill_name": "Docker Audit",
        "description": "Audit Dockerfiles",
        "content": "## Steps\n1. Check base image",
        "grounded": True,
        "sources": ["docker#1"],
        "used_packs": [],
        "warnings": [],
        "prompt_name": "skill_draft",
        "prompt_version": "1.0.0:abcdef123456",
    }

    # Case 1: clean accept
    job_repo.get.return_value = SimpleNamespace(
        id=101,
        user_id=7,
        job_type=JobType.SKILL_GENERATION.value,
        status=JobStatus.DONE.value,
        result=dict(draft_payload),
    )
    user_skills.create_skill.return_value = SimpleNamespace(id=501)
    await svc.confirm(
        actor,
        101,
        SimpleNamespace(
            skill_name="Docker Audit",
            description="Audit Dockerfiles",
            content="## Steps\n1. Check base image",
            domain_ids=[],
        ),
    )
    feedback_repo.record.assert_awaited_once()
    clean_kw = feedback_repo.record.await_args.kwargs
    assert clean_kw["outcome"] == "accepted_clean"
    assert clean_kw["grounded"] is True
    assert clean_kw["edit_distance_ratio"] == 0.0
    assert clean_kw["prompt_version"] == "1.0.0:abcdef123456"
    assert clean_kw["draft_snapshot"] is None

    # Case 2: edited accept
    feedback_repo.record.reset_mock()
    job_repo.get.return_value = SimpleNamespace(
        id=102,
        user_id=7,
        job_type=JobType.SKILL_GENERATION.value,
        status=JobStatus.DONE.value,
        result=dict(draft_payload),
    )
    user_skills.create_skill.return_value = SimpleNamespace(id=502)
    await svc.confirm(
        actor,
        102,
        SimpleNamespace(
            skill_name="Docker Security Audit",
            description="Audit Dockerfiles carefully",
            content="## Steps\n1. Pin digest\n2. Run non-root user",
            domain_ids=[],
        ),
    )
    edited_kw = feedback_repo.record.await_args.kwargs
    assert edited_kw["outcome"] == "accepted_edited"
    assert edited_kw["edit_distance_ratio"] > 0.0
    assert edited_kw["draft_snapshot"]["skill_name"] == "Docker Audit"
    assert edited_kw["final_snapshot"]["skill_name"] == "Docker Security Audit"

    prom = metrics_registry.render_prometheus()
    assert 'platform_skill_draft_outcomes_total{outcome="accepted_clean",grounded="true"} 1' in prom
    assert 'platform_skill_draft_outcomes_total{outcome="accepted_edited",grounded="true"} 1' in prom


@pytest.mark.asyncio
async def test_discard_records_feedback_and_is_idempotent():
    metrics_registry.reset()
    svc, job_repo, _, feedback_repo = _make_draft_service()
    actor = SimpleNamespace(id=7, is_admin=False)
    draft_payload = {
        "skill_name": "Temp Skill",
        "description": "Temp desc",
        "content": "Body",
        "grounded": False,
        "sources": [],
        "used_packs": [],
        "warnings": [],
        "prompt_version": "1.0.0:123456",
    }

    job_repo.get.return_value = SimpleNamespace(
        id=201,
        user_id=7,
        job_type=JobType.SKILL_GENERATION.value,
        status=JobStatus.DONE.value,
        result=dict(draft_payload),
    )
    res = await svc.discard(actor, 201)
    assert res == "discarded"
    job_repo.set_result.assert_awaited_once_with(201, {**draft_payload, DISCARDED_KEY: True})
    feedback_repo.record.assert_awaited_once()
    assert feedback_repo.record.await_args.kwargs["outcome"] == "discarded"

    # Second call with DISCARDED_KEY or CONFIRMED_KEY is a no-op
    feedback_repo.record.reset_mock()
    job_repo.set_result.reset_mock()
    job_repo.get.return_value = SimpleNamespace(
        id=201,
        user_id=7,
        job_type=JobType.SKILL_GENERATION.value,
        status=JobStatus.DONE.value,
        result={**draft_payload, CONFIRMED_KEY: 55},
    )
    assert await svc.discard(actor, 201) == "discarded"
    feedback_repo.record.assert_not_awaited()
    job_repo.set_result.assert_not_awaited()
