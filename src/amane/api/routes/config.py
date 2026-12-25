from collections.abc import Mapping
from copy import deepcopy
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ...config import HotSettings, NamingConfig, SubtitleConfig
from ...config.overrides import ConfigResolver
from ...events import Event, EventType
from ...observability.models import REDACTION_PLACEHOLDER
from ...organize.path_templates import NAMING_TEMPLATE_FIELDS, validate_naming_templates
from ...organize.template import PluginPlaceholder
from ..deps import ConfigDep, PluginManagerDep, RuntimeDep
from ..support.validation_error import format_validation_error

logger = structlog.get_logger()

router = APIRouter(prefix="/config", tags=["config"])


def _masked_hot(hot: HotSettings) -> HotSettings:
    """响应副本: 非空 subtitle cookie 以掩码回显, 不暴露原值."""
    masked = hot.model_copy(deep=True)
    for source in masked.subtitle.sources:
        if source.cookie:
            source.cookie = REDACTION_PLACEHOLDER
    return masked


@router.get("")
async def get_config(config: ConfigDep) -> HotSettings:
    return _masked_hot(config.hot)


async def _validate_naming_patch(
    req: dict[str, Any],
    old: NamingConfig,
    settings: HotSettings,
    repo: Any,
    placeholders: Mapping[str, PluginPlaceholder],
) -> None:
    """naming 节写入的语法感知校验 (规格 3.2.3), 与库级覆盖端点同一错误形态.

    语法切换或模板字段有写入时, 对合并后的生效模板集 (旧值 ∪ 本次写入) 做保存校验加渲染探针,
    残留即拒绝: 全局层是运行时分派语法的源头, 放行会让继承全局模板的库经另一语法后端渲染出字面量.
    语法切换时还须校验**所有库**的生效配置 (联合审核 P2): 名单内钉住库行模板的库不受全局模板
    默认影响, 但 ``syntax`` 继承全局 —— 库行模板是另一语法形态时按错误后端渲染; 任一库校验
    失败即拒绝保存并指出库名与模板. ``placeholders`` 是已启用插件占位符注册表 (设计 §4.5),
    白名单与探针变量集按其派生.
    """
    new = settings.naming
    patch = req.get("naming")
    if not isinstance(patch, dict):
        return
    if new.syntax == old.syntax and not (set(NAMING_TEMPLATE_FIELDS) & patch.keys()):
        return
    validate_naming_templates(
        new.syntax,
        {field: getattr(new, field) for field in NAMING_TEMPLATE_FIELDS},
        probe=True,
        placeholders=placeholders,
    )
    if new.syntax == old.syntax:
        return
    resolver = ConfigResolver(settings, repo)
    failures: list[str] = []
    for library in await repo.list_libraries():
        if library.id is None:
            continue
        naming = await resolver.resolve(NamingConfig, scope=library, library=library)
        try:
            validate_naming_templates(
                naming.syntax,
                {field: getattr(naming, field) for field in NAMING_TEMPLATE_FIELDS},
                probe=True,
                placeholders=placeholders,
            )
        except ValueError as e:
            failures.append(f"库「{library.name}」(id={library.id}): {e}")
    if failures:
        raise ValueError("语法切换将使以下库的生效模板无法按新语法渲染: " + "; ".join(failures))


def _normalize_subtitle_cookies(req: dict[str, Any], current: SubtitleConfig) -> dict[str, Any]:
    """PATCH 前按来源 id 归一 subtitle.sources 的 cookie.

    掩码 ``"***"`` 回填该 id 已存 cookie (已存为空则仍为空); 未知 id 的掩码拒绝 422;
    缺失 / null / 空串清除; 其余值原样交给模型校验.
    """
    normalized = deepcopy(req)
    subtitle = normalized.get("subtitle")
    if not isinstance(subtitle, dict):
        return normalized
    sources = subtitle.get("sources")
    if not isinstance(sources, list):
        return normalized
    current_by_id = {source.id: source for source in current.sources}
    for entry in sources:
        if not isinstance(entry, dict):
            continue
        source_id = entry.get("id")
        cookie = entry.get("cookie")
        if cookie == REDACTION_PLACEHOLDER:
            if not isinstance(source_id, str) or source_id not in current_by_id:
                raise HTTPException(
                    status_code=422,
                    detail=f"subtitle 来源 {source_id!r} 不在当前配置中, 无法回填掩码 cookie",
                )
            entry["cookie"] = current_by_id[source_id].cookie
        elif cookie is None or cookie == "":
            entry["cookie"] = None
    return normalized


@router.patch("")
async def update_config(req: dict[str, Any], config: ConfigDep, runtime: RuntimeDep) -> HotSettings:
    """先用当前会话的插件目录校验新路由和插件配置, 再持久化."""
    changed_sections = list(req.keys())
    logger.info("config update requested", sections=changed_sections)
    previous_hot = config.hot.model_copy(deep=True)

    try:
        normalized = _normalize_subtitle_cookies(req, config.hot.subtitle)
        preview = config.preview(normalized)
        await _validate_naming_patch(
            normalized, config.hot.naming, preview, runtime.repo, runtime.factory.placeholder_specs()
        )
        if runtime.plugin_manager is not None:
            # 显式写入路径 (设计 §4.7): require_available 保持 False (v1 语义零扰动), 四类新增
            # 引用按 strict 校验 (不存在/已禁用 → 422); 字段链与 hot.plugins 条目不受影响.
            # site_config 的存在性校验只看本次写入的键: 插件卸载后的残留键不阻塞无关写入.
            runtime.plugin_manager.validate_hot_settings(
                preview,
                require_available=False,
                strict_reference_checks=True,
                written_site_config_keys=config.changed_site_config_keys(normalized),
            )
        # 两阶段落盘: 先只换内存引用, 重建成功后才写盘.
        # 否则重建失败时磁盘上已是新配置 —— 界面报 500, 但下次启动会带着这份起不来的配置 BOOT FAILED.
        config.update(normalized, persist=False)
    except (KeyError, ValidationError, ValueError) as e:
        detail = format_validation_error(e) if isinstance(e, ValidationError) else str(e)
        logger.warning("config update rejected", error=detail, sections=changed_sections)
        raise HTTPException(status_code=422, detail=detail) from e

    try:
        await runtime.apply_rebuild()
    except Exception:
        # 重建失败: 回滚内存配置. 必须用 replace 而非 update —— 后者是合并语义,
        # 快照里"等于默认值"的字段 (exclude_unset 不含) 不会覆盖回改动后的坏值.
        # persist=False: 磁盘上本来就还是旧值, 不能再写一次.
        config.replace(previous_hot, persist=False)
        logger.exception("runtime rebuild failed after config update", sections=changed_sections)
        raise HTTPException(status_code=500, detail="配置生效失败, 已回滚到改动前的配置.") from None
    config.persist_current()
    logger.info("runtime rebuilt after config update", sections=changed_sections)

    await runtime.event_bus.broadcast(Event(type=EventType.LOG, data={"type": "config.updated"}))

    return _masked_hot(config.hot)


@router.get("/schema")
async def get_config_schema(config: ConfigDep, plugin_manager: PluginManagerDep) -> dict:
    return plugin_manager.augment_config_schema(HotSettings.model_json_schema(), hot=config.hot)
