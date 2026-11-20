"""ScanJob 仓储操作."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlmodel import col, select

from ...utils.path import is_descendant
from ..models import Library, ScanJob, Task, TaskType
from .base import RepositoryMixinBase

if TYPE_CHECKING:
    from collections.abc import Sequence


def _validate_job_paths(paths: Sequence[str], library: Library) -> list[str]:
    """作业范围路径校验: 必须是库根下的子目录; 空列表 = 整库."""
    library_root = Path(library.path)
    out: list[str] = []
    for raw in paths:
        stripped = raw.strip()
        if not stripped:
            continue
        candidate = Path(stripped)
        if not is_descendant(candidate, library_root):
            raise ValueError(f"扫描范围必须是库 {library.path} 的子目录: {stripped}")
        out.append(str(candidate))
    return list(dict.fromkeys(out))


class ScanJobRepoMixin(RepositoryMixinBase):
    """ScanJob 的增删改查; 作业不是任务类型, 复跑经 REFRESH 任务承载."""

    async def _validated_paths(self, paths: list[str], library_id: int) -> list[str]:
        """按库根校验范围路径; create 与 update 共用."""
        library = await self.get_library(library_id)
        if library is None:
            raise ValueError(f"媒体库 {library_id} 不存在")
        return _validate_job_paths(paths, library)

    async def create_scan_job(
        self,
        *,
        library_id: int,
        name: str,
        paths: Sequence[str],
        recursive: bool | None = None,
        patterns: list[str] | None = None,
        scrape_pending: bool = True,
        use_cache: list[str] | None = None,
    ) -> ScanJob:
        validated = await self._validated_paths(list(paths), library_id)
        async with self._session() as session:
            job = ScanJob(
                name=name,
                library_id=library_id,
                paths=validated,
                recursive=recursive,
                patterns=list(patterns) if patterns is not None else None,
                scrape_pending=scrape_pending,
                use_cache=list(use_cache) if use_cache is not None else ["metadata", "trans"],
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job

    async def get_scan_job(self, scan_job_id: int) -> ScanJob | None:
        async with self._session() as session:
            return await session.get(ScanJob, scan_job_id)

    async def list_scan_jobs(self, library_id: int) -> list[ScanJob]:
        async with self._session() as session:
            stmt = select(ScanJob).where(ScanJob.library_id == library_id).order_by(col(ScanJob.id))
            result = await session.exec(stmt)
            return list(result.all())

    async def update_scan_job(self, scan_job_id: int, **updates: object) -> ScanJob | None:
        async with self._session() as session:
            job = await session.get(ScanJob, scan_job_id)
            if job is None:
                return None
            if "name" in updates and updates["name"] is not None:
                job.name = str(updates["name"])
            if "paths" in updates:
                raw_paths = updates["paths"]
                job.paths = await self._validated_paths(
                    [str(p) for p in raw_paths] if isinstance(raw_paths, list) else [],
                    job.library_id,
                )
            if "recursive" in updates:
                job.recursive = updates["recursive"] if isinstance(updates["recursive"], bool) else None
            if "patterns" in updates:
                value = updates["patterns"]
                job.patterns = [str(p) for p in value] if isinstance(value, list) else None
            if "scrape_pending" in updates:
                job.scrape_pending = bool(updates["scrape_pending"])
            if "use_cache" in updates:
                value = updates["use_cache"]
                job.use_cache = [str(c) for c in value] if isinstance(value, list) else ["metadata", "trans"]
            job.updated_at = datetime.now(UTC)
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job

    async def delete_scan_job(self, scan_job_id: int) -> bool:
        async with self._session() as session:
            job = await session.get(ScanJob, scan_job_id)
            if job is None:
                return False
            await session.delete(job)
            await session.commit()
            return True

    async def set_scan_job_last_run(self, scan_job_id: int, task_id: int) -> None:
        async with self._session() as session:
            job = await session.get(ScanJob, scan_job_id)
            if job is None:
                return
            job.last_run_task_id = task_id
            job.updated_at = datetime.now(UTC)
            session.add(job)
            await session.commit()

    async def list_scan_job_runs(self, scan_job_id: int) -> list[Task]:
        """该作业历次复跑产生的 REFRESH 任务 (按 payload 的 scan_job_id 反查, 新的在前).

        REFRESH 的 payload 是作业与任务之间唯一的关联; 任务量大时按 id 降序截断扫描,
        命中即停的上界由调用频率决定, 500 条覆盖常规复跑历史.
        """
        async with self._session() as session:
            stmt = select(Task).where(Task.type == TaskType.REFRESH).order_by(col(Task.id).desc()).limit(500)
            result = await session.exec(stmt)
            return [task for task in result.all() if (task.payload or {}).get("scan_job_id") == scan_job_id]
