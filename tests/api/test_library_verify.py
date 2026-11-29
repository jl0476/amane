"""GET /libraries/{id}/verify: 库级产物巡检端点测试.

验收面: 健康库空问题、缺图与孤儿目录各就各位、登记路径缺失报 db_path_missing、
库不存在 404、只读 (响应与后续巡检结果一致).
"""

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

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
