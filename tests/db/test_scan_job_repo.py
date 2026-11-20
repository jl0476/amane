"""ScanJob 仓储: 增删改查、路径校验与默认值."""

from pathlib import Path

import pytest

from amane.db.repository import Repository


@pytest.mark.asyncio(loop_scope="function")
class TestScanJobRepo:
    async def test_create_and_get(self, repo: Repository, tmp_path: Path):
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        job = await repo.create_scan_job(
            library_id=lib.id,
            name="日常来片",
            paths=[str(tmp_path / "incoming")],
        )
        assert job.id is not None
        assert job.recursive is None
        assert job.patterns is None
        assert job.scrape_pending is True
        assert job.use_cache == ["metadata", "trans"]

        fetched = await repo.get_scan_job(job.id)
        assert fetched is not None
        assert fetched.name == "日常来片"
        assert fetched.library_id == lib.id
        assert fetched.paths == [str(tmp_path / "incoming")]

    async def test_create_with_overrides(self, repo: Repository, tmp_path: Path):
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        job = await repo.create_scan_job(
            library_id=lib.id,
            name="手动参数",
            paths=[],
            recursive=False,
            patterns=["*.mp4"],
            scrape_pending=False,
            use_cache=["metadata"],
        )
        assert job.recursive is False
        assert job.patterns == ["*.mp4"]
        assert job.scrape_pending is False
        assert job.use_cache == ["metadata"]

    async def test_create_rejects_path_outside_library(self, repo: Repository, tmp_path: Path):
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        with pytest.raises(ValueError, match="子目录"):
            await repo.create_scan_job(library_id=lib.id, name="越界", paths=["/elsewhere/incoming"])

    async def test_list_by_library(self, repo: Repository, tmp_path: Path):
        lib_a = await repo.create_library(name="a", path=str(tmp_path / "a"))
        lib_b = await repo.create_library(name="b", path=str(tmp_path / "b"))
        assert lib_a.id is not None and lib_b.id is not None
        await repo.create_scan_job(library_id=lib_a.id, name="a1", paths=[])
        await repo.create_scan_job(library_id=lib_a.id, name="a2", paths=[])
        await repo.create_scan_job(library_id=lib_b.id, name="b1", paths=[])
        jobs_a = await repo.list_scan_jobs(library_id=lib_a.id)
        assert [job.name for job in jobs_a] == ["a1", "a2"]

    async def test_update_scan_job(self, repo: Repository, tmp_path: Path):
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        job = await repo.create_scan_job(library_id=lib.id, name="旧名", paths=[])
        assert job.id is not None
        updated = await repo.update_scan_job(job.id, name="新名", scrape_pending=False)
        assert updated is not None
        assert updated.name == "新名"
        assert updated.scrape_pending is False
        assert updated.paths == []

    async def test_delete_scan_job(self, repo: Repository, tmp_path: Path):
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        job = await repo.create_scan_job(library_id=lib.id, name="待删", paths=[])
        assert job.id is not None
        assert await repo.delete_scan_job(job.id) is True
        assert await repo.get_scan_job(job.id) is None
        assert await repo.delete_scan_job(job.id) is False


@pytest.mark.asyncio(loop_scope="function")
async def test_delete_library_cascades_scan_jobs(repo: Repository, tmp_path: Path):
    """删库级联删作业: FK 未开 ON DELETE CASCADE, 应用层级联须覆盖 scan_jobs."""
    lib = await repo.create_library(name="t", path=str(tmp_path))
    assert lib.id is not None
    job = await repo.create_scan_job(library_id=lib.id, name="j", paths=[str(tmp_path / "incoming")])
    assert job.id is not None

    removed = await repo.delete_library(lib.id)
    assert removed == 0
    assert await repo.get_scan_job(job.id) is None
    assert await repo.get_library(lib.id) is None
