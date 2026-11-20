"""/scan-jobs 端点测试: 作业 CRUD、复跑派生 REFRESH、历史反查与越界校验."""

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
        assert all(item["type"] == "refresh" for item in run_items)
        assert all(item["payload"]["scan_job_id"] == job_id for item in run_items)
        # 每个派生 REFRESH 的 path 与作业的 paths 一一对应, scan=add+remove, scrape 按 scrape_pending
        run_paths = {item["payload"]["path"] for item in run_items}
        assert run_paths == {str(target / "incoming"), str(target / "batch")}
        assert all(set(item["payload"]["scan"]) == {"add", "remove"} for item in run_items)
        assert all(item["payload"]["scrape"] == ["pending"] for item in run_items)

    async def test_run_empty_paths_is_whole_library(self, client: AsyncClient, safe_path: Path):
        lib_id, _ = await self._create_library(client, safe_path)
        created = await client.post("scan-jobs", json={"library_id": lib_id, "name": "整库", "paths": []})
        job_id = created.json()["id"]
        run = await client.post(f"scan-jobs/{job_id}/run")
        assert run.status_code == 202
        assert len(run.json()["task_ids"]) == 1
        runs = await client.get(f"scan-jobs/{job_id}/runs")
        item = runs.json()["items"][0]
        assert item["payload"]["path"] == str(safe_path / "incoming")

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
        assert item["payload"]["scrape"] == []

    async def test_run_unknown_job_404(self, client: AsyncClient):
        run = await client.post("scan-jobs/9999/run")
        assert run.status_code == 404
