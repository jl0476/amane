"""演员名映射数据源的同步状态仓储."""

from datetime import UTC, datetime

from sqlmodel import select

from ..models import ActorMappingSource
from .base import RepositoryMixinBase


class ActorMappingRepoMixin(RepositoryMixinBase):
    async def list_actor_mapping_sources(self, *, enabled_only: bool = False) -> list[ActorMappingSource]:
        async with self._session() as session:
            stmt = select(ActorMappingSource)
            if enabled_only:
                stmt = stmt.where(ActorMappingSource.enabled is True)  # noqa: E712
            result = await session.exec(stmt)
            return list(result.all())

    async def get_actor_mapping_source(self, name: str) -> ActorMappingSource | None:
        async with self._session() as session:
            return await session.get(ActorMappingSource, name)

    async def upsert_actor_mapping_source(self, source: ActorMappingSource) -> None:
        async with self._session() as session:
            existing = await session.get(ActorMappingSource, source.name)
            if existing is None:
                session.add(source)
            else:
                existing.url = source.url
                existing.enabled = source.enabled
                existing.last_synced_at = source.last_synced_at
                existing.content_hash = source.content_hash
                existing.entries = source.entries
                existing.notices = source.notices
            await session.commit()

    async def mark_actor_mapping_synced(self, name: str, *, content_hash: str, entries: int) -> None:
        async with self._session() as session:
            source = await session.get(ActorMappingSource, name)
            if source is None:
                return
            source.last_synced_at = datetime.now(UTC)
            source.content_hash = content_hash
            source.entries = entries
            await session.commit()
