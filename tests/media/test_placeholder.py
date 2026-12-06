"""占位图识别 (路径重定向终址 + 内容指纹) 与按指纹清理存量."""

import io
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from amane.media import ResourceStore
from amane.media.placeholder import (
    _MAX_GRID_DELTA,
    GRID_SIZE,
    fingerprint,
    is_placeholder_image,
    matches_known_placeholder,
)
from amane.media.resource_store import _is_placeholder_url


def _placeholder_like(size: tuple[int, int], *, text_pixels: bool = False) -> bytes:
    """构造与 ``dmm_now_printing`` 同构的灰底图: 浅灰底 + 中央较暗矩形 + 底部文字带.

    只用于验证「同一张图重编码 / 缩放后仍能被指纹认出」; 非同构的图必须判不出,
    否则清理会误删真实海报.
    """
    img = Image.new("L", size, 240)
    w, h = size
    left, top, right, bottom = int(w * 0.2), int(h * 0.1), int(w * 0.8), int(h * 0.75)
    img.paste(Image.new("L", (right - left, bottom - top), 220), (left, top))
    if text_pixels:
        img.paste(Image.new("L", (int(w * 0.7), int(h * 0.12)), 150), (int(w * 0.15), int(h * 0.82)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class TestPlaceholderPathMarkers:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            # DMM mono 系的真实缺图终址: 目录形态, 此前被 ``/noimage.`` 漏掉
            ("https://pics.dmm.com/mono/noimage/movie/adult_pl.jpg", True),
            ("https://pics.dmm.com/mono/noimage/movie/adult_ps.jpg", True),
            # DMM 数字系
            ("https://imgsrc.dmm.com/pics/mono/movie/n/now_printing/now_printing.jpg?w=800&h=800", True),
            # up-timely 的文件形态
            ("https://cdn.up-timely.com/noimage.png", True),
            # 正常图不得命中
            ("https://pics.dmm.co.jp/digital/video/ssis00123/ssis00123pl.jpg", False),
            # 查询串里的同名字样不算
            ("https://pics.dmm.com/redirect?to=/noimage/movie/adult_pl.jpg", False),
            # 站名里带 noimage 但不在路径段上
            ("https://noimage.example.com/cover.jpg", False),
        ],
    )
    def test_detects_placeholder_path(self, url: str, expected: bool):
        assert _is_placeholder_url(url) is expected


class TestPlaceholderFingerprint:
    @pytest.mark.parametrize("size", [(90, 122), (295, 400), (590, 800), (147, 200)])
    def test_same_content_different_sizes_stays_within_threshold(self, tmp_path: Path, size: tuple[int, int]):
        """上游按请求尺寸输出同一张图: 不同分辨率必须落在同一模板的阈值内, 否则清理会漏掉大部分存量."""
        canvas = Image.new("L", (590, 800), 240)
        canvas.paste(Image.new("L", (354, 520), 220), (118, 80))
        buf = io.BytesIO()
        canvas.resize(size, Image.Resampling.LANCZOS).save(buf, "JPEG", quality=90)

        path = tmp_path / f"ph_{size[0]}x{size[1]}.jpg"
        path.write_bytes(buf.getvalue())

        got = fingerprint(path)
        assert got is not None
        assert max(abs(a - b) for a, b in zip(got, _grid_of(canvas), strict=True)) <= _MAX_GRID_DELTA

    def test_placeholder_survives_recompression_and_downscale(self, tmp_path: Path):
        """重编码与降采样后指纹仍稳定 —— 这是阈值 6 的依据."""
        source = tmp_path / "src.jpg"
        source.write_bytes(_placeholder_like((590, 800), text_pixels=True))
        base = fingerprint(source)
        assert base is not None

        for quality in (95, 80, 60, 40):
            buf = io.BytesIO()
            Image.open(source).convert("RGB").save(buf, "JPEG", quality=quality)
            variant = tmp_path / f"q{quality}.jpg"
            variant.write_bytes(buf.getvalue())
            got = fingerprint(variant)
            assert got is not None
            assert max(abs(a - b) for a, b in zip(got, base, strict=True)) <= 1

        small = tmp_path / "small.jpg"
        Image.open(source).resize((120, 163), Image.Resampling.LANCZOS).save(small, "JPEG")
        got = fingerprint(small)
        assert got is not None
        assert max(abs(a - b) for a, b in zip(got, base, strict=True)) <= 1

    def test_real_cover_not_matched(self, tmp_path: Path):
        """真实封面必须判不出, 否则清理会误删."""
        path = tmp_path / "real.jpg"
        img = Image.new("RGB", (800, 538), (30, 40, 60))
        for i in range(0, 800, 40):
            img.paste((200, 120, 60), (i, 0, i + 20, 538))
        img.save(path, "JPEG", quality=92)
        assert is_placeholder_image(path) is None

    def test_non_image_returns_none(self, tmp_path: Path):
        path = tmp_path / "not-an-image.jpg"
        path.write_bytes(b"not a jpeg at all")
        assert fingerprint(path) is None
        assert is_placeholder_image(path) is None

    def test_unknown_fingerprint_not_matched(self):
        assert matches_known_placeholder(bytes(64)) is None


def _grid_of(img: Image.Image) -> bytes:
    return img.convert("L").resize((GRID_SIZE, GRID_SIZE), Image.Resampling.LANCZOS).tobytes()


class TestAcquireRejectsPlaceholderContent:
    @pytest.mark.asyncio
    async def test_acquire_drops_placeholder_bytes(self, resource_store: ResourceStore):
        """终址不像占位图但内容是的场景: 直出 200 的占位图必须被丢弃, 不写记录."""
        url = "https://cdn.example.com/cover/nmsl00036pl.jpg"
        client = AsyncMock()
        client.resolve_final_url = AsyncMock(return_value=url)

        async def download(_url: str, dest: Path, **_kwargs: object) -> bool:
            dest.write_bytes(_real_placeholder_bytes())
            return True

        client.download = AsyncMock(side_effect=download)

        assert await resource_store.acquire(url, client) is None
        assert await resource_store.get_by_url(url) is None

    @pytest.mark.asyncio
    async def test_exclusive_download_drops_placeholder_content(self, resource_store: ResourceStore):
        """quality 择优路径共用同一道内容判定: 占位候选按失败处理, 不参与比较."""
        url = "https://cdn.example.com/cover/nmsl00036pl.jpg"
        client = AsyncMock()
        client.resolve_final_url = AsyncMock(return_value=url)

        async def download(_url: str, dest: Path, **_kwargs: object) -> bool:
            dest.write_bytes(_real_placeholder_bytes())
            return True

        client.download = AsyncMock(side_effect=download)

        temps: list[Path] = []
        assert await resource_store._exclusive_download(url, client, "t1", temps) is None


def _real_placeholder_bytes() -> bytes:
    """与 DMM ``dmm_now_printing`` 模板同构的一张图 (构造可得的最小复现)."""
    from base64 import b64decode

    from amane.media.placeholder import _TEMPLATES, GRID_SIZE

    template = b64decode(_TEMPLATES["dmm_now_printing"])
    # 用模板本身作为 8×8 像素源放大成一张图: 内容与真实占位图同构, 指纹必然命中.
    img = Image.frombytes("L", (GRID_SIZE, GRID_SIZE), template).resize((590, 800), Image.Resampling.NEAREST)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=95)
    return buf.getvalue()


class TestPurgePlaceholders:
    @pytest.mark.asyncio
    async def test_removes_placeholder_and_derived_children(self, resource_store: ResourceStore):
        placeholder_bytes = _real_placeholder_bytes()

        async def producer(dest: Path) -> bool:
            dest.write_bytes(placeholder_bytes)
            return True

        kept = await resource_store.acquire_derived("https://cdn.example.com/goodpl.jpg", "crop", "0.7", producer)
        assert kept is not None
        # 让源也有记录, 派生关系才成立
        from amane.db.models import Resource as ResourceRow

        async with resource_store._session() as session:
            session.add(
                ResourceRow(
                    url="https://cdn.example.com/goodpl.jpg",
                    file_path="x/x.jpg",
                    content_hash="deadbeef",
                    size=1,
                    mime_type="image/jpeg",
                )
            )
            await session.commit()

        # 源文件本身写成占位图, 派生记录的 ``meta.src`` 指向它.
        src_path = resource_store.full_path(await _record_of(resource_store, "https://cdn.example.com/goodpl.jpg"))
        src_path.parent.mkdir(parents=True, exist_ok=True)
        src_path.write_bytes(placeholder_bytes)

        removed = await resource_store.purge_placeholders()

        removed_urls = {r.url for r in removed}
        assert "https://cdn.example.com/goodpl.jpg" in removed_urls
        assert kept.url in removed_urls
        assert await resource_store.get_by_url("https://cdn.example.com/goodpl.jpg") is None
        assert await resource_store.get_by_url(kept.url) is None

    @pytest.mark.asyncio
    async def test_keeps_real_images(self, resource_store: ResourceStore, tmp_path: Path):
        async def producer(dest: Path) -> bool:
            img = Image.new("RGB", (200, 300), (10, 90, 160))
            img.save(dest, "JPEG")
            return True

        res = await resource_store.acquire_derived("https://cdn.example.com/real.jpg", "crop", "0.7", producer)
        assert res is not None

        assert await resource_store.purge_placeholders() == []
        assert await resource_store.get_by_url(res.url) is not None


async def _record_of(store: ResourceStore, url: str):
    record = await store.get_by_url(url)
    assert record is not None
    return record
