from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.db.enums.user_role import UserRole
from src.services.agent_profile_service import AgentProfileService
from src.services.errors import ConflictError, ForbiddenError, NotFoundError


def _user(user_id: int, role: UserRole = UserRole.USER):
    return SimpleNamespace(
        id=user_id,
        role=role,
        is_admin=role in (UserRole.ADMIN, UserRole.SUPER_ADMIN),
    )


def _profile(agent_id: int, owner_id: int | None = None, is_neutral: bool = False):
    return SimpleNamespace(
        id=agent_id,
        agent_name=f"agent-{agent_id}",
        description="desc",
        owner_id=owner_id,
        is_neutral=is_neutral,
        skills=[],
        tools=[],
    )


def _make_service():
    agent_repo = AsyncMock()
    skill_repo = AsyncMock()
    tool_repo = AsyncMock()
    service = AgentProfileService(agent_repo, skill_repo, tool_repo)
    return service, agent_repo, skill_repo, tool_repo


@pytest.mark.asyncio
async def test_regular_user_creates_private_profile_scoped_to_self():
    service, agent_repo, skill_repo, tool_repo = _make_service()
    actor = _user(10, UserRole.USER)
    created = _profile(1, owner_id=10)
    agent_repo.admin_get_by_name.return_value = None
    agent_repo.create.return_value = created
    agent_repo.admin_get_by_id.return_value = created
    skill_repo.get_visible_many.return_value = []
    tool_repo.get_visible_many.return_value = []

    res = await service.create_profile(actor, "My Private Agent", "Only mine", [], [])

    assert res.owner_id == 10
    agent_repo.create.assert_awaited_once_with(
        agent_name="My Private Agent",
        description="Only mine",
        is_neutral=False,
        owner_id=10,
    )


@pytest.mark.asyncio
async def test_regular_user_cannot_create_global_profile():
    service, _, _, _ = _make_service()
    actor = _user(10, UserRole.USER)

    with pytest.raises(ForbiddenError):
        await service.create_profile(actor, "Global", "No", [], [], is_global=True)


@pytest.mark.asyncio
async def test_list_profiles_passes_viewer_id():
    service, agent_repo, _, _ = _make_service()
    actor = _user(42, UserRole.USER)
    agent_repo.list_active.return_value = []

    await service.list_profiles(actor, limit=50, offset=0)

    agent_repo.list_active.assert_awaited_once_with(limit=50, offset=0, viewer_id=42)


@pytest.mark.asyncio
async def test_owner_can_delete_unreferenced_private_profile():
    service, agent_repo, _, _ = _make_service()
    actor = _user(10, UserRole.USER)
    prof = _profile(5, owner_id=10)
    agent_repo.admin_get_by_id.return_value = prof
    agent_repo.has_references.return_value = False

    await service.delete_profile(actor, 5)

    agent_repo.delete.assert_awaited_once_with(prof)
    agent_repo.archive.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_archives_when_profile_has_bundle_references():
    service, agent_repo, _, _ = _make_service()
    actor = _user(10, UserRole.USER)
    prof = _profile(5, owner_id=10)
    agent_repo.admin_get_by_id.return_value = prof
    agent_repo.has_references.return_value = True

    await service.delete_profile(actor, 5)

    agent_repo.archive.assert_awaited_once_with(prof)
    agent_repo.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_owner_cannot_delete_another_users_profile():
    service, agent_repo, _, _ = _make_service()
    other = _user(99, UserRole.USER)
    prof = _profile(5, owner_id=10)
    agent_repo.admin_get_by_id.return_value = prof

    with pytest.raises(NotFoundError):
        await service.delete_profile(other, 5)


@pytest.mark.asyncio
async def test_neutral_profile_cannot_be_deleted_even_by_admin():
    service, agent_repo, _, _ = _make_service()
    admin = _user(1, UserRole.ADMIN)
    prof = _profile(1, owner_id=None, is_neutral=True)
    agent_repo.admin_get_by_id.return_value = prof

    with pytest.raises(ConflictError):
        await service.delete_profile(admin, 1)
