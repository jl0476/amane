"""ACTOR_MAPPING_SYNC: 拉取启用的映射数据源, 调和落库 (规格 §4)."""

import hashlib

import structlog

from ..actors.mapping import parse_and_merge_sources
from ..config import ActorMappingConfig
from ..db.models import ActorMappingSource
from ..library.actor_mapping import reconcile_actor_names
from ..net.http import WebClient
from .models import ActorMappingSyncNotice, ActorMappingSyncPayload, ActorMappingSyncResult
from .protocol import TaskHandler, TaskResult

logger = structlog.get_logger(__name__)


class ActorMappingSyncHandler(TaskHandler[ActorMappingSyncPayload, ActorMappingSyncResult]):
    """演员名映射双源自动同步; 无内置数据 (源无许可), 数据按实例配置拉取."""

    def __init__(self, repo, web_client: WebClient, actor_mapping_config: ActorMappingConfig):
        super().__init__(payload_t=ActorMappingSyncPayload, result_t=ActorMappingSyncResult)
        self._repo = repo
        self._web_client = web_client
        self._config = actor_mapping_config

    async def handle(self, payload: ActorMappingSyncPayload) -> TaskResult[ActorMappingSyncResult]:
        if not self._config.enabled:
            return TaskResult(
                True,
                result=ActorMappingSyncResult(notices=[ActorMappingSyncNotice(kind="disabled")]),
            )
        sources = await self._ensure_source_rows()
        if not sources:
            return TaskResult(
                True,
                result=ActorMappingSyncResult(notices=[ActorMappingSyncNotice(kind="no_enabled_sources")]),
            )

        texts: dict[str, str] = {}
        notices: list[ActorMappingSyncNotice] = []
        for name, source in sources.items():
            try:
                texts[name] = await self._web_client.get_text(source.url)
            except Exception as exc:
                logger.warning("actor mapping source fetch failed", source=name, error=str(exc))
                notices.append(ActorMappingSyncNotice(kind="fetch_failed", source=name, detail=str(exc)[:200]))

        if not texts:
            return TaskResult(False, result=ActorMappingSyncResult(notices=notices), error="全部映射数据源拉取失败")

        groups, parse_notices = parse_and_merge_sources(texts)
        notices.extend(
            ActorMappingSyncNotice(kind=n.kind.value, source=n.source, detail=n.detail) for n in parse_notices
        )
        await self.report_progress(0, max(len(groups), 1), "reconcile")

        stats = await self._reconcile(groups)

        for name, text in texts.items():
            source = sources[name]
            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            source.entries = sum(1 for g in groups if g.source == name)
            source.notices = [n.model_dump() for n in notices if n.source == name]
            await self._repo.mark_actor_mapping_synced(name, content_hash=content_hash, entries=source.entries)

        logger.info(
            "actor mapping sync done",
            groups=stats.groups,
            renamed=stats.actors_renamed,
            merged=stats.actors_merged,
            skipped_no_hit=stats.skipped_no_hit,
            skipped_ambiguous=stats.skipped_ambiguous,
            aliases_added=stats.aliases_added,
        )
        return TaskResult(
            True,
            result=ActorMappingSyncResult(
                groups=stats.groups,
                skipped_no_hit=stats.skipped_no_hit,
                skipped_ambiguous=stats.skipped_ambiguous,
                actors_renamed=stats.actors_renamed,
                aliases_added=stats.aliases_added,
                sources_synced=list(texts),
                notices=notices,
            ),
        )

    async def _ensure_source_rows(self) -> dict:
        """把配置里的源播种进状态表 (URL/开关随配置), 返回启用的源行."""
        config_by_name = {"jam": self._config.jam, "mdc": self._config.mdc}
        for name, source_config in config_by_name.items():
            existing = await self._repo.get_actor_mapping_source(name)
            if existing is None:
                await self._repo.upsert_actor_mapping_source(
                    ActorMappingSource(
                        name=name, url=source_config.url, enabled=source_config.enabled
                    )
                )
            elif existing.url != source_config.url or existing.enabled != source_config.enabled:
                existing.url = source_config.url
                existing.enabled = source_config.enabled
                await self._repo.upsert_actor_mapping_source(existing)
        return {s.name: s for s in await self._repo.list_actor_mapping_sources(enabled_only=True)}

    async def _reconcile(self, groups):
        async with self._repo._session() as session:
            stats = await reconcile_actor_names(session, groups)
            await session.commit()
            return stats
