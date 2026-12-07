from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.skill_draft_feedback import SkillDraftFeedback


class SkillDraftFeedbackRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def record(
        self,
        *,
        user_id: int,
        outcome: str,
        grounded: bool,
        job_id: int | None = None,
        skill_id: int | None = None,
        prompt_version: str | None = None,
        edit_distance_ratio: float | None = None,
        draft_snapshot: dict | None = None,
        final_snapshot: dict | None = None,
    ) -> SkillDraftFeedback:
        entry = SkillDraftFeedback(
            job_id=job_id,
            user_id=user_id,
            skill_id=skill_id,
            outcome=outcome,
            grounded=grounded,
            prompt_version=prompt_version,
            edit_distance_ratio=edit_distance_ratio,
            draft_snapshot=draft_snapshot,
            final_snapshot=final_snapshot,
        )
        self.session.add(entry)
        await self.session.flush()
        return entry
