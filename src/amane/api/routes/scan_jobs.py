"""扫描作业端点: 作业 CRUD 与复跑.

复跑为作业的每个 path 提交一个 REFRESH (payload 携带 `scan_job_id` 供历史反查),
作业本身不是任务类型. 扫描范围、过滤规则与排除目录都取自所属库.
"""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, HTTPException, Response

from ...db.models import MediaFileStatus, TaskType
from ...handlers.models import CacheKind, RefreshPayload, ScanMode
from ..deps import RepoDep, RuntimeDep
from ..models.scan_jobs import (
    ScanJobCreateRequest,
    ScanJobListResponse,
    ScanJobResponse,
    ScanJobRunItem,
    ScanJobRunResponse,
    ScanJobRunsResponse,
    ScanJobUpdateRequest,
    to_job_response,
)


def _parse_use_cache(values: list[str]) -> set[CacheKind]:
    """把作业里存的缓存种类还原为枚举; 非法值 (历史脏数据) 归为空集即全部强制刷新, 不抛 500."""
    out: set[CacheKind] = set()
    for kind in values:
        with contextlib.suppress(ValueError):
            out.add(CacheKind(kind))
    return out


router = APIRouter(prefix="/scan-jobs", tags=["scan-jobs"])


@router.get("")
async def list_scan_jobs(library_id: int, repo: RepoDep) -> ScanJobListResponse:
    jobs = await repo.list_scan_jobs(library_id)
    return ScanJobListResponse(items=[to_job_response(job) for job in jobs])


@router.post("", status_code=201)
async def create_scan_job(req: ScanJobCreateRequest, repo: RepoDep) -> ScanJobResponse:
    try:
        job = await repo.create_scan_job(
            library_id=req.library_id,
            name=req.name,
            paths=req.paths,
            recursive=req.recursive,
            patterns=req.patterns,
            scrape_pending=req.scrape_pending,
            use_cache=[str(kind) for kind in req.use_cache],
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    assert job.id is not None
    return to_job_response(job)


@router.get("/{scan_job_id}")
async def get_scan_job(scan_job_id: int, repo: RepoDep) -> ScanJobResponse:
    job = await repo.get_scan_job(scan_job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"扫描作业 {scan_job_id} 不存在")
    return to_job_response(job)


@router.patch("/{scan_job_id}")
async def update_scan_job(scan_job_id: int, req: ScanJobUpdateRequest, repo: RepoDep) -> ScanJobResponse:
    updates = req.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=422, detail="更新体为空: 至少给出一个要修改的字段")
    try:
        job = await repo.update_scan_job(scan_job_id, **updates)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=404, detail=f"扫描作业 {scan_job_id} 不存在")
    return to_job_response(job)


@router.delete("/{scan_job_id}", status_code=204)
async def delete_scan_job(scan_job_id: int, repo: RepoDep) -> Response:
    deleted = await repo.delete_scan_job(scan_job_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"扫描作业 {scan_job_id} 不存在")
    return Response(status_code=204)


@router.post("/{scan_job_id}/run", status_code=202)
async def run_scan_job(scan_job_id: int, repo: RepoDep, runtime: RuntimeDep) -> ScanJobRunResponse:
    """复跑: 为作业的每个 path 提交一个 REFRESH (add+remove), 返回派生的任务 id."""
    job = await repo.get_scan_job(scan_job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"扫描作业 {scan_job_id} 不存在")
    assert job.id is not None

    library = await repo.get_library(job.library_id)
    if library is None:
        raise HTTPException(status_code=404, detail=f"媒体库 {job.library_id} 不存在")
    if not job.paths:
        # 空 = 整库: 路径即库根.
        paths: list[str] = [str(library.path)]
    else:
        paths = list(job.paths)

    scrape: set[MediaFileStatus] = {MediaFileStatus.PENDING} if job.scrape_pending else set()
    task_ids: list[int] = []
    for path in paths:
        payload = RefreshPayload(
            library_id=job.library_id,
            path=path,
            recursive=job.recursive,
            patterns=job.patterns,
            scan={ScanMode.add, ScanMode.remove},
            scrape=scrape,
            use_cache=_parse_use_cache(job.use_cache),
            scan_job_id=job.id,
        )
        await payload.resolve(repo)
        task = await repo.create_task(TaskType.REFRESH, payload)
        assert task.id is not None  # create_task 返回已落库行
        task_ids.append(task.id)

    await repo.set_scan_job_last_run(job.id, task_ids[0])
    return ScanJobRunResponse(task_ids=task_ids)


@router.get("/{scan_job_id}/runs")
async def list_scan_job_runs(scan_job_id: int, repo: RepoDep) -> ScanJobRunsResponse:
    job = await repo.get_scan_job(scan_job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"扫描作业 {scan_job_id} 不存在")
    tasks = await repo.list_scan_job_runs(scan_job_id)
    items: list[ScanJobRunItem] = []
    for task in tasks:
        assert task.id is not None  # 查询返回的落库行
        payload = task.payload or {}
        result = task.result or {}
        items.append(
            ScanJobRunItem(
                id=task.id,
                status=str(task.status),
                created_at=task.created_at.isoformat(),
                finished_at=task.finished_at.isoformat() if task.finished_at else None,
                path=payload.get("path"),
                scan=sorted(payload.get("scan") or []),
                scrape=sorted(payload.get("scrape") or []),
                scan_job_id=payload.get("scan_job_id"),
                added=result.get("added"),
                removed=result.get("removed"),
                error=task.error,
            )
        )
    return ScanJobRunsResponse(items=items)
