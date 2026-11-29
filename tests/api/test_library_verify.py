"""GET /libraries/{id}/verify: 库级产物巡检端点测试.

验收面: 健康库空问题、缺图与孤儿目录各就各位、登记路径缺失报 db_path_missing、
库不存在 404、只读 (响应与后续巡检结果一致).
"""

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.helpers import finish_task

if TYPE_CHECKING:
    from httpx2 import AsyncClient

    from amane.db.repository import Repository

_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
_NFO = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <poster>a-poster.jpg</poster>
  <cover>a-thumb.jpg</cover>
  <fanart>a-fanart.jpg</fanart>
</movie>
"""


def _organized_dir(root: Path, name: str, *, with_video: bool = True, full_images: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    if with_video:
        (d / "a.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 16)
    (d / "a.nfo").write_text(_NFO, encoding="utf-8")
    (d / "a-poster.jpg").write_bytes(_JPEG)
    if full_images:
        (d / "a-thumb.jpg").write_bytes(_JPEG)
        (d / "a-fanart.jpg").write_bytes(_JPEG)
    return d


@pytest.mark.asyncio(loop_scope="function")
async def test_verify_healthy_library_is_empty(
    client: AsyncClient, repo: Repository, safe_path: Path
) -> None:
    root = safe_path / "lib"
    root.mkdir()
    d = _organized_dir(root, "JAV_output", with_video=False)
    (d / "a.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom")
    created = await client.post("libraries", json={"path": str(root), "scan": False})
    lib_id = created.json()["id"]
    await repo.create_media_file(library_id=lib_id, path=str(d / "a.mp4"))

    resp = await client.get(f"libraries/{lib_id}/verify")
    assert resp.status_code == 200
    body = resp.json()
    assert body["issues"] == []
    assert body["scanned_dirs"] >= 1


@pytest.mark.asyncio(loop_scope="function")
async def test_verify_reports_missing_image_and_orphan(
    client: AsyncClient, repo: Repository, safe_path: Path
) -> None:
    root = safe_path / "lib"
    root.mkdir()
    incomplete = _organized_dir(root / "JAV_output", "incomplete", full_images=False)
    _organized_dir(root / "JAV_output", "orphan", with_video=False)
    created = await client.post("libraries", json={"path": str(root), "scan": False})
    lib_id = created.json()["id"]
    await repo.create_media_file(library_id=lib_id, path=str(incomplete / "a.mp4"))

    resp = await client.get(f"libraries/{lib_id}/verify")
    assert resp.status_code == 200
    body = resp.json()
    kinds = sorted(issue["kind"] for issue in body["issues"])
    # incomplete: NFO 引用的 cover / fanart 缺失; orphan: 有图无视频且不在登记目录
    assert kinds.count("nfo_ref_missing") == 2
    assert kinds.count("orphan_dir") == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_verify_reports_missing_registered_path(
    client: AsyncClient, repo: Repository, safe_path: Path
) -> None:
    root = safe_path / "lib"
    root.mkdir()
    created = await client.post("libraries", json={"path": str(root), "scan": False})
    lib_id = created.json()["id"]
    await repo.create_media_file(library_id=lib_id, path=str(root / "gone.mp4"))

    resp = await client.get(f"libraries/{lib_id}/verify")
    assert resp.status_code == 200
    issues = resp.json()["issues"]
    assert [i["kind"] for i in issues] == ["db_path_missing"]
    assert issues[0]["path"] == str(root / "gone.mp4")


@pytest.mark.asyncio(loop_scope="function")
async def test_verify_unknown_library_404(client: AsyncClient) -> None:
    resp = await client.get("libraries/4242/verify")
    assert resp.status_code == 404


@pytest.mark.asyncio(loop_scope="function")
async def test_task_verify_scoped_to_organized_dirs(
    client: AsyncClient, repo: Repository, safe_path: Path
) -> None:
    """任务域巡检: 只扫任务 result.organized_dirs 里的目录; 健康目录返回空问题."""
    root = safe_path / "lib"
    root.mkdir()
    d = root / "JAV_output" / "mov"
    d.mkdir(parents=True)
    (d / "a.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom")
    (d / "a.nfo").write_text(_NFO, encoding="utf-8")
    for suffix in ("-poster.jpg", "-thumb.jpg", "-fanart.jpg"):
        (d / f"a{suffix}").write_bytes(_JPEG)
    created = await client.post("libraries", json={"path": str(root), "scan": False})
    lib_id = created.json()["id"]
    await repo.create_media_file(library_id=lib_id, path=str(d / "a.mp4"))
    submitted = await client.post(
        "tasks", json={"type": "organize", "library_id": lib_id, "path": str(root)}
    )
    task_id = submitted.json()["id"]

    result = {
        "type": "organize",
        "organized": 1,
        "skipped": 0,
        "conflicted": 0,
        "failed": 0,
        "pruned_dirs": 0,
        "conflicts": [],
        "overwritten": 0,
        "verify_issues": [],
        "organized_dirs": [str(d)],
    }
    await finish_task(repo, task_id, result)

    resp = await client.get(f"tasks/{task_id}/verify")
    assert resp.status_code == 200
    body = resp.json()
    assert body["scanned_dirs"] == 1
    assert body["issues"] == []


@pytest.mark.asyncio(loop_scope="function")
async def test_task_verify_rejects_non_organize(
    client: AsyncClient, repo: Repository, safe_path: Path
) -> None:
    """非整理任务 (无 organized_dirs) → 422."""
    root = safe_path / "lib2"
    root.mkdir()
    created = await client.post("libraries", json={"path": str(root), "scan": False})
    lib_id = created.json()["id"]
    submitted = await client.post(
        "tasks", json={"type": "refresh", "library_id": lib_id, "path": str(root), "scan": ["add"]}
    )
    task_id = submitted.json()["id"]

    resp = await client.get(f"tasks/{task_id}/verify")
    assert resp.status_code == 422
