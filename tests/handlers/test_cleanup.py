"""CLEANUP handler - 悬空 MediaFile 索引 / 未引用 Resource 回收 / 占位图修复; 不删 Metadata."""

import asyncio
import io
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from amane.db.models import FacetKind, MediaFileStatus
from amane.db.repository import Repository
from amane.enums import MetadataField
from amane.handlers import CleanupHandler, CleanupPayload
from amane.media import ResourceStore
from amane.media.resource_store import RESOURCE_URL_PREFIX

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest_asyncio.fixture
async def cleanup_env(tmp_path: Path) -> AsyncGenerator[tuple[Repository, ResourceStore, Path]]:
    """Repo 与 ResourceStore 共用同一 engine (与生产一致)."""
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

    repo = Repository(engine)
    store = ResourceStore(engine=engine, base_dir=tmp_path / "resources")
    yield repo, store, tmp_path
    await engine.dispose()


async def _seed_resource(store: ResourceStore, url: str) -> None:
    async def producer(dest: Path) -> bool:
        Image.new("RGB", (100, 100), "blue").save(dest)
        return True

    # acquire_derived 可在无 HTTP 下写入任意 locator; 用 crop 造外部图等价记录较重,
    # 这里直接用 derived locator 模拟已下载资源文件.
    res = await store.acquire_derived(url, "crop", "seed", producer)
    assert res is not None


@pytest.mark.asyncio
async def test_removes_missing_media_files_keeps_metadata(cleanup_env):
    repo, store, tmp_path = cleanup_env
    lib = await repo.create_library(name="L", path=str(tmp_path / "lib"))
    assert lib.id is not None

    meta = await repo.upsert_metadata(number="ABC-001", title="t")
    assert meta.id is not None

    ghost = tmp_path / "gone.mp4"
    mf = await repo.create_media_file(
        lib.id,
        path=str(ghost),
        number="ABC-001",
        status=MediaFileStatus.SCRAPED,
        metadata_id=meta.id,
    )
    assert mf.id is not None
    assert not ghost.exists()

    handler = CleanupHandler(repo, store)
    result = await handler.handle(CleanupPayload(remove_missing_files=True, remove_unreferenced_resources=False))
    assert result.success
    assert result.result is not None
    assert result.result.files_removed == 1
    assert await repo.get_media_file(mf.id) is None
    assert await repo.get_metadata(meta.id) is not None


@pytest.mark.asyncio
async def test_missing_file_exists_does_not_block_event_loop(cleanup_env, monkeypatch):
    """exists 在线程池: 库路径在 FUSE 上时 CLEANUP 不能阻塞事件循环."""
    repo, store, tmp_path = cleanup_env
    lib = await repo.create_library(name="L", path=str(tmp_path / "lib"))
    assert lib.id is not None
    ghost = tmp_path / "gone.mp4"
    await repo.create_media_file(lib.id, path=str(ghost))

    order: list[str] = []
    real_exists = Path.exists

    def slow_exists(self, *args, **kwargs):
        order.append("exists_start")
        time.sleep(0.2)
        order.append("exists_end")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", slow_exists)

    async def marker() -> None:
        await asyncio.sleep(0.05)
        order.append("marker")

    handler = CleanupHandler(repo, store)
    result, _ = await asyncio.gather(
        handler.handle(CleanupPayload(remove_missing_files=True, remove_unreferenced_resources=False)), marker()
    )
    assert result.success
    assert "marker" in order
    assert order.index("marker") < order.index("exists_end")


@pytest.mark.asyncio
async def test_does_not_delete_metadata_without_media_files(cleanup_env):
    repo, store, _tmp = cleanup_env
    meta = await repo.upsert_metadata(number="XYZ-9", title="solo")
    assert meta.id is not None

    handler = CleanupHandler(repo, store)
    result = await handler.handle(CleanupPayload())
    assert result.success
    assert await repo.get_metadata(meta.id) is not None


@pytest.mark.asyncio
async def test_purges_unreferenced_resources(cleanup_env):
    repo, store, _tmp = cleanup_env

    async def producer(dest: Path) -> bool:
        Image.new("RGB", (100, 100), "blue").save(dest)
        return True

    keep = await store.acquire_derived("https://cdn.example/a.jpg", "crop", "keep", producer)
    drop = await store.acquire_derived("https://cdn.example/b.jpg", "crop", "drop", producer)
    assert keep is not None and drop is not None
    drop_path = store.full_path(drop)

    await repo.upsert_metadata(
        number="KEEP-1",
        thumb_urls=[keep.url],
        poster_urls=[f"{RESOURCE_URL_PREFIX}/{ResourceStore.url_hash(keep.url)}"],
    )

    handler = CleanupHandler(repo, store)
    result = await handler.handle(CleanupPayload(remove_missing_files=False, remove_unreferenced_resources=True))
    assert result.success
    assert result.result is not None
    assert result.result.resources_removed == 1
    assert await store.get_by_url(keep.url) is not None
    assert await store.get_by_url(drop.url) is None
    assert not drop_path.exists()


@pytest.mark.asyncio
async def test_keeps_actor_internal_resource(cleanup_env):
    """演员 image_urls 中的内部 URL 保活派生资源; 未引用的同型资源照常回收."""
    repo, store, _tmp = cleanup_env

    async def producer(dest: Path) -> bool:
        Image.new("RGB", (100, 100), "blue").save(dest)
        return True

    keep = await store.acquire_derived("https://cdn.example/actor.jpg", "crop", "box:0,0,50,50", producer)
    drop = await store.acquire_derived("https://cdn.example/other.jpg", "crop", "box:0,0,50,50", producer)
    assert keep is not None and drop is not None

    await repo.upsert_metadata(number="ACT-KEEP-1", actors=["KeepActor"])
    actors, _ = await repo.list_facets(FacetKind.ACTOR)
    actor_id = next(a.id for a in actors if a.name == "KeepActor")
    actor = await repo.get_actor(actor_id)
    assert actor is not None
    actor.image_urls = [f"{RESOURCE_URL_PREFIX}/{ResourceStore.url_hash(keep.url)}", "https://cdn.example/actor.jpg"]
    await repo.save_actor(actor)

    handler = CleanupHandler(repo, store)
    result = await handler.handle(CleanupPayload(remove_missing_files=False, remove_unreferenced_resources=True))

    assert result.success
    assert result.result is not None
    assert result.result.resources_removed == 1
    assert await store.get_by_url(keep.url) is not None
    assert await store.get_by_url(drop.url) is None


@pytest.mark.asyncio
async def test_resource_gc_disabled(cleanup_env):
    repo, store, _tmp = cleanup_env
    await _seed_resource(store, "https://cdn.example/orphan.jpg")
    assert len(await store.list_all()) == 1

    handler = CleanupHandler(repo, store)
    result = await handler.handle(CleanupPayload(remove_missing_files=False, remove_unreferenced_resources=False))
    assert result.success
    assert result.result is not None
    assert result.result.resources_removed == 0
    assert len(await store.list_all()) == 1


def _placeholder_bytes() -> bytes:
    """与 DMM now_printing 模板同构的图; 指纹必然命中占位图判定."""
    from base64 import b64decode

    from amane.media.placeholder import _TEMPLATES, GRID_SIZE

    template = b64decode(_TEMPLATES["dmm_now_printing"])
    img = Image.frombytes("L", (GRID_SIZE, GRID_SIZE), template).resize((590, 800), Image.Resampling.NEAREST)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=95)
    return buf.getvalue()


async def _seed_placeholder_source(store: ResourceStore, url: str) -> None:
    """按真实下载的落盘形态写入一条占位图资源记录 (locator 即请求 URL)."""
    from amane.db.models import Resource as ResourceRow

    path = store._compute_path(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _placeholder_bytes()
    path.write_bytes(data)
    async with store._session() as session:
        session.add(
            ResourceRow(
                url=url,
                file_path=store._relative_path(path),
                content_hash=store._hash_file(path),
                size=len(data),
                mime_type="image/jpeg",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_repairs_placeholder_resources_and_clears_refs(cleanup_env):
    """占位图资源与其派生图被删除, 指向它们的引用从未锁定字段里清掉."""
    repo, store, _tmp = cleanup_env

    await _seed_placeholder_source(store, "https://pics.dmm.com/mono/noimage/movie/adult_pl.jpg")
    src_record = await store.get_by_url("https://pics.dmm.com/mono/noimage/movie/adult_pl.jpg")
    assert src_record is not None

    # 以占位图为源的派生图: 裁剪后指纹已变, 靠 meta.src 联动删除.
    async def producer(dest: Path) -> bool:
        dest.write_bytes(_placeholder_bytes())
        return True

    derived = await store.acquire_derived(src_record.url, "crop", "0.7", producer)
    assert derived is not None

    meta = await repo.upsert_metadata(
        number="NMSL-036",
        thumb_urls=[src_record.url, "https://cdn.example/real-cover.jpg"],
        poster_urls=[f"{RESOURCE_URL_PREFIX}/{ResourceStore.url_hash(derived.url)}"],
        extrafanart_urls={"javbus": [src_record.url], "javdb": ["https://cdn.example/real-still.jpg"]},
    )
    assert meta.id is not None

    handler = CleanupHandler(repo, store)
    result = await handler.handle(
        CleanupPayload(remove_missing_files=False, remove_unreferenced_resources=False, repair_placeholder_images=True)
    )

    assert result.success
    assert result.result is not None
    assert result.result.placeholders_removed == 2
    # thumb 1 条 (源) + poster 1 条 (派生) + 剧照 1 条 (源); 真实封面与真实剧照各留 1 条
    assert result.result.references_cleared == 3

    # 资源与文件都没了
    assert await store.get_by_url(src_record.url) is None
    assert await store.get_by_url(derived.url) is None

    saved = await repo.get_metadata(meta.id)
    assert saved is not None
    assert saved.thumb_urls == ["https://cdn.example/real-cover.jpg"]
    assert saved.poster_urls == []
    # 空组整键移除, 真实剧照保留
    assert saved.extrafanart_urls == {"javdb": ["https://cdn.example/real-still.jpg"]}


@pytest.mark.asyncio
async def test_placeholder_repair_respects_field_locks(cleanup_env):
    """锁定的图片字段是用户手动产物, 清理不得改动."""
    repo, store, _tmp = cleanup_env

    await _seed_placeholder_source(store, "https://pics.dmm.com/mono/noimage/movie/adult_ps.jpg")
    record = await store.get_by_url("https://pics.dmm.com/mono/noimage/movie/adult_ps.jpg")
    assert record is not None

    meta = await repo.upsert_metadata(number="LOCK-1", thumb_urls=[record.url])
    assert meta.id is not None
    await repo.set_metadata_locks(meta.id, [MetadataField.THUMB_URLS])

    handler = CleanupHandler(repo, store)
    result = await handler.handle(
        CleanupPayload(remove_missing_files=False, remove_unreferenced_resources=False, repair_placeholder_images=True)
    )

    assert result.success
    assert result.result is not None
    assert result.result.placeholders_removed == 1
    assert result.result.references_cleared == 0

    saved = await repo.get_metadata(meta.id)
    assert saved is not None
    # 引用保留: 锁是用户意图, 自动清理宁可留悬空引用也不改锁定值
    assert saved.thumb_urls == [record.url]


@pytest.mark.asyncio
async def test_placeholder_repair_disabled_keeps_resources(cleanup_env):
    repo, store, _tmp = cleanup_env
    await _seed_placeholder_source(store, "https://pics.dmm.com/mono/noimage/movie/adult_pl.jpg")

    handler = CleanupHandler(repo, store)
    result = await handler.handle(
        CleanupPayload(remove_missing_files=False, remove_unreferenced_resources=False, repair_placeholder_images=False)
    )

    assert result.success
    assert result.result is not None
    assert result.result.placeholders_removed == 0
    assert len(await store.list_all()) == 1
