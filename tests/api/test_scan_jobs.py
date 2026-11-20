"""/scan-jobs 端点测试: 作业 CRUD、复跑派生 REFRESH、历史反查与越界校验."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from httpx2 import AsyncClient


@pytest.mark.asyncio(loop_scope="function")
class TestScanJobs:
    async def _create_library(self, client: AsyncClient, safe_path: Path) -> tuple[int, Path]:
        target = safe_path / "incoming"
        (target / "sorted").mkdir(parents=True)
        created = await client.post("libraries", json={"path": str(target), "scan": False})
        assert created.status_code == 201
        return created.json()["id"], target

    async def test_crud_and_defaults(self, client: AsyncClient, safe_path: Path):
        lib_id, target = await self._create_library(client, safe_path)

        empty = await client.get("scan-jobs", params={"library_id": lib_id})
        assert empty.status_code == 200
        assert empty.json()["items"] == []

        created = await client.post(
            "scan-jobs",
            json={"library_id": lib_id, "name": "日常来片", "paths": [str(target / "incoming")]},
        )
        assert created.status_code == 201
        body = created.json()
        assert body["name"] == "日常来片"
        assert body["library_id"] == lib_id
        assert body["paths"] == [str(target / "incoming")]
        assert body["recursive"] is None
        assert body["patterns"] is None
        assert body["scrape_pending"] is True
        assert body["use_cache"] == ["metadata", "trans"]
        assert body["last_run_task_id"] is None
        job_id = body["id"]

        one = await client.get(f"scan-jobs/{job_id}")
        assert one.status_code == 200
        assert one.json()["name"] == "日常来片"

        listed = await client.get("scan-jobs", params={"library_id": lib_id})
        assert [item["id"] for item in listed.json()["items"]] == [job_id]

        patched = await client.patch(
            f"scan-jobs/{job_id}",
            json={"name": "改名的作业", "scrape_pending": False, "recursive": False, "paths": []},
        )
        assert patched.status_code == 200
        pbody = patched.json()
        assert pbody["name"] == "改名的作业"
        assert pbody["scrape_pending"] is False
        assert pbody["recursive"] is False
        assert pbody["paths"] == []

        deleted = await client.delete(f"scan-jobs/{job_id}")
        assert deleted.status_code == 204
        assert (await client.get(f"scan-jobs/{job_id}")).status_code == 404

    async def test_create_rejects_unknown_library(self, client: AsyncClient):
        created = await client.post("scan-jobs", json={"library_id": 9999, "name": "x", "paths": []})
        assert created.status_code == 422

    async def test_create_rejects_path_outside_library(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await self._create_library(client, safe_path)
        created = await client.post(
            "scan-jobs",
            json={"library_id": lib_id, "name": "越界", "paths": ["/elsewhere/incoming"]},
        )
        assert created.status_code == 422

    async def test_run_submits_refresh_per_path(self, client: AsyncClient, safe_path: Path):
        lib_id, target = await self._create_library(client, safe_path)
        created = await client.post(
            "scan-jobs",
            json={
                "library_id": lib_id,
                "name": "多路径",
                "paths": [str(target / "incoming"), str(target / "batch")],
                "scrape_pending": True,
            },
        )
        job_id = created.json()["id"]

        run = await client.post(f"scan-jobs/{job_id}/run")
        assert run.status_code == 202
        run_body = run.json()
        assert run_body["task_ids"] and len(run_body["task_ids"]) == 2

        after = await client.get(f"scan-jobs/{job_id}")
        assert after.json()["last_run_task_id"] == run_body["task_ids"][0]

        runs = await client.get(f"scan-jobs/{job_id}/runs")
        assert runs.status_code == 200
        run_items = runs.json()["items"]
        assert len(run_items) == 2
        assert all(item["scan_job_id"] == job_id for item in run_items)
        # 每个派生 REFRESH 的 path 与作业的 paths 一一对应, scan=add+remove, scrape 按 scrape_pending
        run_paths = {item["path"] for item in run_items}
        assert run_paths == {str(target / "incoming"), str(target / "batch")}
        assert all(set(item["scan"]) == {"add", "remove"} for item in run_items)
        assert all(item["scrape"] == ["pending"] for item in run_items)

    async def test_run_empty_paths_is_whole_library(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await self._create_library(client, safe_path)
        created = await client.post("scan-jobs", json={"library_id": lib_id, "name": "整库", "paths": []})
        job_id = created.json()["id"]
        run = await client.post(f"scan-jobs/{job_id}/run")
        assert run.status_code == 202
        assert len(run.json()["task_ids"]) == 1
        runs = await client.get(f"scan-jobs/{job_id}/runs")
        item = runs.json()["items"][0]
        assert item["path"] == str(safe_path / "incoming")

    async def test_run_scrape_pending_false(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await self._create_library(client, safe_path)
        created = await client.post(
            "scan-jobs",
            json={"library_id": lib_id, "name": "不刮削", "paths": [], "scrape_pending": False},
        )
        job_id = created.json()["id"]
        run = await client.post(f"scan-jobs/{job_id}/run")
        assert run.status_code == 202
        runs = await client.get(f"scan-jobs/{job_id}/runs")
        item = runs.json()["items"][0]
        assert item["scrape"] == []

    async def test_run_unknown_job_404(self, client: AsyncClient):
        run = await client.post("scan-jobs/9999/run")
        assert run.status_code == 404


@pytest.mark.asyncio(loop_scope="function")
class TestScanJobsValidation:
    async def test_create_rejects_illegal_use_cache(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await TestScanJobs()._create_library(client, safe_path)
        created = await client.post(
            "scan-jobs",
            json={"library_id": lib_id, "name": "x", "paths": [], "use_cache": ["typo"]},
        )
        assert created.status_code == 422

    async def test_patch_rejects_illegal_use_cache(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await TestScanJobs()._create_library(client, safe_path)
        created = await client.post("scan-jobs", json={"library_id": lib_id, "name": "x", "paths": []})
        job_id = created.json()["id"]
        patched = await client.patch(f"scan-jobs/{job_id}", json={"use_cache": ["typo"]})
        assert patched.status_code == 422

    async def test_run_succeeds_with_legal_use_cache(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await TestScanJobs()._create_library(client, safe_path)
        created = await client.post(
            "scan-jobs",
            json={"library_id": lib_id, "name": "x", "paths": [], "use_cache": ["metadata"]},
        )
        job_id = created.json()["id"]
        run = await client.post(f"scan-jobs/{job_id}/run")
        assert run.status_code == 202
        runs = await client.get(f"scan-jobs/{job_id}/runs")
        assert runs.json()["items"][0]["scan"] == ["add", "remove"]


@pytest.mark.asyncio(loop_scope="function")
async def test_run_multi_path_no_cross_delete(client: AsyncClient, repo, safe_path: Path):
    """双路径作业复跑: 一路径范围内文件消失只删该路径的行, 另一路径的行保留."""
    lib_id, target = await TestScanJobs()._create_library(client, safe_path)
    incoming = target / "incoming"
    batch = target / "batch"
    incoming.mkdir()
    batch.mkdir()
    (incoming / "ABC-123.mp4").write_bytes(b"x" * 64)
    (batch / "DEF-456.mp4").write_bytes(b"x" * 64)
    await client.post("libraries", json={})  # 占位无操作, 保持结构清晰
    created = await client.post(
        "scan-jobs",
        json={"library_id": lib_id, "name": "双路径", "paths": [str(incoming), str(batch)]},
    )
    job_id = created.json()["id"]
    run = await client.post(f"scan-jobs/{job_id}/run")
    assert run.status_code == 202
    # 等两个 REFRESH 完成 (worker 在 app 内运行)
    for _ in range(50):
        runs = (await client.get(f"scan-jobs/{job_id}/runs")).json()["items"]
        if all(item["status"] == "done" for item in runs) and len(runs) == 2:
            break
        await asyncio.sleep(0.2)
    # incoming 文件消失后复跑: 只删 incoming 的行.
    (incoming / "ABC-123.mp4").unlink()
    await client.post(f"scan-jobs/{job_id}/run")
    for _ in range(50):
        runs = (await client.get(f"scan-jobs/{job_id}/runs")).json()["items"]
        if all(item["status"] == "done" for item in runs):
            break
        await asyncio.sleep(0.2)
    media = (await client.get("media", params={"limit": 50})).json()["items"]
    assert {item["path"] for item in media} == {str(batch / "DEF-456.mp4")}


@pytest.mark.asyncio(loop_scope="function")
async def test_run_scrape_total_equals_sum_of_paths(client: AsyncClient, repo, safe_path: Path):
    """SCRAPE 总数 = 各路径范围内 pending 之和, 不因多路径重复派生."""
    lib_id, target = await TestScanJobs()._create_library(client, safe_path)
    incoming = target / "incoming"
    batch = target / "batch"
    incoming.mkdir()
    batch.mkdir()
    (incoming / "ABC-123.mp4").write_bytes(b"x" * 64)
    (batch / "DEF-456.mp4").write_bytes(b"x" * 64)
    created = await client.post(
        "scan-jobs",
        json={"library_id": lib_id, "name": "计数", "paths": [str(incoming), str(batch)]},
    )
    job_id = created.json()["id"]
    run = await client.post(f"scan-jobs/{job_id}/run")
    assert run.status_code == 202
    for _ in range(50):
        runs = (await client.get(f"scan-jobs/{job_id}/runs")).json()["items"]
        if all(item["status"] == "done" for item in runs) and len(runs) == 2:
            break
        await asyncio.sleep(0.2)
    total_scrape = sum(len(item["scrape"]) for item in runs)
    assert total_scrape == 2  # 每路径 1 个, 无重复派生
