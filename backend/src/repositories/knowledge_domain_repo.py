from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.db.models.knowledge_domains import KnowledgeDomain
from src.repositories.base_repo import BaseRepository


class KnowledgeDomainRepository(BaseRepository[KnowledgeDomain]):

    def __init__(self, session: AsyncSession):
        super().__init__(session, KnowledgeDomain)

    @staticmethod
    def _children_tree():
        # DomainRead serializes children recursively. Load the tree while the
        # async session is active so Pydantic never triggers implicit IO.
        return selectinload(KnowledgeDomain.children, recursion_depth=10)

    async def get_by_id(self, entity_id: int) -> KnowledgeDomain | None:
        result = await self.session.execute(
            select(KnowledgeDomain)
            .options(self._children_tree())
            .where(KnowledgeDomain.id == entity_id)
        )
        return result.scalar_one_or_none()

    async def get_all(self, limit: int = 100, offset: int = 0) -> Sequence[KnowledgeDomain]:
        result = await self.session.execute(
            select(KnowledgeDomain)
            .options(self._children_tree())
            .limit(limit)
            .offset(offset)
        )
        return result.scalars().all()
        
    async def create(self, **kwargs):
        obj = KnowledgeDomain(**kwargs)
        self.session.add(obj)
        await self.session.flush()
        
        result = await self.session.execute(
            select(KnowledgeDomain)
            .options(self._children_tree())
            .where(KnowledgeDomain.id == obj.id)
        )
        return result.scalar_one()
    
    async def get_by_slug(self, slug: str) -> Optional[KnowledgeDomain]:
        result = await self.session.execute(
            select(KnowledgeDomain)
            .options(self._children_tree())
            .where(KnowledgeDomain.slug == slug)
        )
        return result.scalar_one_or_none()

    async def get_root_domains(self) -> list[KnowledgeDomain]:
        result = await self.session.execute(
            select(KnowledgeDomain)
            .options(self._children_tree())
            .where(KnowledgeDomain.parent_domain_id.is_(None))
        )
        return list(result.scalars().all())
