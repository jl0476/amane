"""扫描作业的 API 模型."""

from datetime import datetime

from pydantic import BaseModel

from ...db.models import ScanJob
from ...handlers.models import CacheKind


class ScanJobCreateRequest(BaseModel):
    library_id: int
    name: str
    paths: list[str] = []
    """扫描范围目录列表 (库内子目录的绝对路径); 空 = 整库."""
    recursive: bool | None = None
    """覆盖库的 recursive; None = 沿用库设置."""
    patterns: list[str] | None = None
    """覆盖库的 patterns; None = 沿用库设置."""
    scrape_pending: bool = True
    use_cache: list[CacheKind] = [CacheKind.metadata, CacheKind.trans]


class ScanJobUpdateRequest(BaseModel):
    name: str | None = None
    paths: list[str] | None = None
    recursive: bool | None = None
    patterns: list[str] | None = None
    scrape_pending: bool | None = None
    use_cache: list[CacheKind] | None = None


class ScanJobResponse(BaseModel):
    id: int
    name: str
    library_id: int
    paths: list[str]
    recursive: bool | None
    patterns: list[str] | None
    scrape_pending: bool
    use_cache: list[str]
    last_run_task_id: int | None
    created_at: datetime
    updated_at: datetime | None


class ScanJobListResponse(BaseModel):
    items: list[ScanJobResponse]


class ScanJobRunResponse(BaseModel):
    task_ids: list[int]
    """本次复跑派生的 REFRESH 任务 id, 与作业的 paths 顺序对应."""


class ScanJobRunItem(BaseModel):
    """历次复跑的概要行; payload 只取面板与校验需要的字段."""

    id: int
    status: str
    created_at: str
    finished_at: str | None
    path: str | None = None
    scan: list[str] = []
    scrape: list[str] = []
    scan_job_id: int | None = None
    added: int | None = None
    removed: int | None = None
    error: str | None = None


class ScanJobRunsResponse(BaseModel):
    items: list[ScanJobRunItem]
    """历次复跑的概要行, 新的在前."""


def to_job_response(job: ScanJob) -> ScanJobResponse:
    assert job.id is not None  # 落库后的行必有 id
    return ScanJobResponse(
        id=job.id,
        name=job.name,
        library_id=job.library_id,
        paths=job.paths,
        recursive=job.recursive,
        patterns=job.patterns,
        scrape_pending=job.scrape_pending,
        use_cache=job.use_cache,
        last_run_task_id=job.last_run_task_id,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )
