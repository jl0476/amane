"""刮削期按 ``download_resources`` 下载 / 裁剪 / 就地超分, 返回应写入 metadata 的 URL.

与整理到媒体库路径无关. 任一步失败不抛, 仅降级.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..config import DownloadableResource, MetadataConfig
from ..enums import CropStrategy
from ..parsing import ContentType
from ..sr import get_preset_meta, run_SR
from .crop import (
    CropPlan,
    DetectorBuilder,
    acquire_face_crop,
    format_crop_args,
    pick_crop_source,
    resolve_crop_plan,
)
from .images import (
    CropRotation,
    crop_box,
    crop_poster,
    format_crop_box_args,
    needs_upscale,
    probe_oriented_size,
    probe_size,
    rotated_size,
    validate_crop_box,
)
from .resource_store import RESOURCE_URL_PREFIX, unscaled_size

_DEFAULT_METADATA_CFG = MetadataConfig()

if TYPE_CHECKING:
    from ..config import HotSettings, SrConfig
    from ..db.models import Resource
    from ..net.http import WebClient
    from .resource_store import ResourceStore

logger = structlog.get_logger()


@dataclass
class MaterializedImages:
    # fanart 不是 metadata 字段 (整理时按 JAV 约定取 thumb), 不在此返回.

    poster_urls: list[str]
    thumb_urls: list[str]
    trailer_urls: list[str]


def _internal_url(store: ResourceStore, locator_url: str) -> str:
    return f"{RESOURCE_URL_PREFIX}/{store.url_hash(locator_url)}"


def _localize_succeeded(urls: list[str], succeeded: set[str], store: ResourceStore) -> list[str]:
    """把**已落盘**的候选 URL 换成内部地址; 未成功的保持外链.

    落库的图片引用统一指向 Resource (``/api/resources/<hash>``), 与是否执行像素裁剪无关:
    内部地址才能反解出派生 args (见 ``handlers/file.py::_resolve_locator_args``), 候选重选靠它
    区分手动裁剪产物; 整理期取图也靠它直接解析为本地文件, 不重新下载.

    NFO 写出的是库内实际文件而非这些地址 (见 ``media/nfo.py::NfoImagePaths``).

    失败候选必须保留原 URL —— 它们是"来源恢复后重试"的线索, 换成内部地址就查不到是谁了.
    非幂等: 已转换过的 URL 不在 ``succeeded`` 集合里 (集合里存的是外链), 重复调用保持原样.
    """
    return [_internal_url(store, u) if u in succeeded else u for u in urls]


def _success_first(urls: list[str], succeeded: set[str]) -> list[str]:
    # 成功者保序前置, 失败者保序置于尾部. succeeded 为空时幂等返回原序.
    return [u for u in urls if u in succeeded] + [u for u in urls if u not in succeeded]


async def _acquire_first(urls: list[str], store: ResourceStore, client: WebClient) -> tuple[str | None, Path | None]:
    """按序尝试候选, 命中即停. 候选是同一张图的回退链, 逐个下载只会把它在 Resource 里存成多份."""
    for url in urls:
        local = await store.acquire(url, client)
        if local:
            return url, local
    return None, None


def _winner_first(urls: list[str], succeeded: set[str], winner: str | None) -> list[str]:
    """成功者保序, 择优胜者置于首位.

    quality 路径的胜者是本轮实际落盘的产物, 落库列表的首项必须与之一致, 否则展示与后续读取
    仍取到低清候选; 其余成功候选保持原相对顺序, 失败者沉底. winner 为 None (非 quality 路径
    或择优失败) 时退化为 :func:`_success_first`.
    """
    if winner is None or winner not in succeeded:
        return _success_first(urls, succeeded)
    rest = [u for u in urls if u in succeeded and u != winner]
    failed = [u for u in urls if u not in succeeded]
    return [winner, *rest, *failed]


def sr_args_dict(cfg: SrConfig) -> dict:
    pm = get_preset_meta(cfg.preset)
    return {"preset": cfg.preset, "tool": pm.tool, "model": pm.model, "scale": pm.scale}


async def _maybe_upscale(
    store: ResourceStore,
    resource: Resource,
    config: HotSettings,
    data_dir: Path,
) -> None:
    if not config.sr.enabled:
        return
    full = store.full_path(resource)
    size = probe_size(full)
    file_bytes = full.stat().st_size if full.exists() else 0
    if not needs_upscale(
        size,
        file_bytes,
        max_dim_threshold=config.sr.max_dim_threshold,
        max_bytes_threshold=config.sr.max_bytes_threshold,
    ):
        return

    async def producer(src: Path, out: Path) -> bool:
        result = await run_SR(src, out, config.sr, data_dir)
        return result.success

    await store.upscale_in_place(resource, sr_args_dict(config.sr), producer)


async def _sizes_unscaled(store: ResourceStore, locator: str | None, local: Path | None) -> tuple[int, int] | None:
    """取判裁切用的尺寸: 超分过的资源按记下的原始尺寸, 否则当场量盘上那份."""
    if locator is None or local is None:
        return None
    resource = await store.get_by_url(locator)
    if resource is None:
        return probe_size(local)
    return unscaled_size(resource, local)


async def _tall_poster_candidate(
    urls: list[str],
    store: ResourceStore,
    client: WebClient,
    *,
    thumb_height: int,
    skip_ratio: float,
    current: tuple[str | None, tuple[int, int] | None],
) -> tuple[str | None, tuple[int, int] | None]:
    """首位候选不够高时按优先级继续找, 命中即停, 返回选中的候选与尺寸.

    判据与 ``should_crop_poster`` 同一口径: 候选高度相对封面高度达到 ``skip_ratio`` 就不必裁切.
    返回 ``(url, size)``; 全部偏矮时返回原本的 ``current``, 由调用方裁切.
    """
    winner, size = current
    if thumb_height <= 0:
        return winner, size
    if size is not None and size[1] / thumb_height >= skip_ratio:
        return winner, size
    # winner 为 None 时 _acquire_first 已经把整张表试过一遍, 再走一遍只会让死链的请求数翻倍.
    if winner is None:
        return winner, size
    for url in urls[urls.index(winner) + 1 :]:
        local = await store.acquire(url, client)
        if local is None:
            continue
        candidate = await _sizes_unscaled(store, url, local)
        if candidate is not None and candidate[1] / thumb_height >= skip_ratio:
            return url, candidate
    return winner, size


async def materialize_images(
    poster_urls: list[str],
    thumb_urls: list[str],
    trailer_urls: list[str],
    store: ResourceStore,
    client: WebClient,
    config: HotSettings,
    data_dir: Path,
    *,
    content_type: ContentType,
    metadata_cfg: MetadataConfig = _DEFAULT_METADATA_CFG,
    extrafanart_urls: dict[str, list[str]] | None = None,
    behind_scenes: list[str] | None = None,
    detector_builder: DetectorBuilder | None = None,
) -> MaterializedImages:
    """仅下载集合内的类型; 未选中的保留聚合 URL.

    候选按序尝试, 命中即停; 未命中的候选保序留在尾部, 供来源恢复后重试.
    extrafanart 仅下载到 Resource, 站点分组结构不重排.
    幕后图 (规格 §3.5): 全局开关 ``metadata_cfg.extra_fanarts_behind_scenes`` 开启时并入 extrafanart
    物化集合; 关闭时仅持久化 URL, 整理期按库开关现场获取.
    海报裁切按 ``metadata_cfg`` 的策略矩阵解析 (`media/crop.py::resolve_crop_plan`);
    ``executed=NONE`` 表示候选原样入选, 不执行像素裁剪. face 检测后端取 ``metadata_cfg.face_detector``
    (内置 yunet 或插件 id), 插件实例经 ``detector_builder`` 构建; 引用失效按降级契约回退 right.
    thumb / poster 候选获取按 ``metadata_cfg.thumb_download_strategy`` 分派 (R2 PLAN-09):
    quality 先全候选独占临时择优, 胜者才是后续裁剪判定与像素执行的输入; 落库的 poster / thumb
    列表首项为胜者, 其余成功候选保持原相对顺序, 否则展示与后续读取仍取到低清候选.
    预告片是视频, 不参与该分派.
    """
    kinds = set(config.scraping.download_resources)
    crop_enabled = config.scraping.crop_poster
    quality = metadata_cfg.thumb_download_strategy == "quality"

    # 下载 thumb. 裁切判据用超分前的尺寸: 超分就地放大盘上字节, 拿放大后的高度比会把来源海报一概判矮.
    thumb_ok: set[str] = set()
    thumb_local: Path | None = None
    thumb_src: str | None = None
    thumb_winner: str | None = None
    poster_ok: set[str] = set()
    poster_candidate_local: Path | None = None
    poster_winner: str | None = None
    if DownloadableResource.thumb in kinds:
        if quality:
            best = await store.acquire_best(thumb_urls, client, task_token="materialize")
            if best.success and best.path is not None and best.used_url is not None:
                thumb_ok = set(thumb_urls) - set(best.failed or ())
                thumb_local, thumb_src = best.path, best.used_url
                thumb_winner = best.used_url
                res = await store.get_by_url(best.used_url)
                if res:
                    await _maybe_upscale(store, res, config, data_dir)
        else:
            for url in thumb_urls:
                local = await store.acquire(url, client)
                if local:
                    thumb_ok.add(url)
                    if thumb_local is None:
                        thumb_local, thumb_src = local, url
                        res = await store.get_by_url(url)
                        if res:
                            await _maybe_upscale(store, res, config, data_dir)

    # 下载 poster; 候选偏矮则从 thumb 裁剪.
    poster_winner: str | None = None
    poster_candidate_local: Path | None = None
    poster_winner: str | None = None
    result_poster_urls = list(poster_urls)
    cand_size: tuple[int, int] | None = None
    if DownloadableResource.poster in kinds:
        if quality:
            best = await store.acquire_best(poster_urls, client, task_token="materialize")
            if best.success and best.path is not None:
                poster_ok = set(poster_urls) - set(best.failed or ())
                poster_candidate_local = best.path
                poster_winner = best.used_url
        else:
            for url in poster_urls:
                local = await store.acquire(url, client)
                if local:
                    poster_ok.add(url)
                    if poster_candidate_local is None:
                        poster_candidate_local = local
                        poster_winner = url
            # 首位偏矮时按优先级继续找够高的候选 (字段优先级只决定尝试顺序, 不保证首位最高);
            # 继续尝试中落盘的候选同样计入成功集合, 供 URL 分区.
            if poster_winner is not None and thumb_src is not None:
                thumb_size = await _sizes_unscaled(store, thumb_src, thumb_local)
                if thumb_size is not None:
                    winner_url, _winner_size = await _tall_poster_candidate(
                        poster_urls,
                        store,
                        client,
                        thumb_height=thumb_size[1],
                        skip_ratio=config.scraping.poster_crop_skip_ratio,
                        current=(
                            poster_winner,
                            await _sizes_unscaled(store, poster_winner, poster_candidate_local),
                        ),
                    )
                    if winner_url is not None and winner_url != poster_winner:
                        # 换了更够高的候选: 本地路径重新 resolve (缓存命中, 无网络开销).
                        poster_winner = winner_url
                        poster_candidate_local = await store.acquire(poster_winner, client)
                        poster_ok.add(poster_winner)

        cand_size = probe_size(poster_candidate_local) if poster_candidate_local else None

        def crop_plan(
            source_size: tuple[int, int] | None,
            other_size: tuple[int, int] | None,
        ) -> CropPlan:
            """按「裁剪源 / 另一张」判定是否值得裁.

            ``resolve_crop_plan`` 的 ``thumb_size`` 是**裁剪源**、``candidate_size`` 是"原样入选的
            候选" —— 判据问的是「源比候选高出足够多吗」. 源按实测尺寸选, 因此两者的角色也按
            实测尺寸传 (见下方源选择), 与字段名无关.
            """
            return resolve_crop_plan(
                content_type,
                strategy_map=metadata_cfg.crop_type,
                aspect=metadata_cfg.crop_aspect,
                low_res_height=metadata_cfg.crop_low_res_height,
                poster_ratio=config.scraping.poster_ratio,
                skip_ratio=config.scraping.poster_crop_skip_ratio,
                thumb_size=source_size,
                candidate_size=other_size,
            )

        # 裁剪源按**实测尺寸**选, 不按字段名: `poster` / `thumb` 只是来源侧的分类,
        # 与图片实际大小无关 —— dmm 的 `ps` 是 147x200 的小图而 `pl` 是 800x537 的大图,
        # 两者分别落在 poster / thumb 字段里. 裁剪是取右侧竖向区域, 源越高产物越清楚,
        # 因此取"更高的那张"; 等高时优先 poster (候选本来就是海报, 语义更贴).
        #
        # 未选 thumb 下载时, 裁剪需要临时获取 (quality 下同样先择优). 策略矩阵未请求
        # 像素裁剪的类型 (requested=none) 不临时下载.
        if (
            thumb_local is None
            and thumb_urls
            and crop_enabled
            and crop_plan(None, None).requested is not CropStrategy.NONE
        ):
            if quality:
                best = await store.acquire_best(thumb_urls, client, task_token="materialize")
                if best.success and best.path is not None and best.used_url is not None:
                    thumb_local, thumb_src = best.path, best.used_url
            else:
                for url in thumb_urls:
                    local = await store.acquire(url, client)
                    if local:
                        thumb_local, thumb_src = local, url
                        break

        thumb_size = probe_size(thumb_local) if thumb_local else None

        # 源按实测尺寸选 (见 `pick_crop_source`): poster / thumb 中取更高者. 字段名只是来源侧
        # 分类, 与图片实际大小无关 —— 实测 dmm 的 `ps` 是 147x200 的小图而 `pl` 是 800x537 的
        # 大图, 两者分别落在两个字段里. 另一张充当"原样入选的候选"参与"够不够高"的判定.
        #
        # poster 也能作源: 下载好的 poster 已经够大时不必为裁剪额外取 thumb (少一次下载),
        # 只有 poster 时它就是唯一可用的源.
        src_local: Path | None = None
        src_url: str | None = None
        source = pick_crop_source(cand_size, thumb_size)
        if source == "poster":
            src_local, src_url = poster_candidate_local, poster_winner
            plan = crop_plan(cand_size, thumb_size)
        elif source == "thumb":
            src_local, src_url = thumb_local, thumb_src
            plan = crop_plan(thumb_size, cand_size)
        else:
            plan = crop_plan(None, None)

        if crop_enabled and plan.executed is not CropStrategy.NONE and src_local is not None:
            if plan.executed is CropStrategy.FACE:
                # Face 请求走检测先于键构造流程 (`media/crop.py::acquire_face_crop`): 无人脸或后端
                # 不可用降级 right, 键编码与像素执行恒一致.
                crop_res = await acquire_face_crop(
                    store,
                    src_url or "",
                    src_local,
                    plan=plan,
                    aspect=metadata_cfg.crop_aspect,
                    jpeg_quality=config.scraping.jpeg_quality,
                    detector_id=metadata_cfg.face_detector,
                    detector_builder=detector_builder,
                )
            else:
                ratio = plan.ratio
                args = format_crop_args(plan.executed, metadata_cfg.crop_aspect, ratio)
                local_src = src_local

                async def crop_producer(dest: Path) -> bool:
                    return crop_poster(local_src, dest, poster_ratio=ratio, jpeg_quality=config.scraping.jpeg_quality)

                crop_res = await store.acquire_derived(src_url or "", "crop", args, crop_producer)
            if crop_res:
                await _maybe_upscale(store, crop_res, config, data_dir)
                # 裁剪产物置首, 失败候选保留在尾部: 死 URL 是"来源恢复后重试"的线索,
                # 只留裁剪产物会把它们一并丢掉.
                failed = [u for u in poster_urls if u not in poster_ok]
                result_poster_urls = [_internal_url(store, crop_res.url), *failed]
            else:
                result_poster_urls = _winner_first(poster_urls, poster_ok, poster_winner)
        else:
            # executed=NONE: 候选原样入选, 不执行像素裁剪; 对候选就地超分.
            result_poster_urls = _winner_first(poster_urls, poster_ok, poster_winner)
            if poster_candidate_local:
                # quality 的落盘产物是胜者, 超分针对胜者; 落选者即便有旧缓存记录也不参与.
                targets = [poster_winner] if poster_winner is not None else poster_urls
                for url in targets:
                    res = await store.get_by_url(url)
                    if res:
                        await _maybe_upscale(store, res, config, data_dir)
                        break

    # 下载预告片: 预告片是视频, 画质择优的比较键 (分辨率面积 → 字节数) 对它无意义,
    # 恒按来源顺序逐个获取, 不参与 quality 分派.
    trailer_ok: set[str] = set()
    if DownloadableResource.trailer in kinds:
        for url in trailer_urls:
            if await store.acquire(url, client) is not None:
                trailer_ok.add(url)

    # 下载剧照: 按站点优先级, 有结果即停.
    if DownloadableResource.extrafanart in kinds and extrafanart_urls:
        priority = list(extrafanart_urls.keys())
        await store.acquire_extrafanart(extrafanart_urls, priority, client)

    # 幕后图: 单独一组获取, 不受普通剧照「有结果即停」影响 (规格 §3.5).
    if DownloadableResource.extrafanart in kinds and metadata_cfg.extra_fanarts_behind_scenes and behind_scenes:
        await store.acquire_extrafanart({"behind_scenes": behind_scenes}, ["behind_scenes"], client)

    out = MaterializedImages(
        # 裁剪产物已是内部地址 (不在 poster_ok 集合内), 转换对它是恒等的.
        poster_urls=_localize_succeeded(result_poster_urls, poster_ok, store),
        thumb_urls=_localize_succeeded(_winner_first(thumb_urls, thumb_ok, thumb_winner), thumb_ok, store),
        trailer_urls=_success_first(trailer_urls, trailer_ok),
    )
    logger.debug(
        "images materialized",
        kinds=sorted(kinds),
        poster=out.poster_urls[:1],
        thumb=out.thumb_urls[:1],
        trailer=out.trailer_urls[:1],
    )
    return out


async def manual_crop_image(
    source_url: str,
    box: tuple[int, int, int, int],
    store: ResourceStore,
    client: WebClient,
    config: HotSettings,
    data_dir: Path,
    *,
    subject: str,
    rotation: CropRotation = 0,
) -> str:
    """手动裁切源图, 返回内部 URL. 源可为外部 http(s) 或 ``/api/resources/{hash}``.

    先按 EXIF 转正、再顺时针旋转 ``rotation``, 之后按 ``box`` 裁切; 失败抛 ``ValueError``
    (消息可直接作 API detail); ``subject`` 组装提示文案 (如「封面图」「头像」).
    """
    source = await store.resolve_source(source_url, client)
    if source is None:
        raise ValueError(f"无法获取{subject}")

    size = probe_oriented_size(source.path)
    if size is None:
        raise ValueError(f"{subject}无法读取")
    if not validate_crop_box(box, rotated_size(size, rotation)):
        raise ValueError("裁切区域无效")

    args = format_crop_box_args(*box, rotation=rotation)
    jpeg_quality = config.scraping.jpeg_quality

    async def producer(dest: Path) -> bool:
        return crop_box(source.path, dest, box, rotation=rotation, jpeg_quality=jpeg_quality)

    crop_res = await store.acquire_derived(source.locator, "crop", args, producer)
    if crop_res is None:
        raise ValueError("裁切失败")

    await _maybe_upscale(store, crop_res, config, data_dir)
    return _internal_url(store, crop_res.url)
